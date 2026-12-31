"""Local MCP boundaries. Each run uses an isolated SQLite store and no external model."""
import json
from datetime import date

import pytest

from pilot.affairs import TodoRequest, draft_todo, get_task, list_tasks
from pilot.graph import Run
from pilot.model import Model, Report, Route
from pilot.planning import PlanTask
from pilot.readers import authorize
from pilot.store import Store
from pilot.tools import connect

FIRST = date(2026, 11, 1)
DAY = FIRST.isoformat()


@pytest.mark.asyncio
async def test_student_message_to_todo_survives_restart(tmp_path):
    path = tmp_path / "student.sqlite"
    db = Store(path, first=FIRST)
    assert not db.rows("""SELECT i.id FROM inbox i LEFT JOIN assignments t
                          ON i.task_id=t.id AND i.domain=t.domain WHERE t.id IS NULL""")
    assert not db.rows("""SELECT t.id FROM assignments t LEFT JOIN assignments p
                          ON t.depends_on=p.id AND t.domain=p.domain
                          WHERE t.depends_on IS NOT NULL AND p.id IS NULL""")
    question = "导师最近布置的实验什么时候交？如果还没记，帮我加到待办"
    out = await Run(db, "x", question, today=FIRST, model=Model(False)).execute()
    assert [c["name"] for c in out["meta"]["calls"]] == ["search_messages", "get_task"]
    assert [t["agent"] for t in out["meta"]["tasks"]] == ["work", "study"]
    proposal = out["meta"]["proposal"]
    assert proposal["task_id"] == "ST-101" and "2026-11-04 21:00" in proposal["after"]
    assert get_task(db, "study", "ST-101")["task"]["tracked"] == 0
    assert db.decide(proposal["id"], True)["status"] == "accepted"
    reopened = Store(path)
    assert get_task(reopened, "study", "ST-101")["task"]["tracked"] == 1
    assert reopened.rows("SELECT COUNT(*) AS n FROM inbox")[0]["n"] == 32


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "affairs.sqlite", first=FIRST)
    with db.tx() as q:
        q("INSERT INTO assignments(id,domain,title,source,due_at) VALUES(?,?,?,?,?)",
          ("test-lab", "study", "接口实验", "课程平台", DAY + " 21:00"))
        q("INSERT INTO inbox VALUES(?,?,?,?,?,?,?,?)",
          ("test-note", "study", "课程通知", "测试导师", "接口实验", "实验要求见附件", DAY + " 11:00", "test-lab"))
    return db


class Reader(Model):
    def __init__(self):
        super().__init__(False)
        self.name = "local-stub"
        self.count = len
        self.steps = []

    async def ask(self, schema, instruction, data, *, messages=None, **kwargs):
        if schema is Route:
            return Route(day=DAY, intent="query", tasks=[dict(id="read", agent="study", goal="查实验")])
        assert schema is Report
        return Report(text="已查询")

    async def request_read(self, messages, tool, day, domain):
        assert {t["function"]["name"] for t in tool} == {"read_courses", "search_messages", "list_tasks", "get_task"}
        assert all("domain" not in t["function"]["parameters"]["properties"] for t in tool)
        self.steps.append(messages)
        if len(messages) == 1:
            return dict(id="same", name="search_messages", args={"sender": "测试导师"})
        if len(messages) == 3:
            item = json.loads(messages[-1]["content"])["messages"][0]
            return dict(id="same", name="get_task", args={"task_id": item["task_id"]})
        return None


def test_missing_title_cannot_create_a_blank_todo(store):
    request = TodoRequest(action="add", domain="study", title="")
    assert request.title is None
    assert draft_todo(store, request, [], DAY)[0] is None
    with pytest.raises(ValueError):
        TodoRequest(action="update", domain="study", new_title="")


@pytest.mark.asyncio
async def test_named_tasks_are_dispatched_separately(store):
    titles = ["程序设计竞赛报名", "确认社团迎新聚餐人数"]
    question = f"「{titles[0]}」和「{titles[1]}」分别什么时候截止？"
    out = await Run(store, "x", question, today=FIRST, model=Model(False)).execute()
    assert out["meta"]["status"] == "completed"
    assert [t["agent"] for t in out["meta"]["tasks"]] == ["study", "life"]
    assert [c["name"] for c in out["meta"]["calls"]] == ["get_task", "get_task"]
    assert all(title in out["reply"] for title in titles)
    assert "ST-103" not in out["reply"] and "LF-101" not in out["reply"]


@pytest.mark.asyncio
async def test_follow_up_receipts_and_stop(store):
    model = Reader()
    out = await Run(store, "x", "实验截止时间", model=model, today=FIRST).execute()
    assert out["meta"]["status"] == "completed"
    assert [c["name"] for c in out["meta"]["calls"]] == ["search_messages", "get_task"]
    assert json.loads(model.steps[-1][-1]["content"])["task"]["due_at"] == DAY + " 21:00"
    saved = store.context("x")[1]
    assert len({m["tool_call_id"] for m in saved if m["role"] == "tool"}) == 2


@pytest.mark.asyncio
async def test_retry_consumes_same_three_call_budget(store, monkeypatch):
    monkeypatch.setattr("pilot.graph.backoff", lambda _: 0)
    attempts = []
    model = Reader()
    async with connect(store) as call:
        async def flaky(name, args):
            attempts.append(name)
            if name == "get_task":
                raise TimeoutError()
            return await call(name, args)
        flaky.schemas = call.schemas
        out = await Run(store, "x", "实验要求", model=model, today=FIRST).execute(flaky)
    assert attempts == ["search_messages", "get_task", "get_task"]
    assert len(model.steps) == 2
    assert "实验要求见附件" in out["reply"] and out["meta"]["status"] == "failed"


@pytest.mark.asyncio
async def test_role_scope_and_explicit_tool(store):
    async with connect(store) as call:
        assert (await call("get_task", {"domain": "work", "task_id": "test-lab"}))["task"] is None
    with pytest.raises(ValueError):
        PlanTask(id="T1", agent="life", tool="search_messages")
    with pytest.raises(ValueError):
        authorize({"agent": "study"}, DAY, "get_task", {"task_id": "x", "domain": "work"})
    with pytest.raises(ValueError):
        authorize({"agent": "study", "tool": "read_courses"}, DAY, "list_tasks", {"day": DAY})


@pytest.mark.asyncio
async def test_mailbox_owner_is_separate_from_the_linked_task(store):
    async with connect(store) as call:
        args = dict(sender="周导师", end=DAY)
        assert not (await call("search_messages", dict(domain="study", **args)))["messages"]
        msg, = (await call("search_messages", dict(domain="work", **args)))["messages"]
        assert (msg["domain"], msg["task_domain"]) == ("work", "study")
        assert not (await call("get_task", dict(domain="work", task_id=msg["task_id"])))["task"]
        assert (await call("get_task", dict(domain="study", task_id=msg["task_id"])))["task"]
        assert not (await call("search_messages", dict(domain="work", sender="测试导师")))["messages"]


def test_exact_task_name_respects_ownership_and_ambiguity(store):
    assert get_task(store, "study", title="接口实验")["task"]["id"] == "test-lab"
    assert not get_task(store, "work", title="接口实验")["task"]
    with store.tx() as q:
        q("INSERT INTO assignments(id,domain,title,source) VALUES(?,?,?,?)",
          ("another", "study", "接口实验", "另一门课"))
    assert get_task(store, "study", title="接口实验")["ambiguous"]
    with pytest.raises(ValueError):
        authorize({"agent": "study"}, DAY, "get_task", {"title": "接口实验", "task_id": "another"})


@pytest.mark.asyncio
async def test_todo_needs_approval_and_rejects_stale_versions(store):
    async def draft(thread, question):
        result = await Run(store, thread, question, today=FIRST, model=Model(False)).execute()
        return result["meta"]["proposal"]["id"]

    question = "新建生活待办：预约体测"
    first = await draft("x", question)
    assert not list_tasks(store, "life", DAY, keyword="预约体测")["tasks"]
    assert store.decide(first, False)["status"] == "cancelled"
    assert store.decide(first, True)["status"] == "expired"
    create = await draft("x", question)
    assert store.decide(create, True)["status"] == "accepted"
    assert store.decide(create, True)["status"] == "expired"
    item, = list_tasks(store, "life", DAY, keyword="预约体测")["tasks"]
    update = await draft("x", "修改待办：预约体测，高优先级")
    stale = await draft("y", "删除待办：预约体测")
    assert store.decide(update, True)["status"] == "accepted"
    assert store.decide(stale, True)["status"] == "stale"
    assert get_task(store, "life", item["id"])["task"]["priority"] == "高"
    remove = await draft("x", "删除待办：预约体测")
    assert store.decide(remove, True)["status"] == "accepted"
    assert not list_tasks(store, "life", DAY, tracked_only=True, keyword="预约体测")["tasks"]
