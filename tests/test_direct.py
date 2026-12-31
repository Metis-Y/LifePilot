"""Direct delegation, private fixtures and no external requests."""
import asyncio
import json
import re
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pilot.graph import Run
from pilot.model import Answer, Model, PreferenceReview, Report
from pilot.orchestration import MAX_ROUNDS
from pilot.planning import MAX_GOAL_LENGTH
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
                         "save_memory", "propose_todo", "request_selection"}
        if "request_selection" in names:
            assert any(json.loads(m["content"]).get("candidates") for m in messages if m["role"] == "tool")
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
        if "助教" in goal:
            return action("search_messages", sender="数据库助教")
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


class BatchReader(Delegate):
    """Use the real model adapter with scripted native tool responses."""
    request_read = Model.request_read

    def __init__(self, *batches, role="study"):
        super().__init__([read(role, "核对本领域的事项")], [])
        self.batches = iter(batches)

    async def _invoke(self, prompt, messages, tools, *, parallel):
        assert parallel
        self.reads.append(messages)
        return SimpleNamespace(tool_calls=next(self.batches), invalid_tool_calls=[])


@pytest.mark.asyncio
async def test_one_local_clock_for_supervisor_reader_and_coordination(db, monkeypatch):
    moment = datetime(2026, 11, 1, 23, 59, 58).astimezone()
    local = Mock()
    local.now.return_value = moment
    monkeypatch.setattr("pilot.graph.datetime", local)
    expected = dict(today=DAY, weekday="星期日", now=moment.isoformat(timespec="seconds"))

    class TimedDelegate(Delegate):
        async def delegate(self, prompt, messages, tools):
            assert expected.items() <= json.loads(prompt.splitlines()[-1].split("：", 1)[1]).items()
            return await super().delegate(prompt, messages, tools)

    model = TimedDelegate([read("study", "查明天的课表 2026-11-02")],
                          [read("coordination", "安排复习时间")])
    out = await Run(db, "x", "帮我安排明天的复习", model=model, strategy="direct").execute()
    local.now.assert_called_once_with()
    assert all(expected.items() <= context.items() for context in model.reads + model.inputs)
    assert out["meta"]["calls"] == [{"name": "read_courses", "day": "2026-11-02"}]
    assert out["meta"]["route"]["day"] == "2026-11-02"


@pytest.mark.asyncio
async def test_clock_reply_needs_no_reader_or_business_tool(db, monkeypatch):
    local = Mock()
    local.now.return_value = datetime(2026, 11, 1, 8, 15).astimezone()
    monkeypatch.setattr("pilot.graph.datetime", local)

    class ClockReply(Delegate):
        async def delegate(self, prompt, messages, tools):
            context = json.loads(prompt.splitlines()[-1].split("：", 1)[1])
            return [], f"{context['weekday']} {context['now'][11:16]}"

    model = ClockReply()
    result = await Run(db, "x", "今天星期几，现在几点？", model=model, strategy="direct").execute()
    assert result["reply"] == "星期日 08:15"
    assert not model.reads and not result["meta"]["calls"] and not result["meta"]["tasks"]


@pytest.mark.asyncio
async def test_date_only_run_does_not_inject_real_clock(db):
    model = Delegate([read("study", "查课表")], [])
    await Run(db, "x", "今天的课表", model=model, strategy="direct", today=FIRST).execute()
    assert model.inputs and model.reads
    for context in model.inputs + model.reads:
        assert context["today"] == DAY and context["weekday"] == "星期日" and "now" not in context


@pytest.mark.asyncio
async def test_parallel_reads_then_dependent_lookup_share_one_turn(db):
    model = BatchReader(
        [action("search_messages", sender="数据库助教"), action("read_courses", day=DAY),
         action("search_messages", sender="数据库助教", end=DAY)],
        [action("read_courses", day=DAY), action("get_task", task_id="ST-102")])
    barrier = asyncio.Barrier(2)
    calendar_done = asyncio.Event()
    async with connect(db) as call:
        async def gated(name, args):
            if name == "get_task":
                assert calendar_done.is_set()
                return await call(name, args)
            await asyncio.wait_for(barrier.wait(), 2)
            if name == "search_messages":
                assert args == {"domain": "study", "sender": "数据库助教", "end": DAY}
                await asyncio.wait_for(calendar_done.wait(), 2)
            payload = await call(name, args)
            if name == "read_courses":
                calendar_done.set()
            return payload
        gated.schemas = call.schemas
        out = await Run(db, "x", "查课表及实验要求", model=model, today=FIRST, strategy="direct").execute(gated)
    assert out["meta"]["status"] == "completed"
    assert [r["name"] for r in out["meta"]["calls"]] == ["search_messages", "read_courses", "get_task"]
    assert len(model.reads) == 2
    user, assistant, first, second = model.reads[1]
    assert json.loads(user["content"])["remaining_reads"] == 1
    assert first["tool_call_id"] != second["tool_call_id"]
    assert [c["id"] for c in assistant["tool_calls"]] == [first["tool_call_id"], second["tool_call_id"]]
    assert json.loads(first["content"])["messages"][0]["task_id"] == "ST-102"
    assert json.loads(second["content"])["events"]
    assert model.observed[-1][0]["task"]["id"] == "ST-102"
    history = db.context("x")[1]
    assert [len(m["tool_calls"]) for m in history if "tool_calls" in m] == [2, 1]


@pytest.mark.asyncio
async def test_parallel_retry_after_restart_keeps_successful_peer(db, monkeypatch):
    monkeypatch.setattr("pilot.graph.backoff", lambda _: 0)
    model = BatchReader([action("read_courses", day=DAY), action("get_task", task_id="ST-101")])
    run = Run(db, "x", "查课程和实验", model=model, today=FIRST, strategy="direct")
    attempts = []

    def stop_on_retry(state):
        if state["reports"].get("T1", {}).get("status") == "retry":
            raise RuntimeError("restart during batch")
        return Run.gate(run, state)

    monkeypatch.setattr(run, "gate", stop_on_retry)
    async with connect(db) as call:
        async def flaky(name, args):
            attempts.append(name)
            if name == "read_courses" and attempts.count(name) == 1:
                raise TimeoutError()
            return await call(name, args)
        flaky.schemas = call.schemas
        with pytest.raises(RuntimeError, match="restart during batch"):
            await run.execute(flaky)
        reopened = Store(db.path)
        assert reopened.rows("SELECT used FROM read_budgets") == [{"used": 2}]
        row, = reopened.open_runs()
        out = await Run.reopen(reopened, row, model=model).execute(flaky)
    assert attempts == ["read_courses", "get_task", "read_courses"]
    assert out["meta"]["status"] == "completed" and out["meta"]["tasks"][0]["read_count"] == 3
    assert len(model.reads) == 1
    assert model.observed[-1][0]["task"]["id"] == "ST-101"
    assert model.observed[-1][0]["events"]
    history = db.context("x")[1]
    assert [c["function"]["name"] for c in history[1]["tool_calls"]] == ["read_courses", "get_task"]
    assert len([m for m in history if m["role"] == "tool"]) == 2


@pytest.mark.asyncio
async def test_parallel_timeout_keeps_other_results_without_proposing_a_change(db, monkeypatch):
    monkeypatch.setattr("pilot.graph.backoff", lambda _: 0)
    model = BatchReader([action("get_task", task_id="ST-101"), action("read_courses", day=DAY)])
    async with connect(db) as call:
        async def timeout(name, args):
            if name == "read_courses":
                raise TimeoutError()
            return await call(name, args)
        timeout.schemas = call.schemas
        out = await Run(db, "x", "查询实验和课程", model=model, today=FIRST, strategy="direct").execute(timeout)
    assert out["meta"]["status"] == "failed" and "proposal" not in out["meta"]
    title = db.rows("SELECT title FROM assignments WHERE id='ST-101'")[0]["title"]
    assert title in out["reply"] and "不可用" in out["reply"]
    assert [r["name"] for r in out["meta"]["calls"]] == ["get_task", "read_courses", "read_courses"]
    assert len([m for m in db.context("x")[1] if m["role"] == "tool"]) == 2


@pytest.mark.asyncio
async def test_parallel_detail_lookups_retain_all_distinct_ids(db):
    ids = ["ST-101", "ST-102", "ST-103"]
    model = BatchReader([action("get_task", task_id=key) for key in ids])
    out = await Run(db, "x", "查三项学习任务", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "completed"
    assert [row["id"] for row in model.observed[-1][0]["tasks"]] == ids
    assert len(model.reads) == 1 and len(out["meta"]["calls"]) == 3


@pytest.mark.asyncio
async def test_parallel_batch_rejects_unauthorized_tool_before_dispatch(db):
    model = BatchReader([action("read_courses", day=DAY), action("read_work", day=DAY)])
    out = await Run(db, "x", "查学习安排", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "failed" and out["meta"]["calls"] == []
    assert not any(m["role"] == "tool" for m in db.context("x")[1])


@pytest.mark.asyncio
async def test_parallel_overflow_reports_only_executed_reads(db):
    model = BatchReader([action("read_courses", day=DAY)],
                        [action("get_task", task_id=f"ST-10{i}") for i in (1, 2, 3)])
    out = await Run(db, "x", "课程和学习任务", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "failed" and "proposal" not in out["meta"]
    tasks = db.rows("SELECT title FROM assignments WHERE id IN ('ST-101','ST-102')")
    assert "部分查询未执行" in out["reply"] and all(t["title"] in out["reply"] for t in tasks)
    assert len(out["meta"]["calls"]) == 3
    assert [len(m["tool_calls"]) for m in db.context("x")[1] if "tool_calls" in m] == [1, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize("published, count", [("2026-10-31", 0), (DAY, 1), ("2026-11-02", 2)])
async def test_invitations_do_not_override_calendar_or_force_selection(db, published, count):
    target = "2026-11-06"
    model = BatchReader([action("read_work", day=target),
                         action("read_meeting_notices", day=published)], [], role="work")
    model.turns = iter([[read("work", "汇总 11 月 6 日的工作安排")], []])
    result = await Run(db, "x", "汇总 11 月 6 日的工作安排", model=model, today=FIRST, strategy="direct").execute()
    meta = result["meta"]
    assert meta["status"] == "completed" and meta["route"]["day"] == target
    assert "waiting" not in meta and "selected_meeting" not in meta and "proposal" not in meta
    observed = model.observed[-1][0]
    assert observed["events"][0]["day"] == target
    if count == 1:
        assert observed["date"] == "2026-11-02"
    else:
        assert len(observed["candidates"]) == count


@pytest.mark.asyncio
async def test_incidental_invitation_does_not_disable_coordination(db):
    target = "2026-11-05"
    model = BatchReader([action("read_work", day=target), action("read_meeting_notices", day=DAY)],
                        [], role="work")
    model.turns = iter([[read("work", "查11月5日会议")], [read("coordination", "建议改期")]])
    result = await Run(db, "x", "建议调整11月5日的会议", model=model, today=FIRST, strategy="direct").execute()
    assert result["meta"]["route"]["day"] == target
    assert model.inputs[-1]["day"] == target and model.inputs[-1]["allow_change"]
    assert model.inputs[-1]["selected_meeting"] is None and "proposal" not in result["meta"]


@pytest.mark.asyncio
async def test_selection_cannot_reference_unverified_candidates(db):
    model = Delegate([read("work", "查2026-11-02发布的组会邀请")],
                     [action("request_selection", source="invented")])
    out = await Run(db, "x", "核对一场组会", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "failed" and "waiting" not in out["meta"]
    assert len(out["meta"]["calls"]) == 1


@pytest.mark.asyncio
async def test_parallel_notice_selection_preserves_calendar_across_pause(db):
    model = BatchReader([action("read_work", day=DAY),
                         action("read_meeting_notices", day="2026-11-02")], [], role="work")
    model.turns = iter([[read("work", "查今天工作日程和明天发布的组会邀请")],
                        [action("request_selection", source="T1")], []])
    pause = await Run(db, "x", "查今天的工作日程，帮我选一场组会", model=model, today=FIRST, strategy="direct").execute()
    choice = pause["meta"]["waiting"]["choices"][1]
    row, = db.open_runs()
    out = await Run.reopen(db, row, model=model).execute(choice=choice["id"])
    assert out["meta"]["status"] == "completed" and len(model.reads) == 2
    assert out["meta"]["route"]["day"] == DAY and out["meta"]["selected_meeting"] == choice
    assert model.observed[-1][0]["meeting"] == choice
    assert {e["day"] for e in model.observed[-1][0]["events"]} == {DAY}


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
    first = Delegate([read("work", "查2026-11-02发布的组会邀请")], [action("request_selection", source="T1")])
    local = Mock()
    local.now.return_value = datetime(2026, 11, 1, 23, 59, 58).astimezone()
    monkeypatch.setattr("pilot.graph.datetime", local)
    pause = await Run(db, "x", "核对一场组会和当天的课", model=first, strategy="direct").execute()
    choice = pause["meta"]["waiting"]["choices"][1]
    monkeypatch.setenv("PILOT_ORCHESTRATION", "planned")
    resumed = Delegate([read("study", f"查{choice['date']}的课表")], [])
    row, = db.open_runs()
    result = await Run.reopen(db, row, model=resumed).execute(choice=choice["id"])
    assert resumed.observed[0][0]["meeting"] == choice
    assert resumed.reads[0]["now"] == first.reads[0]["now"] == local.now.return_value.isoformat()
    local.now.assert_called_once_with()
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

    model = Delegate([read("study", "查数据库助教作业的截止时间")],
                     [action("propose_todo", domain="study", task_id="ST-102", action="complete")])
    out = await Run(db, "y", "查作业后标记完成", model=model, today=FIRST, strategy="direct").execute()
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
    model = Delegate([read("study", "查数据库助教作业的截止时间")], [])
    out = await Run(db, "x", "作业什么时候交？", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["calls"] == [
        {"name": "search_messages", "sender": "数据库助教"}, {"name": "get_task", "task_id": "ST-102"}]
    assert len(model.observed) == 2
    assert model.observed[1][0]["task"]["due_at"] == "2026-11-03 22:00"
    assert len(model.reads) == 3 and len(out["meta"]["tasks"]) == 1


@pytest.mark.asyncio
async def test_combined_calendar_and_invitation_reach_coordination(db):
    class WorkReader(Delegate):
        request_read = Model.request_read

        async def _invoke(self, prompt, messages, tools, *, parallel):
            assert parallel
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
@pytest.mark.parametrize("extra", [{"tool": "read_personal"}, {"args": {"day": DAY}}])
async def test_supervisor_cannot_set_reader_parameters(db, extra):
    model = Delegate([action("life_agent", goal="查生活安排", **extra)])
    out = await Run(db, "x", "查生活安排", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "failed" and not out["meta"]["calls"] and not model.reads
    assert len(model.observed) == 1


@pytest.mark.asyncio
async def test_supervisor_date_hint_is_kept_in_goal_only(db):
    model = Delegate([action("life_agent", goal="查生活安排", day="2026-11-02")], [])
    out = await Run(db, "x", "查明天安排", model=model, today=FIRST, strategy="direct").execute()
    task, = out["meta"]["route"]["tasks"]
    assert "2026-11-02" in task["goal"] and task["day"] is task["tool"] is None
    assert out["meta"]["calls"] == [{"name": "read_personal", "day": "2026-11-02"}]


@pytest.mark.asyncio
async def test_delegation_rejection_is_private_and_does_not_replay_memory(db):
    memory = action("save_memory", content="周二晚上只看书")
    model = Delegate([memory, action("study_agent", goal="")], [memory, read("study", "查课表")], [])
    out = await Run(db, "x", "周二晚上只看书，查课表", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "completed"
    assert len(model.observed[1]) == 2
    assert all(r["executed"] is False and "goal" in r["error"] for r in model.observed[1])
    assert [c["name"] for c in out["meta"]["calls"]] == ["save_memory", "read_courses"]
    assert "本批均未执行" not in str(db.context("x")[1])
    assert "本批均未执行" not in str(model.observed[2])


@pytest.mark.asyncio
async def test_coordination_preserves_long_goals_and_repairs_above_limit(db):
    goal = "查" * MAX_GOAL_LENGTH
    model = Delegate([read("study", "查课程")], [read("coordination", goal + "查")],
                     [read("coordination", goal)])
    out = await Run(db, "x", "帮我安排复习", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "completed"
    assert model.inputs[-1]["goal"] == goal and len(out["meta"]["calls"]) == 1
    assert str(MAX_GOAL_LENGTH) in model.observed[-1][-1]["error"]


@pytest.mark.asyncio
async def test_reject_twice_records_field_only_and_stops(db):
    bad = [action("propose_todo", domain="study", action="sensitive-value")]
    model = Delegate(bad, bad)
    out = await Run(db, "x", "查待办", model=model, today=FIRST, strategy="direct").execute()
    trace = str(out["meta"]["trace"])
    assert len(model.observed) == 2 and not out["meta"]["calls"]
    assert "action" in trace and "literal_error" in trace and "sensitive-value" not in trace
    assert out["meta"]["status"] == "failed" and not out["meta"].get("proposal")


@pytest.mark.asyncio
async def test_reader_repair_keeps_prior_results_and_mcp_budget(db):
    model = BatchReader([action("read_courses", day=DAY)], [action("get_task")],
                        [action("get_task", task_id="ST-101")], [])
    result = await Run(db, "x", "查课程和学习任务", model=model, today=FIRST, strategy="direct").execute()
    assert result["meta"]["status"] == "completed"
    assert [c["name"] for c in result["meta"]["calls"]] == ["read_courses", "get_task"]
    assert "task_id" in json.loads(model.reads[2][-1]["content"])["error"]
    assert json.loads(model.reads[2][2]["content"])["events"]
    assert json.loads(model.reads[2][0]["content"])["remaining_reads"] == 2
    assert "本批均未执行" not in str(db.context("x")[1])


@pytest.mark.asyncio
async def test_summary_repairs_format_without_repeating_mcp(db):
    class RetrySummary(Delegate):
        async def ask(self, schema, instruction, data, **kwargs):
            assert schema is Report
            self.inputs.append(instruction)
            if len(self.inputs) == 1:
                return schema.model_validate({"unexpected": "sensitive-value"})
            return Report(text="已汇总")

    model = RetrySummary([read("study", "查课表")], [])
    out = await Run(db, "x", "查课表", model=model, today=FIRST, strategy="direct").execute()
    assert out["reply"] == "已汇总" and len(out["meta"]["calls"]) == 1
    assert "text (missing)" in model.inputs[1] and "sensitive-value" not in str(out["meta"]["trace"])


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
async def test_empty_read_is_scoped_and_rephrasing_does_not_repeat_mcp(db):
    model = BatchReader([action("get_task", task_id="missing")], [action("get_task", task_id="missing")])
    model.turns = iter([[read("study", "查实验")], [read("study", "再查实验截止时间")]])
    out = await Run(db, "x", "查实验截止时间", model=model, today=FIRST, strategy="direct").execute()
    assert len(model.reads) == 2 and len(out["meta"]["calls"]) == 1
    assert model.observed[1][0]["missing"] == [dict(tool="get_task", domain="study",
        args={"task_id": "missing"}, reason="当前领域没有找到该事项")]
    assert sum(m["role"] == "tool" for m in db.context("x")[1]) == 1


@pytest.mark.asyncio
async def test_concurrent_duplicate_is_coalesced_but_different_domains_and_runs_are_independent(db):
    class SameSearch(Delegate):
        async def request_read(self, messages, *args):
            return action("list_tasks", day=DAY, keyword="不存在的条件")

    for thread in ("first", "second"):
        model = SameSearch([read("life", "查生活"), read("life", "查活动"), read("study", "查课程")], [])
        out = await Run(db, thread, "核对待办", model=model, today=FIRST, strategy="direct").execute()
        assert len(out["meta"]["calls"]) == 2
        assert sorted(item["missing"][0]["domain"] for item in model.observed[1]) == ["life", "life", "study"]


@pytest.mark.asyncio
async def test_supervisor_can_finish_without_another_synthesis_call(db):
    class Final(Delegate):
        async def delegate(self, prompt, messages, tools):
            calls, _ = await super().delegate(prompt, messages, tools)
            return calls, "今天有产品设计周会。"

    model = Final([read("work", "查今天会议")], [])
    result = await Run(db, "x", "查会议", model=model, today=FIRST, strategy="direct").execute()
    assert not model.inputs and result["reply"] == "今天有产品设计周会。"
    assert "notices" not in model.observed[1][0]


@pytest.mark.asyncio
async def test_factual_comparison_does_not_embed_or_attach_memory(db, monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail("factual comparison should skip recall")

    monkeypatch.setattr("pilot.graph.recall", unexpected)
    model = Delegate([read("work", "今天会议"), read("study", "今天课表"), read("coordination", "检查冲突")])
    out = await Run(db, "x", "今天会议和课程重叠吗？", model=model, today=FIRST, strategy="direct").execute()
    assert not out["meta"]["memories"] and not model.inputs[-1]["memories"]


@pytest.mark.asyncio
async def test_advice_uses_optional_memory_without_importing_old_dates(db):
    model = Delegate([read("work", "明天 2026-11-02"), read("study", "明天 2026-11-02"),
                      read("coordination", "提出建议")])
    model.embedding = "unavailable"

    async def offline(*args):
        raise TimeoutError

    model.embed = offline
    out = await Run(db, "x", "帮我协调明天的会议和课程", model=model, today=FIRST, strategy="direct").execute()
    assert out["meta"]["status"] == "completed" and out["meta"]["memories"]
    data = model.inputs[-1]
    assert data["day"] == "2026-11-02"
    assert all(set(m) == {"kind", "body"} and not m["body"].startswith("2026-") for m in data["memories"])


@pytest.mark.asyncio
async def test_direct_mixed_memory_and_read(db):
    model = Delegate([action("save_memory", content="周二晚上只看书"), read("study", "查今天课表")], [])
    result = await Run(db, "x", "周二晚上只看书，查一下课表", model=model, today=FIRST,
                       strategy="direct").execute()
    assert result["meta"]["memory_write"]["status"] == "added"
    assert [c["name"] for c in result["meta"]["calls"]] == ["save_memory", "read_courses"]
