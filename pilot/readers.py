"""Restricted read decisions and offline examples, separate from the DAG scheduler."""
import re
from datetime import date, timedelta

from .affairs import TodoRequest, check_range, describe_task
from .planning import PlanTask
from .tools import READ_TOOLS, ROLE_TOOLS, SHARED

MAX_READS = 3
ARGUMENTS = {
    "search_messages": {"sender", "keyword", "start", "end"},
    "list_tasks": {"day", "keyword", "start", "end", "status", "tracked_only"},
    "get_task": {"task_id"},
}


def allowed_tools(task):
    role = task["agent"]
    chosen = task.get("tool")
    if chosen:
        if chosen not in ROLE_TOOLS[role]:
            raise ValueError("工具未授权")
        return (chosen,)
    return ROLE_TOOLS[role]


def authorize(task, day, name, args):
    if name not in allowed_tools(task) or not isinstance(args, dict):
        raise ValueError("工具或参数未授权")
    fields = ARGUMENTS.get(name, {"day"})
    if args.keys() - fields or ("day" in fields and args.get("day") != day):
        raise ValueError("工具参数超出范围")
    if name == "get_task" and not args.get("task_id"):
        raise ValueError("缺少任务编号")
    for key in ("task_id", "keyword", "sender"):
        if key in args and (not isinstance(args[key], str) or len(args[key]) > 120):
            raise ValueError("无效的查询条件")
    if args.get("status", "open") not in ("open", "done", "all", "undated", "overdue"):
        raise ValueError("未知的待办状态")
    if "tracked_only" in args and type(args["tracked_only"]) is not bool:
        raise ValueError("无效的待办范围")
    check_range(args.get("start"), args.get("end"))
    return dict(args, domain=task["agent"]) if name in SHARED else args


def absorb(report, name, payload, question):
    domain, day = report["domain"], report["day"]
    if name in SHARED:
        key = {"search_messages": "messages", "list_tasks": "tasks", "get_task": "task"}[name]
        value = payload[key]
        rows = ([value] if value else []) if key == "task" else value
        if not isinstance(rows, list) or any(row["domain"] != domain for row in rows):
            raise ValueError("返回事项不属于当前角色")
        if key == "task":
            report["task"] = value
        else:
            unique = {row["id"]: row for row in report.get(key, []) + value}
            report[key] = list(unique.values())
        if payload.get("truncated"):
            report["truncated"] = True
    else:
        items = payload["events"]
        if not isinstance(items, list) or any(i["domain"] != domain or i["day"] != day for i in items):
            raise ValueError("日程不属于当前任务")
        report["events"] = items
        if name == "read_work":
            report["notices"] = payload.get("notices", [])
    report["text"] = describe_items(report, question)


def describe_items(report, question):
    lines = [f"{e['start_at']}–{e['end_at']}  {e['title']} · {e['place']}" for e in report["events"]]
    if re.search("飞书|消息", question):
        lines += report.get("notices", [])
    for msg in report.get("messages", []):
        lines.append(f"{msg['sent_at']} · {msg['sender']} · {msg['subject']}\n{msg['body']}")
    for t in report.get("tasks", []):
        lines.append(f"{t['id']} · {describe_task(t)}")
    if "task" in report:
        t = report["task"]
        if not t:
            lines.append("在本领域未查到该编号")
        else:
            lines.append(f"{t['id']} · {describe_task(t)}\n{t['details'] or ''}")
            if t.get("depends_on"):
                lines.append("前置事项 · " + t["depends_on"])
    if report.get("truncated"):
        lines.append("仅显示部分结果，可缩小查询范围。")
    return "\n".join(lines) or "没有记录"


def demo_request(question, day, domains):
    """Route offline samples only. The live Supervisor supplies its own plan."""
    if not re.search("待办|导师|实验|竞赛|比赛|考试|邮件|通知|截止|逾期|项目任务|作业|任务编号", question):
        return None
    if re.search("导师|实验|竞赛|比赛|考试|作业", question) and "study" not in domains:
        domains.append("study")
    if re.search("邮件|项目|实习", question) and "work" not in domains and "study" not in domains:
        domains.append("work")
    key = re.search(r"\b(?:ST|WK|LF)-\d+\b|\b[a-f0-9]{32}\b", question, re.I)
    if key and "-" in key[0]:
        domains = [{"ST": "study", "WK": "work", "LF": "life"}[key[0][:2].upper()]]
    todo = None
    if "待办" in question:
        action = next((a for a, pattern in [
            ("delete", "删除|移除"), ("complete", "标记完成|完成待办"),
            ("update", "修改待办|更新待办"), ("add", "新建|新增|添加|加入|加到|加进|记到")
        ] if re.search(pattern, question)), None)
        if action:
            title = re.search(r"待办[：:]\s*([^，,\n]+)", question)
            target = domains[0] if domains else "life"
            priority = re.search(r"([高中低])优先级", question)
            due = re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", question)
            todo = TodoRequest(domain=target, action=action, title=title[1].strip() if title else None,
                               task_id=key[0] if key else None, priority=priority[1] if priority else None,
                               due_at=due[0] if due else None)
            domains = [target]
    tasks = [PlanTask(id=f"T{i}", agent=d, goal=question[:300])
             for i, d in enumerate(domains or list(READ_TOOLS), 1)]
    return dict(intent="query", day=day, tasks=tasks, todo=todo)


def demo_step(task, day, question, previous, todo, inputs):
    """Deterministic walkthrough for the local UI; no provider call."""
    role = task["agent"]
    fixed = task.get("tool")
    if fixed and fixed not in SHARED:
        return fixed, {"day": day}
    if previous.get("exchanges") and "messages" not in previous and "tasks" not in previous:
        return None
    key = re.search(r"\b(?:ST|WK|LF)-\d+\b|\b[a-f0-9]{32}\b", question, re.I)
    if fixed == "get_task" or key or (todo and todo.get("task_id")):
        number = inputs.get("task_id") or (key[0] if key else (todo or {}).get("task_id"))
        return "get_task", {"task_id": number}
    topic = next((item for item in ("实验", "竞赛", "考试", "项目", "聚餐", "运动", "作业")
                  if item in question), "")
    if role != "life" and (fixed == "search_messages" or re.search("导师|邮件|通知", question)):
        if "messages" not in previous:
            return "search_messages", dict(keyword=topic, sender="导师" if "导师" in question else "", end=day)
        if not previous["messages"]:
            return None
        link = previous["messages"][0].get("task_id")
        if link and "task" not in previous and (todo or re.search("截止|要求|详情|什么时候交|何时交", question)):
            return "get_task", {"task_id": link}
        if not todo:
            return None
        topic = (previous.get("task") or {}).get("title", topic)
    if "tasks" in previous:
        return None
    args = dict(day=day, keyword=(todo or {}).get("title") or topic,
                tracked_only="待办" in question, status="all" if todo or "已完成" in question else "open")
    if "逾期" in question:
        args.update(status="overdue")
    elif "无期限" in question or "没有截止" in question:
        args.update(status="undated")
    elif "本周" in question or "这周" in question:
        current = date.fromisoformat(day)
        start = current - timedelta(days=current.weekday())
        args.update(start=start.isoformat(), end=(start + timedelta(days=6)).isoformat())
    return "list_tasks", args
