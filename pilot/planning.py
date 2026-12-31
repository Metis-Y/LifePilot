"""Supervisor task contracts and restricted data flow across declared dependencies."""
import json
import re
from datetime import date
from typing import Literal

from pydantic import Field, field_validator, model_validator

from .dag import MAX_TASKS, Task, validate_graph
from .tools import READ_TOOLS, ROLE_TOOLS

READERS = tuple(READ_TOOLS)
MAX_GOAL_LENGTH = 800
COORDINATION_LABEL = "Coordination Agent"
NOTICE_TOOL = "read_meeting_notices"
# Only these result fields leave the worker. Tool envelopes, memory, metrics and
# proposed writes are never addressable by an LLM-generated reference.
EXPORTS = {
    "read_work": {"day", "events", "notices"},
    "read_courses": {"day", "events"},
    "read_personal": {"day", "events"},
    NOTICE_TOOL: {"day", "date", "meeting"},
    "search_messages": {"day", "messages"},
    "list_tasks": {"day", "tasks"},
    "get_task": {"day", "task"},
    None: {"day", "text"},
}
TASK_FIELDS = {"id", "domain", "title", "source", "due_at", "priority", "status", "tracked", "minutes"}
MESSAGE_FIELDS = {"id", "domain", "sender", "subject", "channel", "sent_at", "body", "task_id", "task_domain"}
MEETING_FIELDS = {"id", "title", "date", "start", "end"}
EVENT_FIELDS = {"id", "domain", "day", "title", "start_at", "end_at", "place", "editable", "version"}


def canonical_agent(agent):
    return "coordination" if agent == "schedule" else agent


class PlanTask(Task):
    agent: Literal["work", "study", "life", "coordination"]
    goal: str = Field(default="", max_length=MAX_GOAL_LENGTH)
    tool: Literal["read_work", "read_courses", "read_personal", "read_meeting_notices",
                  "search_messages", "list_tasks", "get_task"] | None = None
    day: str | None = None
    inputs: dict[str, str] | None = Field(default=None, max_length=MAX_TASKS * 2)

    @model_validator(mode="before")
    @classmethod
    def legacy_task(cls, raw):
        if not isinstance(raw, dict):
            return raw
        data = dict(raw)
        data["agent"] = canonical_agent(data.get("agent"))
        if data.pop("notice", False):
            data["tool"] = NOTICE_TOOL
        if source := data.pop("date_from", None):
            data["inputs"] = {**(data.get("inputs") or {}), "day": source}
        return data

    @field_validator("day")
    @classmethod
    def iso_day(cls, value):
        return date.fromisoformat(value).isoformat() if value is not None else None

    @model_validator(mode="after")
    def authorize(self):
        if self.tool is not None and self.tool not in ROLE_TOOLS.get(self.agent, ()):
            raise ValueError("工具超出角色权限")
        if self.day and "day" in (self.inputs or {}):
            raise ValueError("任务日期不能同时指定常量和引用")
        return self


def valid_path(spec, path):
    if not path:
        return True
    field, *tail = path
    tools = ROLE_TOOLS[spec.agent] if spec.tool is None and spec.agent in READERS else [spec.tool]
    if not any(field in EXPORTS[t] for t in tools):
        return False
    if not tail:
        return True
    if field == "meeting":
        return len(tail) == 1 and tail[0] in MEETING_FIELDS
    if field == "task":
        return len(tail) == 1 and tail[0] in TASK_FIELDS | {"details", "depends_on", "depends_title"}
    if field in ("tasks", "messages") and re.fullmatch(r"[0-9]{1,4}", tail[0]):
        allowed = TASK_FIELDS if field == "tasks" else MESSAGE_FIELDS
        return len(tail) == 1 or (len(tail) == 2 and tail[1] in allowed)
    if field in ("events", "notices") and re.fullmatch(r"[0-9]{1,4}", tail[0]):
        return len(tail) == 1 or (field == "events" and len(tail) == 2 and tail[1] in EVENT_FIELDS)
    return False


def validate_plan(tasks):
    validate_graph(tasks)
    ids = {t.id: t for t in tasks}
    for task in tasks:
        for name, ref in (task.inputs or {}).items():
            source, *path = ref.split(".")
            if (not name.isidentifier() or len(name) > 48 or source not in task.needs
                    or not valid_path(ids[source], path)):
                raise ValueError("输入必须引用直接依赖的公开结果")
            if name == "day" and (not path or path[-1] not in ("day", "date")):
                raise ValueError("日期参数必须引用日期字段")
    return tasks


def plan_for(route):
    if route.intent in ("clarify", "memory"):
        if route.tasks:
            raise ValueError("追问和单独保存偏好不能派发查询")
        return []
    if route.tasks:
        return validate_plan(route.tasks)
    # Compact syntax for single-date requests. Only the requested domains are read.
    tasks = [PlanTask(id=f"T{i}", agent=d, tool=READ_TOOLS[d]) for i, d in enumerate(route.domains, 1)]
    if route.intent == "plan":
        tasks.append(PlanTask(id=f"T{len(tasks)+1}", agent="coordination", needs=[t.id for t in tasks]))
    return validate_plan(tasks)


def meeting_plan(domains):
    """Offline sample only. Live plans need no particular topology."""
    tasks = [PlanTask(id="T1", agent="work", tool=NOTICE_TOOL)]
    tasks.extend(PlanTask(id=f"T{i}", agent=d, tool=READ_TOOLS[d], needs=["T1"], inputs={"day": "T1.date"})
                 for i, d in enumerate(domains, 2))
    tasks.append(PlanTask(id=f"T{len(tasks)+1}", agent="coordination", needs=[t.id for t in tasks]))
    return tasks


def exchanges(report):
    """Ordered logical calls, including the old single-call checkpoint format."""
    if "exchanges" in report:
        return report["exchanges"]
    return [report] if "call" in report else []


def public_result(report):
    extras = {k: report[k] for k in ("messages", "tasks", "task", "truncated") if k in report}
    if "meeting" in report:
        extras.update(date=report["meeting"]["date"], meeting=report["meeting"])
        if not report.get("events") and "notices" not in report:
            return dict(day=report["day"], **extras)
    elif "choices" in report:
        extras["candidates"] = report["choices"]
    if report["domain"] == "coordination":
        return dict(day=report["day"], text=report["text"])
    data = dict(day=report["day"], events=report["events"], **extras)
    if report["domain"] == "work" and "notices" in report:
        data["notices"] = report["notices"]
    elif report["domain"] == "work" and "content" in report:
        data["notices"] = json.loads(report["content"]).get("notices", [])
    return data


def calendar_days(reports):
    """An empty calendar is still evidence for its date. Publication dates are separate."""
    return {r["args"]["day"] for report in reports for r in report.get("reads", [])
            if r["name"] in READ_TOOLS.values()}


def needs_single_result(key, tasks):
    """A planned scalar reference requires one object, a full result may contain many."""
    return any(ref == f"{key}.date" or ref == f"{key}.meeting" or ref.startswith(f"{key}.meeting.")
               for t in tasks for ref in (t.get("inputs") or {}).values())


def bind_inputs(task, reports):
    """Resolve data, never an expression. Missing rows fail this branch only."""
    refs = task.inputs
    if refs is None:
        refs = {key: key for key in task.needs} if task.agent == "coordination" else {}
    values = {}
    for name, ref in refs.items():
        key, *path = ref.split(".")
        value = public_result(reports[key])
        for segment in path:
            value = value[int(segment)] if isinstance(value, list) else value[segment]
        values[name] = value
    return values


def task_job(task, reports, day, wave, *, may_propose):
    spec = PlanTask.model_validate(task)
    job = dict(task=spec.model_dump(), day=spec.day or day, previous=reports.get(spec.id, {}),
               wave=wave, may_propose=may_propose, inputs={})
    try:
        inputs = bind_inputs(spec, reports)
        if spec.inputs and "day" in spec.inputs:
            job["day"] = date.fromisoformat(inputs.pop("day")).isoformat()
        job["inputs"] = inputs
        if spec.agent == "coordination" and spec.inputs is None:
            job["calendar_days"] = sorted(calendar_days(reports[k] for k in spec.needs))
            job["selections"] = [reports[k]["meeting"] for k in spec.needs if reports[k].get("user_selected")]
            # Preserve native tool receipts for full direct dependencies only.
            job["receipts"] = [reports[k] for k in spec.needs if exchanges(reports[k])
                               and "meeting" not in reports[k]]
    except (KeyError, IndexError, TypeError, ValueError):
        job["input_error"] = "上游没有提供所需的输入，未执行该任务"
    return job
