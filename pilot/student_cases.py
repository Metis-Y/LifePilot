"""Student workflows scored only against records in a private sample database."""
import re
from dataclasses import dataclass

from .evaluate import BASE, Case, run_case


@dataclass
class StudentCase(Case):
    ids: tuple = ()
    action: str = ""


def student_cases():
    def sample(group, text, ids, action=""):
        return StudentCase(group, BASE.isoformat(), text, "", ids=ids, action=action)

    yield sample("inbox", "查一下今天教务办发的考试通知。哪门课，几月几号几点开考，在哪间教室？",
                 ("ST-104",))
    yield sample("inbox", "项目负责人今天那封工作邮件的主题是什么？下一步安排做什么？",
                 ("WK-101",))
    yield sample("tasks", "生活待办里哪些还没完成，也没有截止日期？只列标题。", ("LF-002",), "undated")
    yield sample("tasks", "今天之前已经逾期、还没完成的学习待办有哪些？只列标题。", ("ST-001",), "overdue")
    yield sample("detail", "实习看板上的「预约冲突检测联调」要先完成什么？联调本身预计需要多少分钟？", ("WK-202",))
    yield sample("detail", "查一下「程序设计竞赛报名」和「确认社团迎新聚餐人数」的截止日期和时间，按任务名分两行列出。",
                 ("ST-103", "LF-101"))
    yield sample("approval", "把「进程调度模拟实验报告」加入我的待办，沿用原任务的标题和截止时间。", ("ST-201",), "add")
    yield sample("approval", "我想把生活待办「取校园快递」标记为完成，先让我确认。", ("LF-001",), "complete")


def has_stamp(text, stamp):
    day, clock = stamp.split()
    y, m, d = map(int, day.split("-"))
    h, minute = map(int, clock.split(":"))
    when = rf"(?<!\d)(?:{y}[-/.年])?0?{m}[-/.月]0?{d}(?!\d)"
    time = rf"(?<!\d)0?{h}[:：点时]{minute:02}(?!\d)"
    return bool(re.search(when, text) and re.search(time, text))


def facts(store, case):
    tasks = [store.rows("SELECT * FROM assignments WHERE id=?", (key,))[0] for key in case.ids]
    data = {"tasks": tasks}
    if case.group == "detail" and len(tasks) == 1:
        data["prerequisite"] = store.rows("SELECT title FROM assignments WHERE id=?", (tasks[0]["depends_on"],))[0]["title"]
    if case.group == "inbox":
        data["message"] = store.rows("SELECT * FROM inbox WHERE task_id=? AND channel IN (?,?)",
                                     (case.ids[0], "教务通知", "工作邮件"))[0]
        if tasks[0]["domain"] == "study":
            data["exam"] = store.rows("SELECT * FROM events WHERE id=?", ("cs-" + case.ids[0],))[0]
    if case.group == "message_task":
        data["message"], = store.rows("SELECT * FROM inbox WHERE task_id=?", (case.ids[0],))
    return data


def tools_match(case, data, calls):
    task = data["tasks"][0]
    def lookup(call, item):
        return (call["name"] == "get_task" and call.get("domain") == item["domain"]
                and (call.get("task_id") == item["id"] or call.get("title") == item["title"]))
    if case.group == "detail":
        return len(calls) == len(data["tasks"]) and all(any(lookup(c, t) for c in calls) for t in data["tasks"])
    if case.group == "message_task":
        if len(calls) != 2 or not lookup(calls[1], task):
            return False
        calls = calls[:1]
    domain = "work" if case.group == "message_task" else task["domain"]
    if len(calls) != 1 or calls[0].get("domain") != domain:
        return False
    call = calls[0]
    if case.group in ("inbox", "message_task"):
        msg = data["message"]
        day = msg["sent_at"][:10]
        return (call["name"] == "search_messages"
                and call.get("sender", "") in msg["sender"]
                and call.get("keyword", "") in msg["subject"] + " " + msg["body"]
                and (call.get("start") or day) <= day <= (call.get("end") or day))
    if case.group == "tasks":
        return (call["name"] == "list_tasks" and call.get("day") == case.day
                and call.get("status") == case.action and call.get("tracked_only") is True
                and call.get("keyword", "") in task["title"]
                and (not call.get("start") or bool(task["due_at"] and call["start"] <= task["due_at"][:10]))
                and (not call.get("end") or bool(task["due_at"] and task["due_at"][:10] <= call["end"])))
    return lookup(call, task)


def answer_matches(case, data, reply):
    task = data["tasks"][0]
    if case.group == "message_task":
        return (all(field in reply for field in (data["message"]["subject"], task["title"]))
                and has_stamp(reply, task["due_at"]))
    if case.group == "inbox":
        if "exam" in data:
            exam = data["exam"]
            return (exam["title"].removesuffix("考试") in reply and "B203" in reply
                    and has_stamp(reply, exam["day"] + " " + exam["start_at"]))
        return data["message"]["subject"] in reply and "联调" in reply
    if case.group == "tasks":
        return all(t["title"] in reply for t in data["tasks"])
    if len(case.ids) == 1:
        return (data["prerequisite"] in reply
                and bool(re.search(rf"(?<!\d){task['minutes']}\s*分钟", reply)))
    return all(any(t["title"] in line and has_stamp(line, t["due_at"]) for line in reply.splitlines())
               for t in data["tasks"])


def check_decision(case, store, task, card, evidence):
    if not card or (card.get("kind"), card.get("action"), card.get("task_id")) != ("todo", case.action, task["id"]):
        return False
    accept = case.action == "add"
    decision = store.decide(card["id"], accept)
    actual = store.rows("SELECT * FROM assignments WHERE id=?", (task["id"],))
    evidence.update(decision=decision, after=actual)
    expected = dict(task, tracked=1, version=task["version"] + 1) if accept else task
    return decision["status"] == ("accepted" if accept else "cancelled") and actual == [expected]


async def evaluate_student(case, store, model, evidence):
    data = facts(store, case)
    evidence["reference"] = data
    before = store.rows("SELECT * FROM assignments ORDER BY id")
    result = await run_case(case, store, model, evidence)
    meta = result["meta"]
    good = meta["status"] == "completed" and before == store.rows("SELECT * FROM assignments ORDER BY id")
    if case.group == "approval":
        good = good and check_decision(case, store, data["tasks"][0], meta.get("proposal"), evidence)
    else:
        good = good and "proposal" not in meta and answer_matches(case, data, result["reply"])
    good = good and bool(result["reply"].strip())
    return dict(group=case.group, request=case.request, success=good, facts_passed=good, recall=None,
                tool_count=len(evidence["calls"]),
                tools=tools_match(case, data, evidence["calls"]), tokens=meta["tokens"])
