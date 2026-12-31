"""Opt-in paid evaluation. Isolate each scenario and save its result immediately."""
import argparse
import asyncio
import json
import logging
import subprocess
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from .config import load_settings, setting
from .evaluate import BASE, REVIEW_PROTOCOL, SUITE_VERSION, apply_review, cases, evaluate_case, review_answer, summarize
from .expanded import expanded_cases, install
from .model import Model, non_thinking_options
from .store import Store, dump
from .student_cases import StudentCase, evaluate_student, student_cases

# Zero-based positions inside each group. Freeze these before the first request.
SELECTION = {
    "single": (0, 7), "cross": (2, 9), "plan": (7, 12), "memory": (0, 5, 11, 18),
    "failure": (3,), "long": (5,), "multi_day": (1,), "mixed": (1,),
    "scoped": (0,), "dependent": (1,),
}

# Additional coverage for the 72-case suite, disjoint from the fixed baseline.
EXTRA = {
    "single": (3, 10, 14), "cross": (0, 5, 10, 19), "plan": (1, 5, 9, 16, 23),
    "memory": (3, 9, 16), "failure": (4, 8), "long": (2, 9), "multi_day": (0, 2),
    "mixed": (0,), "scoped": (2,), "dependent": (0,),
}


def select_regression(selection):
    groups = defaultdict(list)
    for case in cases():
        groups[case.group].append(case)
    return [groups[group][i] for group, indices in selection.items() for i in indices]


def sample():
    return select_regression(SELECTION) + list(student_cases())


def suite_cases(suite):
    """The 24-case baseline is a subset of the first two collections."""
    if suite == "baseline":
        return [("student" if isinstance(c, StudentCase) else "regression", c) for c in sample()]
    if suite == "expanded":
        return [("expanded", c) for c in expanded_cases()]
    if suite == "balanced":
        return (suite_cases("baseline") + [("regression", c) for c in select_regression(EXTRA)]
                + suite_cases("expanded"))
    if suite != "all":
        raise ValueError("未知题集")
    return ([("regression", c) for c in cases()] + [("student", c) for c in student_cases()]
            + [("expanded", c) for c in expanded_cases()])


def summarize_run(rows):
    metrics = summarize(rows, "model")
    metrics.update(passed=sum(r["success"] is True for r in rows),
                   pending=sum(r["success"] is None for r in rows))
    for key, label in (("usage", "main"), ("judge_usage", "judge")):
        if not any(key in r for r in rows):
            continue
        sent = sum(r[key]["sent"] for r in rows)
        tokens = [res["tokens"] for r in rows for res in r[key]["responses"]]
        metrics[label + "_requests"] = sent
        metrics[label + "_tokens"] = sum(tokens) if len(tokens) == sent and None not in tokens else None
    return metrics


def save(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf8")


def error_name(error):
    if isinstance(error, BaseExceptionGroup):
        return ", ".join(error_name(e) for e in error.exceptions)
    return type(error).__name__


def checked_client(model, audit):
    async def before(req):
        body = json.loads(req.content)
        options = non_thinking_options(model.base)
        if body.get("model") != model.name or any(body.get(k) != v for k, v in options.items()):
            raise ValueError("模型或关闭思考选项不符，停止发送")
        audit["sent"] += 1

    async def after(response):
        await response.aread()
        usage = response.json().get("usage") if response.is_success else None
        usage = usage or {}
        audit["responses"].append(dict(http=response.status_code, tokens=usage.get("total_tokens"),
                                       reasoning=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens")))

    return httpx.AsyncClient(event_hooks={"request": [before], "response": [after]})


def sample_store(path, suite):
    store = Store(path, first=BASE)
    if suite == "expanded":
        install(store)
    return store


async def seed_vectors(root, model, suite="baseline"):
    """Embed identical public fixture memories once. Each case owns its own copy."""
    if not model.embedding:
        return []
    store = sample_store(root / "seeds.db", suite)
    rows = store.rows("SELECT id,body FROM memories ORDER BY id")
    vectors = []
    for i in range(0, len(rows), 32):
        group = rows[i:i+32]
        values = await model.embed([r["body"] for r in group])
        for row, vector in zip(group, values, strict=True):
            vectors.append((dump(dict(model=model.embedding, v=vector)), row["id"], row["body"]))
    return vectors


async def run_one(case, store, chat, judge):
    audit = {"sent": 0, "responses": []}
    evidence = {}
    async with checked_client(chat, audit) as client:
        model = Model(http_client=client)
        try:
            execute = evaluate_student if isinstance(case, StudentCase) else evaluate_case
            row = await execute(case, store, model, evidence=evidence)
        except Exception as exc:
            row = dict(group=case.group, request=case.request, success=False, facts_passed=False, tools=False,
                       tool_count=len(evidence.get("calls", [])),
                       recall=0 if case.target else None, error=error_name(exc))
    totals = [r["tokens"] for r in audit["responses"]]
    row.update(tokens=sum(totals) if audit["sent"] == len(totals) and totals and None not in totals else None,
               evidence=evidence, usage=audit)
    if judge:
        checks = {"sent": 0, "responses": []}
        async with checked_client(judge, checks) as client:
            try:
                apply_review(row, await review_answer(Model(judge=True, http_client=client), case, evidence))
            except Exception as exc:
                apply_review(row, {"error": error_name(exc)})
        row["judge_usage"] = checks
    return row


async def main(review=False, suite="baseline"):
    load_settings()
    logging.getLogger("mcp").setLevel(logging.WARNING)
    chat = Model()
    judge = Model(judge=True) if review else None
    if not chat.name or review and not judge.name:
        raise SystemExit("请先配置主模型和所需的评审模型。")
    picked = suite_cases(suite)
    if len({c.request for _, c in picked}) != len(picked):
        raise SystemExit("题库含重复请求，已停止发送。")
    revision = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    started = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = Path("runtime") / (suite + "-" + started)
    output.mkdir(parents=True, exist_ok=False)
    settings = dict(revision=revision, suite=suite, started=started, today=BASE.isoformat(), model=chat.name,
                    orchestration=setting("ORCHESTRATION", "planned"),
                    embedding=chat.embedding, judge=judge.name if judge else None, thinking=False,
                    suite_version=SUITE_VERSION, review_protocol=REVIEW_PROTOCOL if judge else None,
                    cases=[dict(collection=source, **asdict(c)) for source, c in picked])
    save(output / "manifest.json", settings)
    print(output, flush=True)
    # Separate stores and thread IDs. Never connect to the user's PostgreSQL or Redis.
    slots = asyncio.Semaphore(3)
    with TemporaryDirectory(dir=output) as tmp:
        root = Path(tmp)
        # Expanded data includes every original memory. The UPDATE below only
        # matches rows already present in the individual case's own fixture.
        vectors = await seed_vectors(root, chat, "expanded" if any(s == "expanded" for s, _ in picked) else "baseline")

        async def run(i, source, case):
            async with slots:
                store = sample_store(root / f"{i}.db", source)
                if vectors:
                    with store.tx() as q:
                        q("UPDATE memories SET embedding=? WHERE id=? AND body=?", vectors, many=True)
                row = await run_one(case, store, chat, judge)
                row.update(id=i, collection=source)
                save(output / f"case-{i:02}.json", row)
                print(i, case.group, row.get("error", "recorded"), row["usage"]["sent"], flush=True)
                return row

        results = await asyncio.gather(*(run(i, source, c) for i, (source, c) in enumerate(picked, 1)))
    metrics = summarize_run(results)
    parts = defaultdict(list)
    for row in results:
        parts[row["collection"]].append(row)
    if suite in ("all", "balanced"):
        # Report the same sample without paying for it twice.
        selected = {c.request for c in sample()}
        parts["baseline"] = [r for r in results if r["request"] in selected]
        parts["additional"] = [r for r in parts["regression"] if r["request"] not in selected]
    breakdown = {key: summarize_run(rows) for key, rows in parts.items()}
    save(output / "report.json", dict(config=settings, metrics=metrics, breakdown=breakdown, cases=results))
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", action="store_true", required=True, help="Allow paid API requests")
    parser.add_argument("--judge", action="store_true", help="Request independent reviews, one per case")
    parser.add_argument("--suite", choices=("baseline", "expanded", "balanced", "all"), default="baseline",
                        help="Run the baseline (24), expanded (24), balanced (72) or full (144) suite")
    args = parser.parse_args()
    asyncio.run(main(args.judge, args.suite))
