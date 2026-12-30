"""Structural DAG checks and scheduling over serializable task snapshots."""
from graphlib import CycleError, TopologicalSorter

from pydantic import BaseModel, ConfigDict, Field

MAX_TASKS = 8


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,23}$")
    agent: str = Field(min_length=1)
    needs: list[str] = Field(default_factory=list, max_length=MAX_TASKS)


def validate_graph(tasks: list[Task]):
    ids = {t.id for t in tasks}
    if not 1 <= len(tasks) <= MAX_TASKS or len(ids) != len(tasks):
        raise ValueError("任务数量越界或 ID 重复")
    for task in tasks:
        if len(task.needs) != len(set(task.needs)) or not set(task.needs) <= ids:
            raise ValueError("任务依赖重复或不存在")
    try:
        TopologicalSorter({t.id: t.needs for t in tasks}).prepare()
    except CycleError as exc:
        raise ValueError("计划中存在循环依赖") from exc


def ready(tasks, reports):
    """Return every eligible task, including any terminal ones, in plan order."""
    return [
        task for task in tasks
        if reports.get(task["id"], {}).get("status") in (None, "retry", "continue")
        and all(reports.get(dep, {}).get("status") == "success" for dep in task["needs"])
    ]


def leaves(tasks):
    """Outputs that are not consumed by a later task."""
    return {t["id"] for t in tasks} - {dep for t in tasks for dep in t["needs"]}


def merge_results(left, right):
    """Parallel tasks have disjoint IDs. A retry replaces its own prior attempt."""
    merged = dict(left)
    for key, new in right.items():
        if new["attempt"] >= merged.get(key, {}).get("attempt", 0):
            merged[key] = new
    return merged


def progress(tasks, reports, *, final=False):
    rows = []
    for task in tasks:
        report = reports.get(task["id"], {})
        rows.append(dict(task, status=report.get("status", "blocked" if final else "pending"),
                         attempt=report.get("attempt", 0)))
    return rows
