"""Direct delegation, private fixtures and no external requests."""
import asyncio
import json
import re
from datetime import date
from types import SimpleNamespace

import pytest

from pilot.graph import Run
from pilot.model import Answer, Model, PreferenceReview, Report
from pilot.orchestration import MAX_ROUNDS
from pilot.store import Store
from pilot.tools import ROLE_TOOLS, connect

FIRST = date(2026, 11, 1)
DAY = FIRST.isoformat()


def action(name, **args):
    return {"name": name, "id": "reused", "args": args}


def read(role, goal):
    return action(role + "_agent", goal=goal)


class Delegate(Model):
    def __init__(self, *turns):
        super().__init__(False)
        self.name = "mock"
        self.count = len
        self.turns = iter(turns)
        self.observed = []
        self.inputs = []
        self.reads = []

    async def delegate(self, prompt, messages, tools):
        names = {t["function"]["name"] for t in tools}
        assert names <= {"work_agent", "study_agent", "life_agent", "coordination_agent",
                         "save_memory", "propose_todo"}
        for tool in tools:
            if tool["function"]["name"].endswith("_agent"):
                params = tool["function"]["parameters"]
                assert set(params["properties"]) == {"goal"} and params["required"] == ["goal"]
                assert params["additionalProperties"] is False
        self.observed.append([json.loads(m["content"]) for m in messages if m["role"] == "tool"])
        return next(self.turns), "完成"

    async def request_read(self, messages, tool, day, domain):
        role = {"工作": "work", "学习": "study", "生活": "life"}[domain]
        assert day is None and {t["function"]["name"] for t in tool} == set(ROLE_TOOLS[role])
        assert all("domain" not in t["function"]["parameters"]["properties"] for t in tool)
        request = json.loads(messages[0]["content"])
        assert "question" not in request and request["today"] == DAY
        self.reads.append(request)
        goal = request["goal"]
        if messages[-1]["role"] == "tool":
            result = json.loads(messages[-1]["content"])
            if "messages" in result:
                return action("get_task", task_id=result["messages"][0]["task_id"])
            return None
        if request["todo"]:
            return action("get_task", task_id=request["todo"]["task_id"])
        if "导师" in goal:
            return action("search_messages", sender="周导师")
        date_match = re.search(r"\d{4}-\d{2}-\d{2}", goal)
        selected = date_match[0] if date_match else request["today"]
        name = {"工作": "read_work", "学习": "read_courses", "生活": "read_personal"}[domain]
        return action("read_meeting_notices" if "组会邀请" in goal else name, day=selected)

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
        [read("work", "查今天发布的组会邀请")],
        [read("study", f"查{tomorrow}的课表"), read("work", f"查{tomorrow}的实习日程")],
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
    assert [t["day"] for t in meta["tasks"]] == [DAY, tomorrow, tomorrow, tomorrow]
    assert [t["needs"] for t in meta["tasks"]] == [[], ["T1"], ["T1"], ["T1", "T2", "T3"]]
    assert len(model.observed[2]) == 3
    assert len([m for m in db.context("x")[1] if m["role"] == "tool"]) == 3


@pytest.mark.asyncio
async def test_direct_resume_keeps_strategy_and_selected_observation(db, monkeypatch):
    first = Delegate([read("work", "查2026-11-02发布的组会邀请")])
    pause = await Run(db, "x", "核对组会", model=first, today=FIRST, strategy="direct").execute()
    choice = pause["meta"]["waiting"]["choices"][1]
    monkeypatch.setenv("PILOT_ORCHESTRATION", "planned")
    resumed = Delegate([read("study", f"查{choice['date']}的课表")], [])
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
async def test_reusing_a_role_only_skips_verification_for_an_already_seen_todo(db):
    draft = action("propose_todo", domain="life", task_id="LF-001", action="complete")
    model = Delegate([read("life", "今天的个人日程")], [draft])
    out = await Run(db, "x", "查今天的个人日程，并完成 LF-001", model=model,
                    today=FIRST, strategy="direct").execute()
    assert [c["name"] for c in out["meta"]["calls"]] == ["read_personal", "get_task"]
    card = out["meta"]["proposal"]
    assert db.decide(card["id"], True)["status"] == "accepted"
    assert db.decide(card["id"], True)["status"] == "expired"
    assert db.rows("SELECT status,version FROM assignments WHERE id='LF-001'") == [
        {"status": "done", "version": 1}]

    model = Delegate([read("study", "查周导师实验的截止时间")],
                     [action("propose_todo", domain="study", task_id="ST-101", action="add")])
    out = await Run(db, "y", "查实验后加入待办", model=model, today=FIRST, strategy="direct").execute()
    assert [c["name"] for c in out["meta"]["calls"]] == ["search_messages", "get_task"]
    assert out["meta"]["proposal"]["status"] == "pending"


@pytest.mark.asyncio
async def test_retry_reuses_the_reader_decision_and_keeps_its_date(db, monkeypatch):
    monkeypatch.setattr("pilot.graph.backoff", lambda _: 0)
    model = Delegate([read("life", "查2026-11-03的个人安排")], [])
    attempts = []
    async with connect(db) as call:
        async def flaky(name, args):
            attempts.append((name, args))
            if len(attempts) == 1:
                raise TimeoutError()
            return await call(name, args)
        flaky.schemas = call.schemas
        out = await Run(db, "x", "查后天安排", model=model, today=FIRST, strategy="direct").execute(flaky)
    assert attempts == [("read_personal", {"day": "2026-11-03"})] * 2
    assert len(model.reads) == 2  # choose, then stop
    assert out["meta"]["route"]["day"] == "2026-11-03"
    assert out["meta"]["status"] == "completed"


@pytest.mark.asyncio
async def test_direct_bounds_and_permissions(db):
    model = Delegate(*[[read("study", f"查2026-11-0{i+1}的课表")] for i in range(MAX_ROUNDS)])
    result = await Run(db, "x", "跨天查课", model=model, today=FIRST, strategy="direct").execute()
    assert len(result["meta"]["tasks"]) == MAX_ROUNDS
    query = read("study", "查今天课表")
    duplicate = Delegate([query], [query])
    result = await Run(db, "y", "查课", model=duplicate, today=FIRST, strategy="direct").execute()
    assert len(result["meta"]["calls"]) == 1


@pytest.mark.asyncio
async def test_specialist_uses_its_own_receipt_before_returning(db):
    model = Delegate([read("study", "查周导师实验的截止时间")], [])
    out = await Run(db, "x", "实验什么时候交？", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["calls"] == [
        {"name": "search_messages", "sender": "周导师"}, {"name": "get_task", "task_id": "ST-101"}]
    assert len(model.observed) == 2
    assert model.observed[1][0]["task"]["due_at"] == "2026-11-04 21:00"
    assert len(model.reads) == 3 and len(out["meta"]["tasks"]) == 1


@pytest.mark.asyncio
async def test_combined_calendar_and_invitation_reach_coordination(db):
    class WorkReader(Delegate):
        request_read = Model.request_read

        async def _invoke(self, prompt, messages, tools):
            assert "基准日 None" not in prompt and "today" in prompt
            names = {t["function"]["name"] for t in tools}
            if names == set(ROLE_TOOLS["study"]):
                choice = action("read_courses", day="2026-11-02") if len(messages) == 1 else None
            elif len(messages) == 1:
                assert names == set(ROLE_TOOLS["work"])
                choice = action("read_work", day="2026-11-02")
            else:
                choice = action("read_meeting_notices", day=DAY)
            return SimpleNamespace(tool_calls=[choice] if choice else [], invalid_tool_calls=[])

    model = WorkReader([read("work", "查明天的实习安排和今天发布的组会邀请")],
                       [read("study", "查2026-11-02的课表"), read("coordination", "核实冲突")])
    out = await Run(db, "x", "核实日程冲突", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "completed"
    result = model.inputs[-1]["inputs"]["T1"]
    assert result["meeting"]["date"] == "2026-11-02"
    assert {e["day"] for e in result["events"]} == {"2026-11-02"}


@pytest.mark.asyncio
async def test_repeated_role_keeps_per_task_dates_and_goals(db):
    days = ["2026-11-02", "2026-11-03"]
    model = Delegate([read("study", f"查{d}的课表") for d in days], [])
    out = await Run(db, "x", "比较两天的课表", model=model, today=FIRST, strategy="direct").execute()
    assert [t["day"] for t in out["meta"]["tasks"]] == days
    assert all(t["day"] is None and t["tool"] is None for t in out["meta"]["route"]["tasks"])
    for result, day in zip(model.observed[1], days, strict=True):
        assert result["day"] == day and {event["day"] for event in result["events"]} == {day}


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"tool": "read_personal"}, {"day": DAY}, {"args": {"day": DAY}}])
async def test_supervisor_cannot_set_reader_parameters(db, extra):
    model = Delegate([action("life_agent", goal="查生活安排", **extra)])
    out = await Run(db, "x", "查生活安排", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "failed" and not out["meta"]["calls"] and not model.reads


@pytest.mark.asyncio
@pytest.mark.parametrize("decision, reason", [
    (action("read_work", day=DAY), "工具或参数未授权"),
    (action("get_task", domain="work", task_id="WK-101"), "工具参数超出范围"),
    (action("read_personal", day="2026-02-30"), "查询日期或日期范围无效"),
    (action("read_personal"), "缺少查询日期"),
])
async def test_reader_rejects_invalid_decisions_before_mcp(db, decision, reason):
    class InvalidReader(Delegate):
        async def request_read(self, *args):
            return decision

    model = InvalidReader([read("life", "查生活安排")])
    out = await Run(db, "x", "查生活安排", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "failed" and not out["meta"]["calls"]
    assert any(reason in entry["detail"] for entry in out["meta"]["trace"])


@pytest.mark.asyncio
async def test_direct_mixed_memory_and_read(db):
    model = Delegate([action("save_memory", content="周二晚上只看书"), read("study", "查今天课表")], [])
    result = await Run(db, "x", "周二晚上只看书，查一下课表", model=model, today=FIRST,
                       strategy="direct").execute()
    assert result["meta"]["memory_write"]["status"] == "added"
    assert [c["name"] for c in result["meta"]["calls"]] == ["save_memory", "read_courses"]
