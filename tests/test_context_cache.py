import json
from unittest.mock import Mock

import fakeredis
import pytest
from redis.exceptions import ConnectionError

from pilot.context_cache import ContextCache
from pilot.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "context.sqlite", cache=fakeredis.FakeRedis(decode_responses=True))


def save(store, question, *, thread="one", change=None, summary="", cursor=0):
    store.save_turn(thread, question, "回复", {}, change, summary, cursor)


def test_hot_turns_and_expired_cache(store, monkeypatch):
    load = Mock(wraps=store._load_context)
    monkeypatch.setattr(store, "_load_context", load)
    save(store, "第一次")
    key = f"lifepilot:{store.cache_id}:v2:context:one"
    store.cache.expire(key, 10)
    summary, rows, pending = store.context("one")
    assert summary == "" and pending is None
    assert [m["role"] for m in rows] == ["user", "assistant"]
    assert ContextCache.TTL - 2 <= store.cache.ttl(key) <= ContextCache.TTL
    save(store, "第二次")
    expected = store.context("one")
    assert len(expected[1]) == 4
    load.assert_not_called()
    store.cache.delete(key)
    assert store.context("one") == expected
    assert store.context("one") == expected
    load.assert_called_once_with("one")


def test_compaction_keeps_full_sql_history(store):
    save(store, "旧消息")
    cursor = store.context("one")[1][-1]["id"]
    save(store, "新消息", summary="精简摘要", cursor=cursor)
    summary, rows, _ = store.context("one")
    assert summary == "精简摘要"
    assert [m["content"] for m in rows] == ["新消息", "回复"]
    assert len(store.history("one")) == 4
    store.cache.delete(store.context_cache.prefix + "one")
    assert store.context("one") == (summary, rows, None)


def test_key_expires_while_model_is_working(store):
    save(store, "第一轮")
    store.context("one")
    store.cache.delete(store.context_cache.prefix + "one")
    save(store, "第二轮")
    assert [m["content"] for m in store.context("one")[1]] == ["第一轮", "回复", "第二轮", "回复"]


def test_replan_and_decision_update_pending_snapshot(store):
    day = store.rows("SELECT MIN(day) AS day FROM events")[0]["day"]
    event = store.events(day, "work")[0]
    plan = dict(event_id=event["id"], title=event["title"], day=day, version=0,
                start="16:00", end="16:45")
    save(store, "协调一下", change=plan)
    save(store, "查一下课表")
    assert store.context("one")[2] == plan
    newer = dict(plan, start="17:00", end="17:45")
    save(store, "换个时间", change=newer)
    assert store.context("one")[2] == newer
    pid = store.history("one")[-1]["meta"]["proposal"]["id"]
    result = store.decide(pid, True)
    assert result["status"] == "accepted"
    _, rows, pending = store.context("one")
    assert pending is None and rows[-1]["content"] == result["message"]
    assert store.context("one")[1] == store._load_context("one").messages
    save(store, "再调整", change=plan)
    pid = store.history("one")[-1]["meta"]["proposal"]["id"]
    assert store.decide(pid, False)["status"] == "cancelled"
    assert store.context("one")[2] is None


def test_bad_data_and_cross_thread_read_recover(store):
    save(store, "甲")
    save(store, "乙", thread="two")
    key = store.context_cache.prefix + "one"
    other = store.cache.get(store.context_cache.prefix + "two")
    broken = json.loads(store.cache.get(key))
    broken["messages"][1].update(role="tool", tool_call_id="orphan")
    for bad in ("not-json", "{}", other, json.dumps(broken)):
        store.cache.set(key, bad)
        assert store.context("one")[1][0]["content"] == "甲"
        assert store.cache.get(key) != bad


def test_unpaired_tool_messages_are_not_committed(store):
    call = {"id": "call_1", "type": "function",
            "function": {"name": "read_courses", "arguments": "{}"}}
    request = {"role": "assistant", "content": "", "tool_calls": [call]}
    orphan = {"role": "tool", "content": "{}", "tool_call_id": "call_2"}
    for invalid in ([request], [orphan], [request, orphan]):
        with pytest.raises(ValueError):
            store.save_turn("one", "课表", "回复", {}, None, "", 0, invalid)
    assert not store.history("one")
    assert not store.cache.exists(store.context_cache.prefix + "one")


def test_cache_outage_does_not_lose_committed_turn(store, monkeypatch):
    save(store, "在线")
    with monkeypatch.context() as patch:
        for method in ("getex", "set", "delete"):
            patch.setattr(store.cache, method, Mock(side_effect=ConnectionError("offline")))
        assert store.context("one")[1][0]["content"] == "在线"
        save(store, "断线期间")
    assert store.context("one")[1][-2]["content"] == "断线期间"
    assert len(store.history("one")) == 4


def test_failed_sql_transaction_never_updates_cache(store):
    save(store, "已提交")
    before = store.context("one")
    with pytest.raises(TypeError):
        store.save_turn("one", "不能提交", "回复", {"bad": object()}, None, "错误摘要", 2)
    assert store.context("one") == before
    assert store._load_context("one").summary == ""
