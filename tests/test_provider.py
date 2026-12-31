"""Exercise the real chat client against an in-process fake HTTP endpoint."""
from datetime import date
import json

import fakeredis
import httpx
import pytest

from pilot.generate import enrich
from pilot.evaluate import cases, evaluate_case, BASE
from pilot.graph import Run
from pilot.memory import compact, recall
from pilot.model import Model, Route, compact_schema
from pilot.store import Store


def test_schema_compaction_keeps_title_argument_and_validation():
    raw = Route.model_json_schema()
    slim = compact_schema(raw)
    todo = slim["$defs"]["TodoRequest"]
    assert "title" not in slim and "title" in raw
    assert todo["properties"]["title"]["anyOf"][0]["maxLength"] == 120
    assert todo["required"] == ["action", "domain"]
    assert todo["additionalProperties"] is False
    assert slim["properties"]["tasks"] == {k: v for k, v in raw["properties"]["tasks"].items() if k != "title"}


def completion(msg=None, calls=None):
    answer = {"role": "assistant", "content": None if calls else json.dumps(msg)}
    if calls:
        answer["tool_calls"] = calls
    return httpx.Response(200, json={
        "id": "chatcmpl-test", "object": "chat.completion", "model": "fake-model", "created": 0,
        "choices": [{"index": 0, "finish_reason": "tool_calls" if calls else "stop", "message": answer}],
        "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50}
    })


def read_call(name, day="2026-11-02"):
    return {"id": "call_" + name, "type": "function",
            "function": {"name": name, "arguments": json.dumps({"day": day})}}


@pytest.mark.asyncio
async def test_save_memory_then_query_and_update_across_threads(monkeypatch, tmp_path):
    first = "以后周五下午不要安排会议"
    second = "以后周五下午可以安排会议了"
    mixed = first + "，顺便查查明天的课"
    route = {"intent": "memory", "day": "2026-11-01", "domains": []}
    requests = []

    async def respond(request):
        data = json.loads(request.content)
        messages = data["messages"]
        prompt = messages[0]["content"]
        requests.append(data)
        if "复核长期偏好" in prompt:
            assert "tools" not in data and "past-" not in prompt
            if messages[-1]["content"] == mixed:
                return completion({"action": "add", "route": {**route, "intent": "query",
                                   "domains": ["study"], "day": "2026-11-02"}})
            assert saved_id in prompt
            if messages[-1]["content"] == second:
                return completion({"action": "update", "target_id": saved_id, "route": route,
                                   "change_quote": second})
            return completion({"action": "duplicate", "target_id": saved_id, "route": route})
        if "你负责路由" in prompt:
            assert [t["function"]["name"] for t in data["tools"]] == ["save_memory"]
            quote = messages[-1]["content"].split("，")[0]
            return completion(calls=[{"id": "memo", "type": "function", "function": {
                "name": "save_memory", "arguments": json.dumps({"content": quote, "kind": "semantic"})}}])
        if data.get("tools"):
            assert [t["function"]["name"] for t in data["tools"]] == ["read_courses"]
            user, = messages[1:]
            context = json.loads(user["content"])
            assert user["role"] == "user" and context["question"] == mixed
            assert context["today"] == "2026-11-01" and "now" not in context
            return completion(calls=[read_call("read_courses")])
        assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool", "assistant", "tool"]
        assert messages[3]["tool_call_id"] == "memo"
        assert json.loads(messages[3]["content"])["status"] == "added"
        return completion({"text": "明天有分布式系统课程。"})

    monkeypatch.setenv("PILOT_BASE_URL", "https://mock.invalid/v1")
    monkeypatch.setenv("PILOT_MODEL", "mock")
    monkeypatch.setenv("PILOT_API_KEY", "test")
    monkeypatch.setenv("PILOT_EMBED_MODEL", "")
    today = date(2026, 11, 1)
    store = Store(tmp_path / "preference.sqlite", first=today, cache=fakeredis.FakeRedis(decode_responses=True))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = Model(http_client=client, max_retries=0)
        model.count = len
        result = await Run(store, "a", mixed, model=model, today=today).execute()
        assert len(requests) == 4 and "已记住" in result["reply"] and "分布式系统" in result["reply"]
        saved_id = result["meta"]["memory_write"]["id"]
        assert [c["name"] for c in result["meta"]["calls"]] == ["save_memory", "read_courses"]
        assert store.context("a")[1] == store._load_context("a").messages
        assert len(store.history("a")) == 2
        again = await Run(store, "b", "周五下午不要安排会议", model=model, today=today).execute()
        assert again["meta"]["memory_write"] == {"status": "duplicate", "id": saved_id}
        updated = await Run(store, "c", second, model=model, today=today).execute()
        assert updated["meta"]["memory_write"] == {"status": "updated", "id": saved_id}
        assert len(requests) == 8
        assert (await recall(store, model, second))[0]["body"] == second
    assert len(store.rows("SELECT id FROM memories")) == 51
    assert not store.rows("SELECT id FROM memories WHERE body=?", (first,))


@pytest.mark.asyncio
async def test_chat_protocol_and_batches(monkeypatch, tmp_path):
    async def respond(request):
        assert request.url.host == "mock.invalid"
        assert request.url.path == "/v1/chat/completions"
        data = json.loads(request.content)
        assert data["model"] == "deepseek-flash"
        assert data["thinking"] == {"type":"disabled"}
        assert request.headers["authorization"] == "Bearer test"
        messages = data["messages"]
        prompt = messages[0]["content"]
        if data.get("tools") and "你负责路由" not in prompt:
            tool, = data["tools"]
            assert tool["function"]["parameters"]["required"] == ["day"]
            assert "title" not in tool["function"]["parameters"]["properties"]["day"]
            return completion(calls=[read_call(tool["function"]["name"])])
        if "你负责路由" in prompt:
            assert [t["function"]["name"] for t in data["tools"]] == ["save_memory"]
            assert messages[1:] == [{"role": "user", "content": "帮忙协调明天的安排"}]
            msg = {"intent":"plan", "day":"2026-11-02", "domains":["work","study","life"]}
        elif "逐条" in prompt:
            values = json.loads(messages[1]["content"])
            msg = {"bodies": [v + " 好的。" for v in values]}
        elif "原始 event_id" in prompt:
            assert '"memories":[{' in prompt
            assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool", "tool", "tool"]
            calls = messages[2]["tool_calls"]
            assert [c["function"]["name"] for c in calls] == ["read_work", "read_courses", "read_personal"]
            assert [c["id"] for c in calls] == [m["tool_call_id"] for m in messages[3:]]
            assert all("events" in json.loads(m["content"]) for m in messages[3:])
            msg = {"text":"建议安排在十七点", "change":{"event_id":"work-2026-11-02","start":"17:00","end":"17:45"}}
        else:
            assert "合并为300字" in prompt
            msg = {"text":"已找到资料"}
        return completion(msg)

    monkeypatch.setenv("PILOT_BASE_URL","https://mock.invalid/v1")
    monkeypatch.setenv("PILOT_MODEL","deepseek-flash")
    monkeypatch.setenv("PILOT_API_KEY","test")
    monkeypatch.delenv("PILOT_EMBED_MODEL",raising=False)
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    model = Model(http_client=client)
    model.count = len
    store = Store(tmp_path / "fake.sqlite", first=date(2026,11,1))
    result = await Run(store, "test", "帮忙协调明天的安排", model=model).execute()
    assert result["meta"]["tokens"] == 250
    assert result["meta"]["proposal"]["start"] == "17:00"
    model.budget = 128
    _, cursor = await compact(model, "", [{"id":1,"role":"user","content":"过往对话"*100}], "课表", None)
    assert cursor == 1
    assert await enrich(store, model) == 200
    assert model.tokens == 800
    await client.aclose()
    assert store.rows("SELECT body FROM notices")[0]["body"].endswith("好的。")


@pytest.mark.asyncio
async def test_native_follow_up_and_summary(monkeypatch, tmp_path):
    routed, answers, summaries = [], [], []

    async def respond(request):
        data = json.loads(request.content)
        messages = data["messages"]
        prompt = messages[0]["content"]
        if data.get("tools") and "你负责路由" not in prompt:
            # Simulate a provider which reuses an ID on the next turn.
            return completion(calls=[read_call("read_courses")])
        if "你负责路由" in prompt:
            routed.append(messages)
            return completion({"intent": "query", "day": "2026-11-02", "domains": ["study"]})
        if "合并为300字" in prompt:
            summaries.append(messages)
            return completion({"text": "已查询 11 月 2 日课表"})
        answers.append(messages)
        return completion({"text": "分布式系统"})

    monkeypatch.setenv("PILOT_BASE_URL", "https://mock.invalid/v1")
    monkeypatch.setenv("PILOT_MODEL", "mock")
    monkeypatch.setenv("PILOT_API_KEY", "test")
    monkeypatch.delenv("PILOT_EMBED_MODEL", raising=False)
    today = date(2026, 11, 1)
    cache = fakeredis.FakeRedis(decode_responses=True)
    store = Store(tmp_path / "conversation.sqlite", first=today, cache=cache)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = Model(http_client=client, max_retries=0)
        model.count, model.budget = len, 8192
        first = await Run(store, "a", "明天有什么课", model=model, today=today).execute()
        assert first["reply"] == "分布式系统"
        assert [m["role"] for m in answers[0]] == ["system", "user", "assistant", "tool"]
        assert answers[0][2]["tool_calls"][0]["id"] == answers[0][3]["tool_call_id"]
        assert json.loads(answers[0][3]["content"])["events"][0]["day"] == "2026-11-02"
        snapshot = store.context("a")
        cache.delete(store.context_cache.prefix + "a")
        assert store.context("a") == snapshot
        await Run(store, "a", "在哪里上？", model=model, today=today).execute()
        assert routed[1][1:] == [
            *answers[0][1:], {"role": "assistant", "content": first["reply"]},
            {"role": "user", "content": "在哪里上？"}
        ]
        assert all("body" not in m and "id" not in m and "meta" not in m for m in answers[1])
        ids = [m["tool_call_id"] for m in answers[1] if m["role"] == "tool"]
        assert len(set(ids)) == 2 and ids[-1] == answers[1][-2]["tool_calls"][0]["id"]

        model.budget = 128
        third = await Run(store, "a", "几点上课？", model=model, today=today).execute()
        assert third["meta"]["compressed"]
        assert summaries[0][1:-1] == [*answers[1][1:], {"role": "assistant", "content": "分布式系统"}]
        assert "已查询 11 月 2 日课表" in routed[2][0]["content"]
        assert routed[2][1:] == [{"role": "user", "content": "几点上课？"}]
    assert len(store.context("a")[1]) == 4
    assert len(store.history("a")) == 6
    assert len(store.rows("SELECT id FROM messages WHERE thread_id=?", ("a",))) == 12


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", [
    [read_call("decide_proposal")], [read_call("read_work", "2026-11-03")],
    [read_call("read_work"), read_call("read_work")],
])
async def test_invalid_native_requests_cannot_run(tmp_path, monkeypatch, requested):
    async def respond(request):
        data = json.loads(request.content)
        if data.get("tools") and "你负责路由" not in data["messages"][0]["content"]:
            return completion(calls=requested)
        return completion({"intent": "query", "day": "2026-11-02", "domains": ["work"]})

    monkeypatch.setenv("PILOT_BASE_URL", "https://mock.invalid/v1")
    monkeypatch.setenv("PILOT_MODEL", "mock")
    monkeypatch.setenv("PILOT_API_KEY", "test")
    store = Store(tmp_path / "scope.sqlite", first=BASE)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = Model(http_client=client, max_retries=0)
        model.count = len
        result = await Run(store, "a", "明天的会议", model=model, today=BASE).execute()
    assert result["meta"]["calls"] == [] and "proposal" not in result["meta"]
    assert "来源不可用" in result["reply"]
    assert [m["role"] for m in store.context("a")[1]] == ["user", "assistant"]


@pytest.mark.asyncio
async def test_judge_only_on_explicit_request(tmp_path, monkeypatch):
    seen = []

    async def respond(request):
        body = json.loads(request.content)
        switches = {k:body[k] for k in ("thinking", "enable_thinking") if k in body}
        seen.append((request.url.host, request.headers["authorization"], body["model"], switches))
        return httpx.Response(200, json={
            "id":"review-test", "object":"chat.completion", "model":"review", "created":0,
            "choices":[{"index":0,"finish_reason":"stop","message":{
                "role":"assistant","content":json.dumps({"passed":True,"reason":"与日程一致"})}}],
            "usage":{"prompt_tokens":20,"completion_tokens":10,"total_tokens":30}
        })

    monkeypatch.setenv("PILOT_BASE_URL", "https://chat.invalid/v1")
    monkeypatch.setenv("PILOT_API_KEY", "main-key")
    monkeypatch.setenv("PILOT_EVAL_MODEL", "review")
    monkeypatch.setenv("PILOT_EVAL_BASE_URL", "https://api.siliconflow.cn/v1")
    monkeypatch.setenv("PILOT_EVAL_API_KEY", "review-key")
    store = Store(tmp_path / "review.sqlite", first=BASE)
    case = next(cases())
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        judge = Model(http_client=client, judge=True)
        plain = await evaluate_case(case, store, Model(False))
        assert "review" not in plain and not seen
        reviewed = await evaluate_case(case, store, Model(False), judge)
    assert reviewed.pop("review")["passed"] is True and plain == reviewed
    assert judge.tokens == 30
    assert seen == [("api.siliconflow.cn","Bearer review-key","review",{"enable_thinking":False})]
