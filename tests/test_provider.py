"""Exercise the real chat client against an in-process fake HTTP endpoint."""
from datetime import date
import json
import asyncio

import httpx
import pytest

from pilot.generate import enrich
from pilot.evaluate import cases, evaluate_case, BASE
from pilot.graph import Run
from pilot.memory import compact
from pilot.model import Model
from pilot.store import Store


@pytest.mark.asyncio
async def test_chat_protocol_and_batches(monkeypatch, tmp_path):
    async def respond(request):
        assert request.url.host == "mock.invalid"
        assert request.url.path == "/v1/chat/completions"
        data = json.loads(request.content)
        assert data["model"] == "dsv4.1f1214"
        assert data["thinking"] == {"type":"disabled"}
        assert request.headers["authorization"] == "Bearer test"
        prompt = data["messages"][0]["content"]
        values = json.loads(data["messages"][1]["content"])
        if "你负责路由" in prompt:
            msg = {"intent":"plan", "day":"2026-11-02", "domains":["work"]}
        elif "逐条" in prompt:
            msg = {"bodies": [v + " 好的。" for v in values]}
        elif "原始 event_id" in prompt:
            assert len(values["sources"]) == 3 and values["memories"]
            msg = {"text":"建议安排在十七点", "change":{"event_id":"work-2026-11-02","start":"17:00","end":"17:45"}}
        else:
            await asyncio.sleep(0)
            msg = {"text":"已找到资料"}
        return httpx.Response(200, json={
            "id":"chatcmpl-test", "object":"chat.completion", "model":"fake-model", "created":0,
            "choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant","content":json.dumps(msg)}}],
            "usage":{"prompt_tokens":30,"completion_tokens":20,"total_tokens":50}
        })

    monkeypatch.setenv("PILOT_BASE_URL","https://mock.invalid/v1")
    monkeypatch.setenv("PILOT_MODEL","dsv4.1f1214")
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
    _, cursor = await compact(model, "", [{"id":1,"role":"user","body":"过往对话"*100}], "课表", None)
    assert cursor == 1
    assert await enrich(store, model) == 200
    assert model.tokens == 800
    await client.aclose()
    assert store.rows("SELECT body FROM notices")[0]["body"].endswith("好的。")


@pytest.mark.asyncio
async def test_judge_only_on_explicit_request(tmp_path, monkeypatch):
    seen = []

    async def respond(request):
        body = json.loads(request.content)
        seen.append((request.url.host, request.headers["authorization"], body["model"], body["thinking"]))
        return httpx.Response(200, json={
            "id":"review-test", "object":"chat.completion", "model":"review", "created":0,
            "choices":[{"index":0,"finish_reason":"stop","message":{
                "role":"assistant","content":json.dumps({"passed":True,"reason":"与日程一致"})}}],
            "usage":{"prompt_tokens":20,"completion_tokens":10,"total_tokens":30}
        })

    monkeypatch.setenv("PILOT_BASE_URL", "https://chat.invalid/v1")
    monkeypatch.setenv("PILOT_API_KEY", "main-key")
    monkeypatch.setenv("PILOT_EVAL_MODEL", "review")
    monkeypatch.setenv("PILOT_EVAL_BASE_URL", "https://judge.invalid/v1")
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
    assert seen == [("judge.invalid","Bearer review-key","review",{"type":"disabled"})]
