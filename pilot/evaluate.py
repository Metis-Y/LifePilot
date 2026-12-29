"""End-to-end evaluation, isolated from the user's database. Default is offline."""
import argparse
import asyncio
import json
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import islice
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from pydantic import BaseModel, Field

from .config import chat_ready, load_settings
from .graph import Run
from .model import Model
from .store import Store, uid
from .tools import connect

BASE = date(2026, 9, 1)
TOOLS = {"study": "read_courses", "work": "read_work", "life": "read_personal"}


class Review(BaseModel):
    passed: bool
    reason: str = Field(max_length=200)


@dataclass
class Case:
    group: str
    day: str
    request: str
    domains: str
    fault: str = ""
    target: tuple = ()


def cases():
    for i in range(15):
        when, domains, key = [("今天", "work", "会议"), ("明天", "study", "课程"), ("后天", "life", "个人安排")][i % 3]
        day = (BASE + timedelta(days=i % 3)).isoformat()
        form = ["列出{}的{}", "{}的{}有哪些？", "想看看{}的{}", "帮我查{}的{}时间和地点", "{}有什么{}？"][i // 3]
        yield Case("single", day, form.format(when, key), domains)
    for i in range(20):
        day = (BASE + timedelta(days=i)).isoformat()
        label, domains = [("课程与会议", "study work"), ("工作和个人安排", "work life"),
                          ("课程和生活安排", "study life"), ("所有日程", "study work life")][i % 4]
        yield Case("cross", day, f"请列出 {day} 的{label}", domains)
    for i in range(25):
        day = (BASE + timedelta(days=i)).isoformat()
        request = ["协调这天的安排", "如有冲突请建议调整会议时间", "检查安排，有重叠就帮我重新规划"][i % 3]
        yield Case("plan", day, f"{day} {request}", "study work life")
    for i in range(20):
        offset = i + 1 + i // 2
        day = (BASE + timedelta(days=offset)).isoformat()
        past = BASE - timedelta(days=offset + 1)
        yield Case("memory", day, f"协调 {day} 的安排。优先保证专业课出勤，可参考 {past} 的经历。",
                   "study work life", target=("pref-0", f"past-{offset}"))
    for i in range(10):
        day = (BASE + timedelta(days=i)).isoformat()
        yield Case("failure", day, f"协调 {day} 的安排", "study work life", fault=list(TOOLS.values())[i % 3])
    for i in range(10):
        day = (BASE + timedelta(days=i)).isoformat()
        yield Case("long", day, f"查看 {day} 的课程", "study")


def minutes(s):
    h, m = map(int, s.split(":"))
    return 60*h + m


def valid_plan(store, case, events, result):
    # Test-only oracle. The online scheduling node has no access to this check.
    work = next(e for e in events if e["domain"] == "work")
    fixed = [e for e in events if e["domain"] != "work"]
    def collision(start, end):
        return any(e["start_at"] < end and start < e["end_at"] for e in fixed)
    change = result["meta"].get("proposal")
    if not collision(work["start_at"], work["end_at"]):
        return not change and store.events(case.day) == events
    if not change or change["event_id"] != work["id"] or store.events(case.day) != events:
        return False
    if collision(change["start"], change["end"]) or minutes(change["end"]) - minutes(change["start"]) != 45:
        return False
    decision = store.decide(change["id"], True)
    expected = [dict(work, start_at=change["start"], end_at=change["end"], version=1), *fixed]
    return decision["status"] == "accepted" and store.events(case.day) == sorted(expected, key=lambda e:e["start_at"])


async def evaluate_case(case, store, model, judge=None):
    thread = uid()
    if case.group == "long":
        # Force a summary based on cost, without depending on the number of turns.
        model.budget = min(model.budget, 2048)
        store.save_turn(thread, "已完成上周的课程复习。" * 190, "已记录。", {}, None, "", 0)
    expected = Counter((TOOLS[d], case.day) for d in case.domains.split())
    calls = Counter()
    events = store.events(case.day)
    run = Run(store, thread, case.request, model=model, today=BASE)
    async with connect(store, memory=run.remember) as client:
        async def invoke(name, args):
            calls[name, args.get("day")] += 1
            if name == case.fault:
                raise TimeoutError("simulated failure")
            return await client(name, args)
        invoke.schemas = client.schemas
        result = await run.execute(invoke)
    meta = result["meta"]
    good = meta["route"]["day"] == case.day
    if case.fault:
        good &= "不可用" in result["reply"] and "proposal" not in meta
    elif case.group in ("plan", "memory"):
        good &= meta["route"]["intent"] == "plan" and valid_plan(store, case, events, result)
    else:
        good &= "proposal" not in meta and all(e["title"] in result["reply"] for e in events if e["domain"] in case.domains.split())
        if case.group == "long":
            good &= meta["compressed"]
    hits = {m["id"] for m in meta["memories"]}.intersection(case.target)
    row = dict(group=case.group, request=case.request, success=good,
               recall=len(hits)/len(case.target) if case.target else None,
               tools=calls == expected, tokens=meta["tokens"])
    # Keep optional qualitative review independent of the four deterministic metrics.
    if judge:
        try:
            review = await judge.ask(Review,
                "独立审阅回答是否符合用户要求、给定日程和故障情况。检查是否编造信息，给出简短依据。",
                {"today": BASE.isoformat(), "request": case.request, "events": events,
                 "unavailable": case.fault, "reply": result["reply"]})
            row["review"] = review.model_dump()
        except Exception as exc:
            row["review"] = {"error": type(exc).__name__}
    return row


async def main(live, review=False, limit=None):
    logging.getLogger("mcp").setLevel(logging.WARNING)
    if review and not live:
        raise SystemExit("--judge 需要同时指定 --model。离线评测不会调用模型。")
    if live:
        load_settings()
        if not chat_ready():
            raise SystemExit("请先配置 PILOT_MODEL 和 PILOT_BASE_URL")
    judge = Model(judge=True) if review else None
    if judge and not judge.name:
        raise SystemExit("请先配置 PILOT_EVAL_MODEL 和评审接口地址")
    if limit is not None and limit < 1:
        raise SystemExit("--limit 至少为 1")
    results = []
    mode = "model" if live else "demo"
    output = Path("runtime")
    output.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=output) as root:
        for i, case in enumerate(islice(cases(), limit)):
            store = Store(Path(root)/f"case-{i}.sqlite", first=BASE)
            try:
                row = await evaluate_case(case, store, Model(live), judge)
            except Exception as exc:
                row = dict(group=case.group, request=case.request, success=False, tools=False,
                           tokens=None, recall=0 if case.target else None, error=type(exc).__name__)
            results.append(row)
    recalls = [r["recall"] for r in results if r["recall"] is not None]
    metrics = {"mode":mode, "n":len(results),
               "task_success":mean(r["success"] for r in results),
               "memory_recall_at_4":mean(recalls) if recalls else None,
               "tool_exact_match":mean(r["tools"] for r in results),
               "mean_tokens":mean(r["tokens"] for r in results) if all(r["tokens"] is not None for r in results) else None}
    report = {"metrics":metrics,"cases":results}
    if judge:
        report["judge"] = {"model":judge.name, "tokens":judge.tokens if judge.usage_complete else None}
    suffix = f"-{limit}" if limit else ""
    (output/f"eval-{mode}{suffix}.json").write_text(json.dumps(report,ensure_ascii=False,indent=2), encoding="utf-8")
    print(json.dumps(metrics,indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", action="store_true", help="Use the configured model and incur API usage")
    parser.add_argument("--judge", action="store_true", help="Request a separate paid qualitative review for each case")
    parser.add_argument("--limit", type=int, help="Run only the first N cases")
    args = parser.parse_args()
    asyncio.run(main(args.model, args.judge, args.limit))
