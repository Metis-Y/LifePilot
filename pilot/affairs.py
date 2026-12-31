"""Role-scoped inbox, assignments and personal todos for the local MCP service."""
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Domain = Literal["work", "study", "life"]
Priority = Literal["高", "中", "低"]
Status = Literal["all", "open", "done", "overdue", "undated"]
ACTIONS = {"add": "加入待办", "update": "修改待办", "complete": "标记完成", "delete": "移出待办"}

DDL = [
    """CREATE TABLE IF NOT EXISTS inbox(
        id TEXT PRIMARY KEY, domain TEXT NOT NULL, channel TEXT NOT NULL, sender TEXT NOT NULL,
        subject TEXT NOT NULL, body TEXT NOT NULL, sent_at TEXT NOT NULL, task_id TEXT)""",
    "CREATE INDEX IF NOT EXISTS inbox_domain_time ON inbox(domain,sent_at)",
    """CREATE TABLE IF NOT EXISTS assignments(
        id TEXT PRIMARY KEY, domain TEXT NOT NULL, title TEXT NOT NULL, source TEXT NOT NULL,
        details TEXT, due_at TEXT, priority TEXT, minutes INTEGER, depends_on TEXT,
        status TEXT NOT NULL DEFAULT 'open', tracked INTEGER NOT NULL DEFAULT 0,
        version INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS assignments_domain_due ON assignments(domain,due_at)",
    """CREATE TABLE IF NOT EXISTS read_budgets(
        run_id TEXT REFERENCES task_runs(id), task_id TEXT, used INTEGER NOT NULL,
        PRIMARY KEY(run_id,task_id))""",
]


class TodoRequest(BaseModel):
    """An intent only. The server selects and snapshots the actual record."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["add", "update", "complete", "delete"]
    domain: Domain
    task_id: str | None = Field(None, min_length=1, max_length=80)
    title: str | None = Field(None, min_length=1, max_length=120)
    new_title: str | None = Field(None, min_length=1, max_length=120)
    due_at: str | None = None
    priority: Priority | None = None
    minutes: int | None = Field(None, ge=0, le=10080)

    @field_validator("title", mode="before")
    @classmethod
    def optional_title(cls, value):
        # A notification may supply the actual title only after the first lookup.
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("due_at")
    @classmethod
    def deadline(cls, value):
        if value is None:
            return None
        return datetime.strptime(value.replace("T", " "), "%Y-%m-%d %H:%M").strftime("%Y-%m-%d %H:%M")


def check_range(start, end):
    if start:
        date.fromisoformat(start)
    if end:
        date.fromisoformat(end)
    if start and end and start > end:
        raise ValueError("日期范围无效")


def search_messages(store, domain, keyword="", sender="", start=None, end=None):
    if domain not in ("work", "study"):
        raise PermissionError("该角色无权查询消息")
    check_range(start, end)
    # Historical inbox.domain identifies the linked task. Mail always belongs to work.
    sql = """SELECT * FROM inbox WHERE
             CASE WHEN channel LIKE ? OR LOWER(channel) IN ('email', 'mail') THEN 'work'
                  ELSE domain END = ?"""
    params = ["%邮件%", domain]
    for field, op, value in (("sent_at", ">=", start), ("sent_at", "<=", end and end + " 23:59"),
                             ("sender", "LIKE", sender and f"%{sender}%"),
                             ("(subject || ' ' || body)", "LIKE", keyword and f"%{keyword}%")):
        if value:
            sql += f" AND {field} {op} ?"
            params.append(value)
    rows = store.rows(sql + " ORDER BY sent_at DESC,id LIMIT 13", params)
    for row in rows:
        row["task_domain"] = row["domain"]
        row["domain"] = domain
    return {"messages": rows[:12], "truncated": len(rows) > 12}


def list_tasks(store, domain, day, keyword="", status="open", tracked_only=False, start=None, end=None):
    check_range(start, end)
    sql = "SELECT id,domain,title,source,due_at,priority,status,tracked,minutes FROM assignments WHERE domain=?"
    params = [domain]
    if tracked_only:
        sql += " AND tracked=1"
    if status != "all":
        sql += " AND status=?"
        params.append("done" if status == "done" else "open")
    if status == "overdue":
        sql += " AND due_at < ?"
        params.append(day)
    if status == "undated":
        sql += " AND due_at IS NULL"
    if keyword:
        sql += " AND title LIKE ?"
        params.append(f"%{keyword}%")
    if start:
        sql += " AND due_at>=?"
        params.append(start)
    if end:
        sql += " AND due_at<=?"
        params.append(end + " 23:59")
    rows = store.rows(sql + " ORDER BY (due_at IS NULL),due_at,id LIMIT 21", params)
    return {"tasks": rows[:20], "truncated": len(rows) > 20}


def get_task(store, domain, task_id=None, title=None):
    if bool(task_id) == bool(title):
        raise ValueError("请提供一个任务名称或内部编号")
    field = "id" if task_id else "title"
    rows = store.rows(f"SELECT * FROM assignments WHERE domain=? AND {field}=? LIMIT 2",
                      (domain, task_id or title))
    if len(rows) > 1:
        return {"task": None, "reason": "存在同名任务，请补充来源或截止时间", "ambiguous": True}
    if not rows:
        return {"task": None, "reason": "当前领域没有找到该事项"}
    task = rows[0]
    task.pop("version")
    if task.get("depends_on"):
        parent = store.rows("SELECT title FROM assignments WHERE domain=? AND id=?", (domain, task["depends_on"]))
        if parent:
            task["depends_title"] = parent[0]["title"]
    return {"task": task}


def describe_task(t):
    detail = [t["title"], t.get("due_at") or "未定期限"]
    if t.get("priority"):
        detail.append(t["priority"] + "优先级")
    if t.get("minutes") is not None:
        detail.append(f"{t['minutes']} 分钟")
    detail.append("已完成" if t.get("status") == "done" else "未完成")
    return " · ".join(detail)


def draft_todo(store, request, reports, day):
    """Only a record visible in the requested domain can become a proposal."""
    domain, action = request.domain, request.action
    matches = {}
    for r in reports:
        if r["domain"] != domain:
            continue
        for t in r.get("tasks", []) + ([r["task"]] if r.get("task") else []):
            if request.task_id and request.task_id != t["id"]:
                continue
            if not request.task_id and request.title and request.title != t["title"]:
                continue
            matches[t["id"]] = t
    if len(matches) > 1:
        return None, "匹配到多项任务，请补充任务名称、来源或截止时间。"
    previous = None
    if matches:
        key = next(iter(matches))
        rows = store.rows("SELECT * FROM assignments WHERE domain=? AND id=?", (domain, key))
        if not rows:
            return None, "该事项已变化，请重新查询。"
        previous = rows[0]
    if request.task_id and not previous:
        return None, "本次没有查到指定编号的事项，未生成变更。"
    if action == "add":
        if previous and previous["tracked"]:
            return None, f"「{previous['title']}」已在待办中，无需重复添加。"
        if not previous and (not request.title or store.rows(
                "SELECT id FROM assignments WHERE domain=? AND title=?", (domain, request.title))):
            return None, "请先核实事项名称或编号，避免重复添加。"
    elif not previous or not previous["tracked"] or not (request.task_id or request.title):
        return None, "请提供已有待办的完整标题或编号。"
    after = {k: previous[k] if previous else None for k in ("title", "due_at", "priority", "minutes", "status")}
    if not previous:
        after.update(title=request.title, status="open")
    if action in ("add", "update"):
        for k in ("due_at", "priority", "minutes"):
            if getattr(request, k) is not None:
                after[k] = getattr(request, k)
        if request.new_title and action == "update":
            after["title"] = request.new_title
    if action == "complete":
        after["status"] = "done"
    if action in ("complete", "update") and all(previous[k] == v for k, v in after.items()):
        return None, "待办已经是这个状态，无需修改。"
    proposal = dict(kind="todo", action=action, label=ACTIONS[action], domain=domain,
                    task_id=previous["id"] if previous else None, version=previous["version"] if previous else None,
                    title=after["title"], source=previous["source"] if previous else "用户输入",
                    day=day, before=describe_task(previous) if previous else "新建个人待办",
                    after="从个人待办中移除" if action == "delete" else describe_task(after), values=after)
    return proposal, f"待确认 · {ACTIONS[action]}「{after['title']}」。"


def apply_todo(q, proposal, new_id):
    """Called only inside Store.decide's transaction, after consuming the pending proposal."""
    p = proposal
    key, action, fields = p["task_id"], p["action"], p["values"]
    if action == "delete":
        if p["source"] == "个人待办":
            deleted = q("""DELETE FROM assignments WHERE id=? AND domain=? AND tracked=1
                           AND version=? AND source='个人待办'""", (key, p["domain"], p["version"]))
            return bool(deleted.rowcount) and not q("SELECT 1 FROM assignments WHERE id=?", (key,)).fetchone()
        updated = q("""UPDATE assignments SET tracked=0,version=version+1
                       WHERE id=? AND domain=? AND tracked=1 AND version=?""", (key, p["domain"], p["version"]))
        if updated.rowcount != 1:
            return False
    else:
        duplicate = q("""SELECT id FROM assignments WHERE domain=? AND title=? AND id<>? AND tracked=1""",
                      (p["domain"], fields["title"], key or "")).fetchone()
        if duplicate:
            return False
        args = (fields["title"], fields["due_at"], fields["priority"], fields["minutes"], fields["status"])
        if key:
            updated = q("""UPDATE assignments SET title=?,due_at=?,priority=?,minutes=?,status=?,
                           tracked=1,version=version+1 WHERE id=? AND domain=? AND version=?""",
                        (*args, key, p["domain"], p["version"]))
            if updated.rowcount != 1:
                return False
        else:
            key = new_id
            q("""INSERT INTO assignments(title,due_at,priority,minutes,status,id,domain,source,tracked)
                 VALUES(?,?,?,?,?,?,?,'个人待办',1)""", (*args, key, p["domain"]))
    saved = q("SELECT * FROM assignments WHERE id=?", (key,)).fetchone()
    if not saved or saved["tracked"] != int(action != "delete") or any(saved[k] != v for k, v in fields.items()):
        raise RuntimeError("待办回读失败")
    return True
