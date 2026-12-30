import asyncio
import json
from datetime import date
import pytest
from fastapi.testclient import TestClient

from pilot.api import create_app
from pilot.graph import Run, proposal
from pilot.model import Model, Route, Shift, Answer, Report
from pilot.store import Store
from pilot.tools import connect

TODAY = date(2026, 11, 1)
DAY = "2026-11-02"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("PILOT_MODEL", raising=False)
    monkeypatch.delenv("PILOT_EMBED_MODEL", raising=False)
    return Store(tmp_path / "test.db", first=TODAY)


def task(store, question="协调明天的安排", thread="a", model=None):
    return Run(store, thread, question, model=model, today=TODAY)


@pytest.mark.asyncio
async def test_query_routes(store):
    one = await task(store, "明天有什么课").execute()
    assert one["meta"]["calls"] == [{"name": "read_courses", "day": DAY}]
    assert "分布式系统" in one["reply"]
    two = await task(store, "明天的课程和会议").execute()
    assert {r["name"] for r in two["meta"]["calls"]} == {"read_courses", "read_work"}
    assert all("Coordination Agent" != e["node"] for e in two["meta"]["trace"])
    assert (await task(store, "你好").execute())["meta"]["calls"] == []


@pytest.mark.asyncio
async def test_parallel_barrier_and_one_merge(store):
    barrier = asyncio.Barrier(3)
    finished = []
    async with connect(store) as call:
        async def gated(name, args):
            # Sequential code deadlocks at this barrier, even on a very fast laptop.
            await asyncio.wait_for(barrier.wait(), 4)
            result = await call(name, args)
            finished.append(name)
            return result
        run = task(store)
        response = await run.execute(gated)
    assert len(finished) == 3
    assert [e["detail"] for e in run.trace].count("汇总 3 个来源") == 1
    assert any(e["node"] == "Coordination Agent" for e in run.trace)
    assert response["meta"]["tasks"][-1]["agent"] == "coordination"
    assert response["meta"]["proposal"]["start"] == "16:00"
    assert {m["kind"] for m in response["meta"]["memories"]} == {"semantic", "episodic"}


@pytest.mark.asyncio
async def test_fault_does_not_plan(store):
    async def fault(name, args):
        if name == "read_courses":
            raise TimeoutError()
        return {"events": []}
    result = await task(store).execute(fault)
    assert "学习来源不可用" in result["reply"]
    assert "proposal" not in result["meta"]
    messages = store.context("a")[1]
    study = next(c for c in messages[1]["tool_calls"] if c["function"]["name"] == "read_courses")
    responses = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m["role"] == "tool"}
    assert len(responses) == 3 and responses[study["id"]] == {"error": "来源不可用"}


@pytest.mark.asyncio
async def test_confirm_once_replan_cancel_and_race(store):
    async def propose(thread, question="协调明天的安排"):
        result = await task(store, question, thread).execute()
        return result["meta"]["proposal"]["id"]
    first = await propose("a")
    new = await propose("a", "换个时间")
    assert store.decide(first, True)["status"] == "expired"
    assert store.decide(new, False)["status"] == "cancelled"
    a, b = await propose("b"), await propose("c")
    assert store.events(DAY, "work")[0]["version"] == 0
    async with connect(store, approval=True) as call:
        assert (await call("decide_proposal", {"proposal_id": a, "accept": True}))["status"] == "accepted"
    assert store.decide(a, True)["status"] == "expired"
    assert store.decide(b, True)["status"] == "stale"
    assert store.events(DAY, "work")[0]["start_at"] == "16:00"
    assert store.history("c")[-2]["meta"]["proposal"]["status"] == "stale"
    assert len(store.rows("SELECT * FROM memories")) == 51


@pytest.mark.asyncio
async def test_model_controls_selection_and_time(store):
    class Stub(Model):
        name = "test"
        def __init__(self):
            super().__init__(False)
            self.name = "test"
        def count(self, text):
            return len(text)
        async def request_read(self, messages, tool, day, domain):
            name = tool["function"]["name"]
            return {"id": "call_" + name, "name": name, "args": {"day": day}}
        async def ask(self, schema, instruction, data, *, messages=None, tool=None):
            if schema is Route:
                return Route(intent="plan", day=DAY, domains=["work"])
            if schema is Report:
                return Report(text="已读取")
            assert schema is Answer and sum(m["role"] == "tool" for m in messages) == 1
            return Answer(text="试试十七点", change=Shift(event_id=f"work-{DAY}", start="17:00", end="17:45"))
    result = await task(store, "帮我处理一下", model=Stub()).execute()
    assert result["meta"]["calls"] == [{"name": "read_work", "day": DAY}]
    assert result["meta"]["proposal"]["start"] == "17:00"
    with pytest.raises(ValueError):
        proposal(Shift(event_id=f"am-{DAY}", start="17:00", end="17:45"), store.events(DAY), DAY)


@pytest.mark.asyncio
async def test_summary_threshold(store):
    model = Model(False)
    model.budget = 160
    first = await task(store, "查一下明天的所有日程", model=model).execute()
    assert not first["meta"]["compressed"]
    second = await task(store, "明天的课程", model=model).execute()
    assert second["meta"]["compressed"]
    messages = store.context("a")[1]
    assert [m["role"] for m in messages] == ["user", "assistant", "tool", "assistant"]
    assert messages[1]["tool_calls"][0]["id"] == messages[2]["tool_call_id"]
    assert len(store.history("a")) == 4


def test_sse_and_persistence(store):
    with TestClient(create_app(store)) as client:
        body = client.post("/api/chat", json={"question": f"协调 {DAY} 的安排"}).text
        assert "event: trace" in body and "event: result" in body
        thread = client.get("/api/home").json()["threads"][0]["id"]
        pid = client.get(f"/api/chat/{thread}").json()[-1]["meta"]["proposal"]["id"]
        assert client.post(f"/api/proposals/{pid}", json={"decision":"cancel"}).json()["status"] == "cancelled"
