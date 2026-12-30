"""Direct delegation, private fixtures and no external requests."""
import asyncio
import json
from datetime import date

import pytest

from pilot.graph import Run
from pilot.model import Answer, Model, PreferenceReview, Report
from pilot.orchestration import MAX_ROUNDS
from pilot.store import Store
from pilot.tools import connect

FIRST = date(2026, 11, 1)
DAY = FIRST.isoformat()


def action(name, **args):
    return {"name": name, "id": "reused", "args": args}


def read(role, day, tool, goal="查事实"):
    return action(role + "_agent", goal=goal, day=day, tool=tool)


class Delegate(Model):
    def __init__(self, *turns):
        super().__init__(False)
        self.name = "mock"
        self.count = len
        self.turns = iter(turns)
        self.observed = []
        self.inputs = []

    async def delegate(self, prompt, messages, tools):
        self.observed.append([json.loads(m["content"]) for m in messages if m["role"] == "tool"])
        return next(self.turns), "完成"

    async def request_read(self, messages, tool, day, domain):
        name = tool["function"]["name"]
        args = {"day": day}
        if name == "get_task":
            args = {"task_id": json.loads(messages[0]["content"])["todo"]["task_id"]}
        return action(name, **args)

    async def ask(self, schema, instruction, data, *, messages=None, **kwargs):
        self.inputs.append(data)
        if schema is Answer:
            return Answer(text="协调完成")
        if schema is PreferenceReview:
            return PreferenceReview(action="add")
        assert schema is Report  # No Route or planning schema on this path.
        return Report(text="已汇总")


@pytest.fixture
def db(tmp_path):
    return Store(tmp_path / "direct.db", first=FIRST)


@pytest.mark.asyncio
async def test_direct_observes_day_then_delegates_parallel_workers(db):
    tomorrow = "2026-11-02"
    model = Delegate(
        [read("work", DAY, "read_meeting_notices")],
        [read("study", tomorrow, "read_courses"), read("work", tomorrow, "read_work")],
        [action("coordination_agent", goal="核对冲突")])
    ready = asyncio.Event()
    calendars = []
    async with connect(db) as client:
        async def invoke(name, args):
            if name in ("read_courses", "read_work"):
                calendars.append(args["day"])
                if len(calendars) == 2:
                    ready.set()
                await asyncio.wait_for(ready.wait(), 2)
            return await client(name, args)
        invoke.schemas = client.schemas
        result = await Run(db, "x", "查通知并协调", model=model, today=FIRST, strategy="direct").execute(invoke)
    meta = result["meta"]
    assert result["reply"] == "协调完成" and meta["strategy"] == "direct"
    assert model.observed[1][0]["date"] == tomorrow
    assert calendars == [tomorrow, tomorrow]
    assert [t["needs"] for t in meta["tasks"]] == [[], ["T1"], ["T1"], ["T1", "T2", "T3"]]
    assert len(model.observed[2]) == 3
    assert len([m for m in db.context("x")[1] if m["role"] == "tool"]) == 3


@pytest.mark.asyncio
async def test_direct_resume_keeps_strategy_and_selected_observation(db, monkeypatch):
    first = Delegate([read("work", "2026-11-02", "read_meeting_notices")])
    pause = await Run(db, "x", "核对组会", model=first, today=FIRST, strategy="direct").execute()
    choice = pause["meta"]["waiting"]["choices"][1]
    monkeypatch.setenv("PILOT_ORCHESTRATION", "planned")
    resumed = Delegate([read("study", choice["date"], "read_courses")], [])
    row, = db.open_runs()
    result = await Run.reopen(db, row, model=resumed).execute(choice=choice["id"])
    assert resumed.observed[0][0]["meeting"] == choice
    assert result["meta"]["strategy"] == "direct"
    assert [m["name"] for m in result["meta"]["calls"]] == ["read_meeting_notices", "read_courses"]


@pytest.mark.asyncio
async def test_direct_draft_is_not_a_write(db):
    model = Delegate([action("propose_todo", domain="life", task_id="LF-001", action="complete")])
    result = await Run(db, "x", "完成生活待办 LF-001", model=model, today=FIRST, strategy="direct").execute()
    card = result["meta"]["proposal"]
    assert card["task_id"] == "LF-001" and card["status"] == "pending"
    assert db.rows("SELECT status FROM assignments WHERE id='LF-001'")[0]["status"] == "open"
    assert db.decide(card["id"], False)["status"] == "cancelled"


@pytest.mark.asyncio
async def test_direct_bounds_and_permissions(db):
    model = Delegate(*[[read("study", f"2026-11-0{i+1}", "read_courses")] for i in range(MAX_ROUNDS)])
    result = await Run(db, "x", "跨天查课", model=model, today=FIRST, strategy="direct").execute()
    assert len(result["meta"]["tasks"]) == MAX_ROUNDS
    query = read("study", DAY, "read_courses")
    duplicate = Delegate([query], [query])
    result = await Run(db, "y", "查课", model=duplicate, today=FIRST, strategy="direct").execute()
    assert len(result["meta"]["calls"]) == 1
    bad = Delegate([read("life", DAY, "read_work")])
    result = await Run(db, "z", "越权", model=bad, today=FIRST, strategy="direct").execute()
    assert result["meta"]["status"] == "failed" and not result["meta"]["calls"]


@pytest.mark.asyncio
async def test_direct_mixed_memory_and_read(db):
    model = Delegate([action("save_memory", content="周二晚上只看书"), read("study", DAY, "read_courses")], [])
    result = await Run(db, "x", "周二晚上只看书，查一下课表", model=model, today=FIRST,
                       strategy="direct").execute()
    assert result["meta"]["memory_write"]["status"] == "added"
    assert [c["name"] for c in result["meta"]["calls"]] == ["save_memory", "read_courses"]
