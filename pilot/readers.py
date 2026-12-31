"""Restricted read decisions and offline examples, separate from the DAG scheduler."""
import json
import re
from datetime import date, timedelta

from .affairs import TodoRequest, check_range, describe_task
from .dag import MAX_TASKS
from .planning import PlanTask
from .retry import CallValidationError
from .tools import READ_TOOLS, ROLE_TOOLS, SHARED

MAX_READS = 3
TASK_KEY = re.compile(r"(?<![a-z0-9])(?:(?:ST|WK|LF)-\d+|[a-f0-9]{32})(?![a-z0-9])", re.I)
ARGUMENTS = {
    "search_messages": {"sender", "keyword", "start", "end"},
    "list_tasks": {"day", "keyword", "start", "end", "status", "tracked_only"},
    "get_task": {"task_id", "title"},
}


class ReadValidationError(CallValidationError):
    """A fixed diagnostic safe to include in the execution trace."""


def allowed_tools(task):
    role = task["agent"]
    chosen = task.get("tool")
    if chosen:
        if chosen not in ROLE_TOOLS[role]:
            raise ValueError("工具未授权")
        return (chosen,)
    return ROLE_TOOLS[role]


def authorize(task, day, name, args, *, fixed_day=True):
    if name not in allowed_tools(task):
        raise ReadValidationError("工具或参数未授权", repairable=False)
    if not isinstance(args, dict):
        raise ReadValidationError(f"{name} 参数必须是 JSON 对象")
    fields = ARGUMENTS.get(name, {"day"})
    if "domain" in args:
        raise ReadValidationError(f"{name} 工具参数超出范围，domain 由系统指定", repairable=False)
    if args.keys() - fields:
        raise ReadValidationError(f"{name} 工具参数超出范围，只接受 {', '.join(sorted(fields))}")
    if "day" in fields and not args.get("day"):
        raise ReadValidationError(f"{name} 缺少查询日期 day")
    if "day" in fields and fixed_day and args["day"] != day:
        raise ReadValidationError("日期与计划不符")
    if name == "get_task":
        args = {k: v.strip() if isinstance(v, str) else v for k, v in args.items() if v is not None}
    for key in ("task_id", "title", "keyword", "sender"):
        if key in args and (not isinstance(args[key], str) or len(args[key]) > 120):
            raise ReadValidationError(f"{name} 无效的查询条件，{key} 须为 120 字以内的字符串")
    if name == "get_task" and (len(args) != 1 or not all(args.values())):
        raise ReadValidationError("get_task 请指定完整任务名称 title 或已知 task_id，二选一")
    if args.get("status", "open") not in ("open", "done", "all", "undated", "overdue"):
        raise ReadValidationError("list_tasks 未知的待办状态，status 只接受 open/done/all/undated/overdue")
    if "tracked_only" in args and type(args["tracked_only"]) is not bool:
        raise ReadValidationError("list_tasks 无效的待办范围，tracked_only 须为布尔值")
    if name == "search_messages" and args.get("end") is None:
        args = dict(args, end=day)
    try:
        for key in ("day", "start", "end"):
            value = args.get(key)
            if value is not None and date.fromisoformat(value).isoformat() != value:
                raise ValueError
        check_range(args.get("start"), args.get("end"))
    except (TypeError, ValueError):
        raise ReadValidationError(f"{name} 查询日期或日期范围无效，使用 YYYY-MM-DD 且 start 不晚于 end") from None
    return dict(args, domain=task["agent"]) if name in SHARED else args


def prepare_reads(job, decisions, prior):
    """Validate the entire turn before reserving any slots. Keep the model's order."""
    task, day = job["task"], job["day"]

    def checked(name, args):
        return authorize(task, day, name, args, fixed_day=not job.get("autonomous"))

    seen = []
    for step in prior:
        fn = step["call"]["function"]
        seen.append(read_key(fn["name"], checked(fn["name"], json.loads(fn["arguments"]))))
    if not decisions:
        raise ReadValidationError("无有效工具调用")
    batch = []
    for call in decisions if isinstance(decisions, list) else [decisions]:
        if not isinstance(call, dict) or not isinstance(call.get("id"), str) or not call["id"].strip():
            raise ReadValidationError("无有效工具调用")
        name, args = call.get("name"), call.get("args")
        actual = checked(name, args)
        identity = read_key(name, actual)
        if identity in seen:
            continue
        seen.append(identity)
        batch.append(dict(id=call["id"], name=name, args=args, actual=actual))
    if task.get("tool") and len(batch) > 1:
        raise ReadValidationError("定向任务仅允许一次查询")
    return batch


def read_key(name, actual):
    """A normalized read identity, including the server-assigned domain."""
    defaults = {"keyword": "", "sender": "", "start": None, "end": None,
                "tracked_only": False, "status": "open"}
    fields = {k: v for k, v in actual.items() if k not in defaults or v != defaults[k]}
    return name, json.dumps(fields, sort_keys=True, ensure_ascii=False)


def empty_read(name, payload):
    if name == "get_task":
        return payload.get("task") is None
    if name in ("search_messages", "list_tasks"):
        return not payload.get("messages" if name == "search_messages" else "tasks")
    return not (payload.get("events") or payload.get("notices") or payload.get("meetings"))


def absorb(report, name, payload, question):
    domain, day = report["domain"], report["day"]
    if name in SHARED:
        key = {"search_messages": "messages", "list_tasks": "tasks", "get_task": "task"}[name]
        value = payload[key]
        rows = ([value] if value else []) if key == "task" else value
        if not isinstance(rows, list) or any(row["domain"] != domain for row in rows):
            raise ValueError("返回事项不属于当前角色")
        if key == "task":
            # Keep the original field for planned references. Multiple details also form a list.
            previous = report.get("task")
            report["task"] = value
            report["task_reason"] = payload.get("reason")
            if previous:
                rows = [previous, *rows]
                key = "tasks"
        if key != "task":
            unique = {row["id"]: row for row in report.get(key, [])}
            for row in rows:
                unique[row["id"]] = {**unique.get(row["id"], {}), **row}
            report[key] = list(unique.values())
        if payload.get("truncated"):
            report["truncated"] = True
    else:
        items = payload["events"]
        if not isinstance(items, list) or any(i["domain"] != domain or i["day"] != day for i in items):
            raise ValueError("日程不属于当前任务")
        report["events"] = list({i["id"]: i for i in report["events"] + items}.values())
        if name == "read_work":
            report["notices"] = report.get("notices", []) + payload.get("notices", [])
    report["text"] = describe_items(report, question)


def describe_items(report, question):
    def task_line(item):
        prefix = f"{item['id']} · " if "编号" in question or item["id"] in question else ""
        return prefix + describe_task(item)

    multi_day = any(e["day"] != report["day"] for e in report["events"])
    lines = [(e["day"] + " " if multi_day else "") +
             f"{e['start_at']}–{e['end_at']}  {e['title']} · {e['place']}" for e in report["events"]]
    if re.search("飞书|消息", question):
        lines += report.get("notices", [])
    for msg in report.get("messages", []):
        lines.append(f"{msg['sent_at']} · {msg['channel']} · {msg['sender']} · {msg['subject']}\n{msg['body']}")
    for t in report.get("tasks", []):
        if t["id"] != (report.get("task") or {}).get("id"):
            lines.append(task_line(t))
    if "task" in report:
        t = report["task"]
        if not t:
            lines.append(report.get("task_reason") or "没有唯一匹配的任务，请核对名称或来源")
        else:
            tracked = "已加入待办" if t["tracked"] else "未加入待办"
            lines.append(f"{task_line(t)}\n{t['source']} · {tracked}\n{t['details'] or ''}")
            if t.get("depends_on"):
                lines.append("前置事项 · " + (t.get("depends_title") or t["depends_on"]))
    if report.get("truncated"):
        lines.append("仅显示部分结果，可缩小查询范围。")
    return "\n".join(lines) or "没有记录"


def demo_task_id(question):
    match = TASK_KEY.search(question)
    if match:
        return match[0].upper() if "-" in match[0] else match[0].lower()


def demo_request(question, day, domains):
    """Route offline samples only. The live Supervisor supplies its own plan."""
    number = demo_task_id(question)
    titles = re.findall("「([^」]+)」", question)
    named_lookup = titles and re.search("查|任务|多久|几分钟|先完成|期限", question)
    if not number and not named_lookup and not re.search("待办|导师|实验|竞赛|比赛|考试|邮件|通知|截止|逾期|项目任务|项目开发|联调|作业|任务编号", question):
        return None
    if re.search("(?<!实习)导师|实验|竞赛|比赛|考试|作业", question) and "study" not in domains:
        domains.append("study")
    academic_mail = re.search("校内邮件|(?<!实习)导师.*实验", question)
    if academic_mail and "study" not in domains:
        domains.append("study")
    if re.search("项目|实习|联调", question) and "work" not in domains and "study" not in domains:
        domains.append("work")
    if number and "-" in number:
        domains = [{"ST": "study", "WK": "work", "LF": "life"}[number[:2]]]
    todo = None
    if "待办" in question:
        action = next((a for a, pattern in [
            ("delete", "删除|移除"), ("complete", "标记完成|完成待办"),
            ("update", "修改待办|更新待办"), ("add", "新建|新增|添加|加入|加到|加进|记到")
        ] if re.search(pattern, question)), None)
        if action:
            title = re.search(r"待办[：:]\s*([^，,\n]+)|「([^」]+)」", question)
            target = domains[0] if domains else "life"
            priority = re.search(r"([高中低])优先级", question)
            due = re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", question)
            todo = TodoRequest(domain=target, action=action, title=title[title.lastindex].strip() if title else None,
                               task_id=number, priority=priority[1] if priority else None,
                               due_at=due[0] if due else None)
            domains = [target]
    if academic_mail or "邮件" in question:
        tasks = [PlanTask(id="Mail", agent="work", tool="search_messages", goal=question[:300])]
        if todo or re.search("截止|要求|详情|什么时候交|何时交|期限", question):
            tasks.append(PlanTask(id="Linked", agent="study" if academic_mail else "work",
                                  needs=["Mail"], inputs={"task_id": "Mail.messages.0.task_id"},
                                  tool="get_task", goal="核对关联任务详情"))
        return dict(intent="query", day=day, tasks=tasks, todo=todo)
    if not todo and len(titles) > 1:
        hints = {"study": "学习|课程|实验|作业|考试|竞赛|比赛|复习",
                 "work": "工作|实习|项目|联调|开发|接口|测试|评审",
                 "life": "生活|个人|聚餐|运动|快递|归还|续借|预订|训练"}
        tasks = []
        for i, title in enumerate(titles, 1):
            roles = [role for role, pattern in hints.items() if re.search(pattern, title)] or domains
            if len(roles) != 1 or i > MAX_TASKS:
                return dict(intent="clarify", day=day, question="请按学习、工作或生活分组告诉我要查的任务。")
            tasks.append(PlanTask(id=f"T{i}", agent=roles[0], tool="get_task", goal=f"「{title}」"))
        return dict(intent="query", day=day, tasks=tasks)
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
    number = inputs.get("task_id") or demo_task_id(question) or (todo or {}).get("task_id")
    if number:
        return "get_task", {"task_id": number}
    if fixed != "search_messages":
        titles = re.findall("「([^」]+)」", task.get("goal") or question)
        if titles and not (todo and todo["action"] == "add" and "新建" in question):
            return "get_task", {"title": titles[0]}
    topic = next((item for item in ("实验", "竞赛", "考试", "联调", "项目", "聚餐", "运动", "作业")
                  if item in question), "")
    exam_time = "考试" in question and not re.search("待办|复习|任务", question)
    if role != "life" and (fixed == "search_messages" or re.search("导师|邮件|通知", question) or exam_time):
        if "messages" not in previous:
            sender = re.search("今天(.+?)的(?:校内|工作)邮件", question)
            return "search_messages", dict(keyword="" if sender else topic,
                                           sender=sender[1] if sender else "导师" if "导师" in question else "", end=day)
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
                tracked_only="待办" in question, status="all" if todo else "done" if "已完成" in question else "open")
    if "逾期" in question:
        args.update(status="overdue")
    elif "无期限" in question or "没有截止" in question:
        args.update(status="undated")
    elif "本周" in question or "这周" in question:
        current = date.fromisoformat(day)
        start = current - timedelta(days=current.weekday())
        args.update(start=start.isoformat(), end=(start + timedelta(days=6)).isoformat())
    elif not todo and re.search("今天|明天|后天", question):
        args.update(start=day, end=day)
    return "list_tasks", args
