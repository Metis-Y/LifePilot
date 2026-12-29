"""Dynamic fan-out, one merge per request, and explicit human approval."""
import asyncio
import operator
import re
from datetime import date, timedelta
from time import perf_counter
from typing import Annotated, TypedDict

from langgraph.graph import StateGraph, START, END

from .memory import compact, recall
from .model import Answer, DOMAINS, Model, Report, Route, Shift
from .tools import READ_TOOLS, connect

LABELS = {"work": "工作", "study": "学习", "life": "生活"}


class State(TypedDict, total=False):
    route: Route
    reports: Annotated[list[dict], operator.add]
    answer: Answer


def demo_route(question, today, previous):
    """Limited sample router, not a general natural language time parser."""
    match = re.search(r"\d{4}-\d{2}-\d{2}", question)
    when = next((i for i, key in enumerate(("今天", "明天", "后天")) if key in question), None)
    day = match[0] if match else (today + timedelta(days=when or 0)).isoformat()
    if previous and not match and when is None:
        day = previous["day"]
    words = {"work": "工作|会议|飞书|开会|周会|实习|消息|评审", "study": "课|学业|学习",
             "life": "生活|运动|个人|聚餐|训练|羽毛球"}
    domains = [d for d, pattern in words.items() if re.search(pattern, question)]
    if re.search("协调|调整|规划|改期|冲突|安排一下|换个|重新安排", question):
        return Route(intent="plan", domains=DOMAINS, day=day)
    if not domains and re.search("安排|日程|日历|计划", question):
        domains = DOMAINS
    return Route(intent="query" if domains else "clarify", domains=domains, day=day,
                 question="" if domains else "离线模式支持按天查询课表、会议、个人安排和协调示例。可以试试「帮我协调明天的安排」。")


def demo_plan(events, previous):
    # These are fixture-specific, recorded outputs. All real scheduling is left to the model.
    item = next((e for e in events if e["domain"] == "work"), None)
    if not item:
        return Answer(text="该日期没有可回放的会议，请试试演示日历中的其他日期。")
    if item["version"] or item["start_at"] != "15:00":
        return Answer(text="这一天没有待回放的改期示例。可查看日程，或选择另一场 15:00 的模拟会议。")
    start, end = ("11:00", "11:45") if previous and previous["start"] == "16:00" else ("16:00", "16:45")
    return Answer(text=f"模拟场景中，{item['title']}与下午的课程重叠。建议保留课程，把会议改到 {start}–{end}。请确认是否修改。",
                  change=Shift(event_id=item["id"], start=start, end=end))


def proposal(change, events, day):
    if not change:
        return None
    event = next((e for e in events if e["id"] == change.event_id and e["editable"] and e["day"] == day), None)
    if not event or change.start >= change.end:
        raise ValueError("方案超出可修改范围，未更改日程。")
    return dict(**change.model_dump(), day=day, version=event["version"], title=event["title"],
                before=event["start_at"] + "–" + event["end_at"])


class Run:
    """One invocation, with no shared per-request mutable state."""
    def __init__(self, store, thread, question, emit=None, model=None, today=None):
        self.store, self.thread, self.question = store, thread, question
        self.model = model or Model()
        self.today = today or date.today()
        self.emit = emit
        self.trace, self.calls, self.recalled = [], [], []
        self.start = perf_counter()
        self.summary, self.history, self.pending = store.context(thread)

    def log(self, node, detail):
        entry = dict(node=node, detail=detail, ms=round(1000 * (perf_counter() - self.start)))
        self.trace.append(entry)
        if self.emit:
            self.emit(entry)

    async def supervisor(self, state):
        self.log("Supervisor", "分析请求，选择所需角色")
        self.context, self.cursor = await compact(self.model, self.summary, self.history,
                                                  self.question, self.pending)
        if self.cursor:
            self.log("会话记忆", "达到预算阈值，合并历史摘要")
        self.request = {"today": self.today.isoformat(), "context": self.context,
                        "pending": self.pending, "request": self.question}
        if self.model.name:
            route = await self.model.ask(Route,
                "你负责路由。按天选择 work 工作与飞书、study 课程、life 个人日历。"
                "查询为 query，全日安排查三个域。冲突判断、规划或更改已有方案用 plan。"
                "day 填 YYYY-MM-DD。超出单日或缺少条件时用 clarify，day 填今天，question 给出追问。",
                self.request)
        else:
            route = demo_route(self.question, self.today, self.pending)
        names = "、".join(LABELS[d] for d in route.domains)
        self.log("Supervisor", f"{route.day} · {names or '需要补充信息'}")
        return {"route": route}

    def collector(self, domain):
        async def collect(state):
            tool, node = READ_TOOLS[domain], LABELS[domain] + " Agent"
            args = {"day": state["route"].day}
            self.log(node, f"调用 {tool}")
            self.calls.append({"name": tool, **args})
            try:
                payload = await self.call(tool, args)
                items = payload["events"]
                if self.model.name:
                    result = await self.model.ask(Report,
                        f"你负责{LABELS[domain]}领域。根据提供的数据回答与你职责相关的部分，"
                        "注明时间地点和不能更改的约束，不臆造缺失事实。",
                        {"question": self.question, "day": args["day"], "source": payload})
                    text = result.text
                else:
                    text = "\n".join(f"{i['start_at']}–{i['end_at']}  {i['title']} · {i['place']}" for i in items)
                    if domain == "work" and re.search("飞书|消息", self.question):
                        text += "\n" + "\n".join(payload["notices"])
                report = dict(domain=domain, events=items, text=text or "没有记录")
                self.log(node, f"已读取 {len(items)} 项日程")
            except Exception as exc:
                self.log(node, f"数据读取或处理失败（{type(exc).__name__}）")
                report = dict(domain=domain, events=[], error=True)
            return {"reports": [report]}
        return collect

    async def merge(self, state):
        route = state["route"]
        reports = sorted(state.get("reports", []), key=lambda r: DOMAINS.index(r["domain"]))
        self.events = [e for r in reports for e in r["events"]]
        self.log("Supervisor", f"汇总 {len(reports)} 个来源")
        failed = [LABELS[r["domain"]] for r in reports if r.get("error")]
        if failed:
            return {"answer": Answer(text="、".join(failed) + "来源不可用，请重试。本次不生成改动。")}
        if route.intent == "clarify":
            return {"answer": Answer(text=route.question or "请说明要安排哪一天的什么事项。")}
        if route.intent == "query":
            reply = route.day + "\n\n" + "\n\n".join(
                LABELS[r["domain"]] + "\n" + r["text"] for r in reports)
            return {"answer": Answer(text=reply)}
        return {}

    async def schedule(self, state):
        self.log("日程 Agent", "检索偏好与相似经历")
        lookup = self.question + " " + " ".join(e["title"] for e in self.events)
        if {"work", "study"} <= {e["domain"] for e in self.events}:
            lookup += " 会议与课程协调"
        self.recalled = await recall(self.store, self.model, lookup)
        self.log("日程 Agent", f"召回 {len(self.recalled)} 条记忆，形成建议")
        if self.model.name:
            answer = await self.model.ask(Answer,
                "结合完整时间、来源、历史、用户反馈与偏好判断冲突。给出简洁说明。"
                "只有确需调整且能安全安排时提出一个同日可编辑事件的改期，使用原始 event_id、"
                "24 小时制 HH:MM，保留时长。其余情况 change 为 null。禁止承诺已经执行。"
                "若用户要求替代方案，避开上次建议。", {
                    **self.request, "day": state["route"].day,
                    "sources": state["reports"], "memories": self.recalled,
                })
        else:
            answer = demo_plan(self.events, self.pending)
        return {"answer": answer}

    def graph(self):
        builder = StateGraph(State)
        builder.add_node("supervisor", self.supervisor)
        builder.add_edge(START, "supervisor")
        builder.add_node("merge", self.merge)
        builder.add_node("schedule", self.schedule)
        for domain in DOMAINS:
            builder.add_node(domain, self.collector(domain))
            builder.add_edge(domain, "merge")
        builder.add_conditional_edges("supervisor", lambda s: s["route"].domains or ["merge"],
                                      [*DOMAINS, "merge"])
        builder.add_conditional_edges("merge", lambda s: END if "answer" in s else "schedule",
                                      [END, "schedule"])
        builder.add_edge("schedule", END)
        return builder.compile()

    async def execute(self, call=None):
        if call is None:
            async with connect(self.store) as invoke:
                return await self.execute(invoke)
        self.call = call
        result = await self.graph().ainvoke({})
        answer, route = result["answer"], result["route"]
        change = proposal(answer.change, self.events, route.day)
        self.log("Supervisor", "等待你确认改期" if change else "完成")
        meta = dict(route=route.model_dump(), trace=self.trace, calls=self.calls,
                    memories=self.recalled, tokens=self.model.tokens if self.model.name and self.model.usage_complete else None,
                    compressed=bool(self.cursor), mode="model" if self.model.name else "demo")
        await asyncio.to_thread(self.store.save_turn, self.thread, self.question, answer.text, meta,
                                change, self.context, self.cursor)
        return dict(thread=self.thread, reply=answer.text, meta=meta)
