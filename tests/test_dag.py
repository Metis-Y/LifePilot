"""Phase 2 invariants. No model calls leave the process."""
import asyncio
import json
from collections import Counter
from datetime import date

import pytest
from fastapi.testclient import TestClient

from pilot.api import create_app
from pilot.dag import Task, merge_results, progress, ready, validate_graph
from pilot.graph import Run
from pilot.model import Answer, Model, Route
from pilot.planning import meeting_plan, validate_plan
from pilot.store import Store
from pilot.tools import connect

FIRST = date(2026, 11, 1)
REQUEST = "今天通知里的组会和那天的课、实习会议冲突吗？"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("PILOT_MODEL", "")
    monkeypatch.setenv("PILOT_EMBED_MODEL", "")
    monkeypatch.setattr("pilot.graph.backoff", lambda _: 0)
    return Store(tmp_path / "durable.sqlite", first=FIRST)


def test_generic_dag_supports_repeated_roles_and_independent_outputs():
    # No calendar, fixed agent roster, or required final coordination node.
    tasks = [
        Task(id="inbox", agent="reader"),
        Task(id="project", agent="reader"),
        Task(id="replies", agent="reviewer", needs=["inbox"]),
        Task(id="todos", agent="reviewer", needs=["inbox", "project"]),
    ]
    validate_graph(tasks)
    steps = [task.model_dump() for task in tasks]
    done = {"status": "success", "attempt": 1}
    assert ready(steps, {}) == steps[:2]
    reports = {"inbox": done, "project": {"status": "retry", "attempt": 1}}
    assert ready(steps, reports) == steps[1:3]
    reports = merge_results(reports, {"replies": done, "project": {"status": "failed", "attempt": 2}})
    assert not ready(steps, reports)
    assert [r["status"] for r in progress(steps, reports, final=True)] == [
        "success", "failed", "success", "blocked"]
    recovered = merge_results(reports, {"project": {"status": "success", "attempt": 3}})
    assert ready(steps, recovered) == steps[3:]
    assert progress(steps, recovered)[-1]["status"] == "pending"


@pytest.mark.asyncio
async def test_resume_checkpoint_with_legacy_role(store):
    class OldRun(Run):
        async def supervisor(self, state):
            data = await super().supervisor(state)
            data["tasks"][-1]["agent"] = "schedule"
            data["route"]["tasks"][-1]["agent"] = "schedule"
            return data

    first = OldRun(store, "legacy", "明天通知里的组会和课、实习会议冲突吗？", today=FIRST)
    paused = await first.execute()
    selected = paused["meta"]["waiting"]["choices"][0]["id"]
    db = Store(store.path)
    row, = db.open_runs()
    result = await Run.reopen(db, row).execute(choice=selected)
    meta = result["meta"]
    assert meta["tasks"][-1]["agent"] == meta["route"]["tasks"][-1]["agent"] == "coordination"
    assert meta["tasks"][-1]["status"] == "success"
    assert meta["tasks"][-1]["day"] == meta["route"]["day"] == "2026-11-03"
    assert len(meta["calls"]) == 3


@pytest.mark.parametrize("fault", ["duplicate", "unknown", "wrong_field", "cycle", "undeclared", "non_date"])
def test_plan_rejects_invalid_dependencies(fault):
    tasks = meeting_plan(["study", "work"])
    if fault == "duplicate":
        tasks[2].id = "T2"
    elif fault == "unknown":
        tasks[1].needs = ["T0"]
    elif fault == "wrong_field":
        tasks[2].inputs = {"context": "T1.password"}
    elif fault == "cycle":
        tasks[1].needs.append("T3")
        tasks[2].needs.append("T2")
    elif fault == "undeclared":
        tasks[2].inputs = {"other": "T2.events"}
    else:
        tasks[2].inputs = {"day": "T1.meeting.title"}
    with pytest.raises(ValueError):
        validate_plan(tasks)


@pytest.mark.asyncio
async def test_notice_output_drives_two_parallel_reads(store):
    barrier = asyncio.Barrier(2)
    calls = []

    class Planner(Model):
        async def ask(self, schema, instruction, data, **kwargs):
            if schema is Route:
                assert "coordination" in instruction
                return Route(intent="plan", day=FIRST.isoformat(), domains=[], tasks=meeting_plan(["study", "work"]))
            assert schema is Answer
            assert "Coordination Agent" in instruction and "优先级" in instruction
            assert data["selected_meeting"]["date"] == data["day"] == "2026-11-02"
            return Answer(text="课程和实习会议均冲突")

        async def request_read(self, messages, tool, day, domain):
            assert [m["role"] for m in messages] == ["user"]
            request = json.loads(messages[0]["content"])
            assert request["question"] == REQUEST and request["today"] == FIRST.isoformat()
            assert request["weekday"] == "星期日" and "now" not in request
            return dict(id="same", name=tool["function"]["name"], args={"day": day})

    model = Planner(False)
    model.name = "local-stub"
    model.count = len
    async with connect(store) as real:
        async def gated(name, args):
            calls.append((name, args["day"]))
            if name != "read_meeting_notices":
                assert calls[0] == ("read_meeting_notices", "2026-11-01")
                await asyncio.wait_for(barrier.wait(), 2)
            return await real(name, args)
        gated.schemas = real.schemas
        result = await Run(store, "a", REQUEST, model=model, today=FIRST).execute(gated)
    assert sorted(calls[1:]) == [("read_courses", "2026-11-02"), ("read_work", "2026-11-02")]
    assert result["reply"] == "课程和实习会议均冲突"
    assert [r["status"] for r in result["meta"]["tasks"]] == ["success"] * 4
    assert [m["role"] for m in store.context("a")[1]] == [
        "user", "assistant", "tool", "assistant", "tool", "tool", "assistant"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failures,error,attempts,final", [
    (1, TimeoutError, 2, "success"), (3, TimeoutError, 3, "blocked"), (2, PermissionError, 1, "blocked"),
])
async def test_retry_is_local_and_failures_keep_partial_results(store, failures, error, attempts, final):
    count = Counter()
    async with connect(store) as call:
        async def unstable(name, args):
            count[name] += 1
            if name == "read_work" and count[name] <= failures:
                raise error()
            return await call(name, args)

        result = await Run(store, "a", REQUEST, today=FIRST).execute(unstable)
    meta = result["meta"]
    assert count == {"read_work": attempts, "read_courses": 1, "read_meeting_notices": 1}
    task = next(t for t in meta["tasks"] if t["agent"] == "work" and not t["notice"])
    assert task["attempt"] == attempts
    assert meta["tasks"][-1]["status"] == final
    assert "分布式系统" in result["reply"] and "proposal" not in meta
    if final == "blocked":
        assert meta["status"] == "failed" and not meta["memories"]


def result_of(response):
    response.raise_for_status()
    return json.loads(response.text.split("event: result\ndata: ")[1])


def test_choose_after_restart_and_deny_replay(store):
    with TestClient(create_app(store)) as client:
        first = result_of(client.post("/api/chat", json={"question": "2026-11-02 通知的组会和课、实习会议冲突吗"}))
        assert first["meta"]["status"] == "waiting"
        assert not store.history(first["thread"])
    with TestClient(create_app(Store(store.path))) as client:
        row, = client.get("/api/home").json()["runs"]
        endpoint = f"/api/runs/{row['id']}/resume"
        assert client.post(endpoint, json={"choice": "invented"}).status_code == 422
        assert client.post("/api/chat", json={"thread": first["thread"], "question": "改天"}).status_code == 409
        selection = {"choice": row["waiting"]["choices"][1]["id"]}
        second = result_of(client.post(endpoint, json=selection))
        assert second["thread"] == first["thread"] and second["meta"]["run_id"] == row["id"]
        assert second["meta"]["route"]["day"] == "2026-11-04"
        assert [c["day"] for c in second["meta"]["calls"]] == ["2026-11-02", "2026-11-04", "2026-11-04"]
        assert not client.get("/api/home").json()["runs"]
        assert client.post(endpoint, json=selection).status_code == 404
        assert len(store.history(first["thread"])) == 2


@pytest.mark.asyncio
async def test_resume_after_last_checkpoint_without_repeating_model_or_reads(store, monkeypatch):
    run = Run(store, "a", "协调明天的安排", today=FIRST)

    def interrupt_save(*args):
        raise RuntimeError("simulated crash before committing dialogue")

    with monkeypatch.context() as ctx:
        ctx.setattr(store, "save_turn", interrupt_save)
        async with connect(store) as call:
            with pytest.raises(RuntimeError):
                await run.execute(call)
    assert not store.history("a")
    new = Store(store.path)
    row, = new.open_runs()

    async def unexpected(*args):
        pytest.fail("a terminal checkpoint must not issue another tool call")

    result = await Run.reopen(new, row).execute(unexpected)
    assert result["meta"]["run_id"] == run.run_id
    assert not new.save_turn("a", "duplicate", "reply", result["meta"], None, "", 0)
    assert len(new.history("a")) == 2
    assert len(new.rows("SELECT * FROM proposals")) == 1
    assert not new.open_runs()


@pytest.mark.asyncio
async def test_reject_cycle_before_calling_any_reader(store, monkeypatch):
    run = Run(store, "a", REQUEST, today=FIRST)

    async def cycle():
        tasks = meeting_plan(["study", "work"])
        tasks[1].needs.append("T3")
        tasks[2].needs.append("T2")
        return Route(intent="plan", domains=[], day=FIRST.isoformat(), tasks=tasks)

    monkeypatch.setattr(run, "route_request", cycle)
    result = await run.execute()
    assert result["meta"]["status"] == "failed"
    assert not result["meta"]["calls"] and not store.open_runs()


@pytest.mark.asyncio
async def test_crash_between_attempts_keeps_successes_and_retry_count(store, monkeypatch):
    run = Run(store, "a", REQUEST, today=FIRST)
    counts = Counter()
    async with connect(store) as call:
        async def flaky(name, args):
            counts[name] += 1
            if name == "read_courses" and counts[name] < 3:
                raise TimeoutError()
            return await call(name, args)

        def stop_on_retry(state):
            if any(r["status"] == "retry" for r in state["reports"].values()):
                raise RuntimeError("simulated worker restart")
            return Run.gate(run, state)

        monkeypatch.setattr(run, "gate", stop_on_retry)
        with pytest.raises(RuntimeError, match="simulated worker restart"):
            await run.execute(flaky)
        reopened = Store(store.path)
        row, = reopened.open_runs()
        result = await Run.reopen(reopened, row).execute(flaky)
    assert counts == {"read_meeting_notices": 1, "read_courses": 3, "read_work": 1}
    assert result["meta"]["status"] == "completed"
    assert Counter(c["name"] for c in result["meta"]["calls"]) == counts
    assert result["meta"]["tasks"][1]["attempt"] == 3


def test_cancel_does_not_invalidate_previous_proposal_or_block_a_new_goal(store):
    with TestClient(create_app(store)) as client:
        first = result_of(client.post("/api/chat", json={"question": "协调 2026-11-02 的安排"}))
        thread = first["thread"]
        active = {"thread": thread, "question": "2026-11-02 通知里的组会和课程冲突吗"}
        waiting = result_of(client.post("/api/chat", json=active))
        rid = waiting["meta"]["run_id"]
        assert client.post(f"/api/runs/{rid}/cancel").status_code == 200
        assert client.post(f"/api/runs/{rid}/resume", json={}).status_code == 404
        assert not store.open_runs()
        done = result_of(client.post("/api/chat", json={"thread": thread, "question": REQUEST.replace("今天", "2026-11-01")}))
        assert done["meta"]["run_id"] != rid and done["meta"]["status"] == "completed"
        assert store.history(thread)[1]["meta"]["proposal"]["status"] == "pending"
