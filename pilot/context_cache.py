"""Short-lived context for an active conversation. SQL owns the full history."""
from threading import Lock
from typing import Literal

from pydantic import BaseModel, field_validator
from redis.exceptions import RedisError
from typing_extensions import NotRequired, TypedDict

from .config import REDIS_PREFIX


class Function(TypedDict):
    name: str
    arguments: str


class ToolCall(TypedDict):
    id: str
    type: Literal["function"]
    function: Function


class Message(TypedDict):
    id: int
    role: Literal["user", "assistant", "tool"]
    content: str
    tool_calls: NotRequired[list[ToolCall]]
    tool_call_id: NotRequired[str]


def validate_tool_links(messages):
    """Each assistant call group must be followed by exactly its own tool replies."""
    awaiting = set()
    for message in messages:
        role = message["role"]
        if "tool_calls" in message:
            calls = message["tool_calls"]
            if awaiting or role != "assistant" or not calls:
                raise ValueError("工具调用顺序错误")
            awaiting = {call["id"] for call in calls}
            if len(awaiting) != len(calls) or not all(key.strip() for key in awaiting):
                raise ValueError("工具调用 ID 为空或重复")
        elif role == "tool":
            key = message.get("tool_call_id")
            if key not in awaiting:
                raise ValueError("工具结果缺少对应调用")
            awaiting.remove(key)
        elif awaiting:
            raise ValueError("工具调用缺少结果")
        if role != "tool" and "tool_call_id" in message:
            raise ValueError("工具结果 ID 只能出现在工具消息中")
    if awaiting:
        raise ValueError("工具调用缺少结果")
    return messages


class Snapshot(BaseModel):
    thread: str
    summary: str
    cursor: int
    messages: list[Message]
    pending: dict | None

    _validate_links = field_validator("messages")(validate_tool_links)


class ContextCache:
    TTL = 30 * 60

    def __init__(self, redis, instance):
        self.redis = redis
        # Old v1 entries used body and did not contain tool calls. Let them expire.
        self.prefix = f"{REDIS_PREFIX}{instance}:v2:context:"
        # A failed post-commit refresh must not resurrect an older Redis value.
        self._dirty = set()
        self._locks = [Lock() for _ in range(32)]

    def _get(self, thread):
        if thread in self._dirty:
            return None
        try:
            raw = self.redis.getex(self.prefix + thread, ex=self.TTL)
            if raw:
                data = Snapshot.model_validate_json(raw, strict=True)
                if data.thread == thread:
                    return data
        except (RedisError, ValueError):
            pass
        return None

    def _put(self, data):
        try:
            self.redis.set(self.prefix + data.thread, data.model_dump_json(), ex=self.TTL)
            self._dirty.discard(data.thread)
        except RedisError:
            self._dirty.add(data.thread)
            try:
                self.redis.delete(self.prefix + data.thread)
            except RedisError:
                pass

    def read(self, thread, load):
        # Serialize cache refills and updates for the same thread in this server.
        with self._locks[hash(thread) % len(self._locks)]:
            data = self._get(thread)
            if data is None:
                data = load(thread)
                if data is not None:
                    self._put(data)
            return data

    def append(self, thread, messages, *, created=False, cursor=0, summary="",
               replace_pending=False, pending=None):
        with self._locks[hash(thread) % len(self._locks)]:
            if created:
                data = Snapshot(thread=thread, summary="", cursor=0, messages=[], pending=None)
            else:
                data = self._get(thread)
            if data is None:
                # The key expired, was malformed, or Redis was unavailable. Never
                # replace the whole history with just the last pair of messages.
                self._dirty.add(thread)
                return
            if data.messages and messages[0]["id"] <= data.messages[-1]["id"]:
                # Another reader may already have reloaded the committed rows.
                self._dirty.add(thread)
                return
            if cursor:
                data.summary, data.cursor = summary, cursor
                data.messages = [m for m in data.messages if m["id"] > cursor]
            if replace_pending:
                data.pending = pending
            data.messages.extend(messages)
            self._put(data)
