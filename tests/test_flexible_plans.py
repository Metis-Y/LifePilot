"""Live-model protocol simulated locally. All MCP calls use temporary fixtures."""
import json
from datetime import date

import pytest

from pilot.evaluate import BASE, expected_items, flexible_cases, matches_facts
from pilot.graph import Run
from pilot.model import Answer, Model, Report, Route, Shift
from pilot.planning import PlanTask, plan_for
from pilot.store import Store

FIRST = date(2026, 11, 1)
DAY = "2026-11-02"


class Planner(Model):
    def __init__(self, tasks, intent="plan"):
        super().__init__(False)
        self.name = "local-planner"
        self.count = len
        self.plan = dict(intent=intent, day=FIRST.isoformat(), tasks=tasks)
        self.reads, self.analyses, self.summaries = [], [], []

    async def ask(self, schema, instruction, data, *, messages=None, tool=None):
        if schema is Route:
            return Route.model_validate(self.plan)
        if schema is Answer:
            self.analyses.append((data, messages))
            return Answer(text="分析结果" + data["goal"],
                          change=Shift(event_id=f"work-{DAY}", start="16:00", end="16:45"))
        assert schema is Report
        self.summaries.append((data, messages))
        return Report(text="已汇总")

    async def request_read(self, messages, tool, day, domain):
        if messages[-1]["role"] == "tool":
            return None
        if isinstance(tool, list):
            tool = tool[0]  # This stub asks for just the role's calendar.
        name = tool["function"]["name"]
        self.reads.append((name, day, messages[-1]["content"]))
        return dict(id="duplicate", name=name, args={"day": day})


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "planner.db", first=FIRST)


@pytest.mark.asyncio
async def test_coordinator_in_the_middle_routes_only_requested_facts(store):
    # The planner may emit nodes out of topological order.
    model = Planner([
        dict(id="final", agent="coordination", needs=["work", "analysis"], goal="权衡",
             inputs={"note": "analysis.text", "slot": "work.events.0.start_at"}),
        dict(id="work", agent="work", needs=["analysis", "study"], goal="查实习会议",
             inputs={"day": "study.events.0.day", "assessment": "analysis.text"}),
        dict(id="analysis", agent="coordination", needs=["study"], goal="复习",
             inputs={"course": "study.events.0.title"}),
        dict(id="study", agent="study", day=DAY),
    ])
    result = await Run(store, "a", "安排复习和实习", model=model, today=FIRST).execute()
    assert result["reply"] == "分析结果权衡" and "proposal" not in result["meta"]
    assert model.analyses[0][0]["inputs"] == {"course": "分布式系统"}
    assert model.analyses[1][0]["inputs"] == {"note": "分析结果复习", "slot": "15:00"}
    assert all(not d["allow_change"] and [m["role"] for m in ms] == ["user"] for d, ms in model.analyses)
    name, day, raw = model.reads[1]
    assert (name, day) == ("read_work", DAY)
    assert json.loads(raw)["inputs"] == {"assessment": "分析结果复习"}
    assert "分布式系统" not in raw and not model.summaries
    assert all(t["status"] == "success" for t in result["meta"]["tasks"])


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ["query", "plan"])
async def test_multiple_leaves_and_no_mandatory_coordination(store, intent):
    model = Planner([dict(id="a", agent="study", day=DAY), dict(id="b", agent="study")], intent)
    result = await Run(store, "a", "对比两天的课表", model=model, today=FIRST).execute()
    assert result["reply"] == "已汇总"
    assert not model.analyses and len(model.summaries) == 1
    assert {d for _, d, _ in model.reads} == {DAY, FIRST.isoformat()}
    assert len(model.reads) == 2
    assert len({m["tool_call_id"] for m in model.summaries[0][1] if m["role"] == "tool"}) == 2


@pytest.mark.asyncio
async def test_parallel_coordinators_and_readers_do_not_share_prompts(store):
    model = Planner([
        dict(id="a", agent="work"),
        dict(id="b", agent="study"),
        dict(id="c", agent="coordination", needs=["a"], goal="项目"),
        dict(id="d", agent="life", needs=["b"], inputs={}),
        dict(id="e", agent="coordination", needs=["b"], goal="课程"),
    ])
    result = await Run(store, "a", "分开看一下", model=model, today=FIRST).execute()
    assert result["meta"]["status"] == "completed" and "proposal" not in result["meta"]
    by_goal = {data["goal"]: [c["function"]["name"] for m in msgs for c in m.get("tool_calls", [])]
               for data, msgs in model.analyses}
    assert by_goal == {"项目": ["read_work"], "课程": ["read_courses"]}
    data, msgs = model.summaries[0]
    assert data["analyses"] == ["分析结果项目", "分析结果课程"]
    assert [c["function"]["name"] for m in msgs for c in m.get("tool_calls", [])] == ["read_personal"]
    assert len([m for m in store.context("a")[1] if m["role"] == "tool"]) == 3


@pytest.mark.asyncio
async def test_missing_dynamic_input_only_blocks_dependents(store):
    model = Planner([
        dict(id="empty", agent="work", day="2027-11-01"),
        dict(id="missing", agent="study", needs=["empty"], inputs={"day": "empty.events.0.day"}),
        dict(id="dependent", agent="coordination", needs=["missing"]),
        dict(id="independent", agent="life", day=DAY),
    ])
    result = await Run(store, "a", "核对", model=model, today=FIRST).execute()
    assert [t["status"] for t in result["meta"]["tasks"]] == ["success", "failed", "blocked", "success"]
    assert {c["name"] for c in result["meta"]["calls"]} == {"read_work", "read_personal"}
    assert "和朋友吃饭" in result["reply"] and "proposal" not in result["meta"]


@pytest.mark.parametrize("field", ["call", "trace", "events.0.password", "__class__", "events.-1.title"])
def test_reject_internal_or_invalid_field(field):
    route = Route(intent="query", day=DAY, tasks=[
        dict(id="a", agent="work"),
        dict(id="b", agent="study", needs=["a"], inputs={"leak": "a." + field}),
    ])
    with pytest.raises(ValueError):
        plan_for(route)


@pytest.mark.parametrize("tool", ["decide_proposal", "save_memory", "read_courses", "read_personal"])
def test_capability_boundary_cannot_be_overridden(tool):
    with pytest.raises(ValueError):
        PlanTask(id="bad", agent="work", tool=tool)


def test_eval_rejects_titles_assigned_to_wrong_date(tmp_path):
    db = Store(tmp_path / "eval.db", first=BASE)
    case = next(flexible_cases())
    items = expected_items(db, case.reads)
    wrong = "\n".join(f"2026-09-02 {e['start_at']} {e['title']}" for e in items)
    assert not matches_facts(case, items, wrong)
    wrong_time = "\n".join(f"{e['day']} {e['start_at']} {e['title']}" for e in items).replace("09:00", "19:00")
    assert not matches_facts(case, items, wrong_time)
    clash = next(c for c in flexible_cases() if c.overlap is True)
    events = expected_items(db, clash.reads)
    facts = "\n".join(f"{e['start_at']} {e['title']}" for e in events)
    assert not matches_facts(clash, events, facts + "\n不重叠")
    assert matches_facts(clash, events, facts + "\n有重叠")


@pytest.mark.asyncio
async def test_read_only_plan_does_not_cancel_a_pending_proposal(store):
    await Run(store, "a", "协调明天的安排", model=Model(False), today=FIRST).execute()
    pending = store.context("a")[2]
    assert pending
    planner = Planner([dict(id="a", agent="study")])
    await Run(store, "a", "帮我看下学习安排", model=planner, today=FIRST).execute()
    assert store.context("a")[2] == pending


@pytest.mark.asyncio
async def test_read_after_notice_can_use_a_different_date(store):
    model = Planner([
        dict(id="first", agent="work", tool="read_meeting_notices"),
        dict(id="later", agent="work", tool="read_meeting_notices", needs=["first"],
             day="2026-11-03", inputs={"title": "first.meeting.title"}),
        dict(id="course", agent="study", needs=["later"], inputs={"day": "later.meeting.date"}),
    ], intent="query")
    result = await Run(store, "a", "查询两次通知和后一次的课表", model=model, today=FIRST).execute()
    assert [d for _, d, _ in model.reads] == ["2026-11-01", "2026-11-03", "2026-11-04"]
    assert json.loads(model.reads[1][-1])["inputs"] == {"title": "实验室组会"}
    assert result["meta"]["status"] == "completed"
