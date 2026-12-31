"""Offline checks for the sampling and scoring code. No chat or judge requests."""
import re
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from pilot.baseline import BASE, sample, sample_store, suite_cases, summarize_run
from pilot.evaluate import (Review, apply_review, cases, evaluate_case, expected_items, matches_facts,
                            recall_at_four, review_answer, review_material, summarize, valid_plan)
from pilot.expanded import expanded_cases
from pilot.model import Model
from pilot.store import Store
from pilot.student_cases import StudentCase, answer_matches, facts, tools_match


def test_baseline_composition_and_references(tmp_path):
    chosen = sample()
    assert len(chosen) == len({c.request for c in chosen}) == 24
    assert sum(bool(c.target) for c in chosen) == 4
    students = [c for c in chosen if isinstance(c, StudentCase)]
    assert len(students) == 8
    store = Store(tmp_path / "sample.db", first=BASE)
    for case in students:
        assert [t["id"] for t in facts(store, case)["tasks"]] == list(case.ids)


def test_full_suite_has_no_overlap_or_fixture_leakage(tmp_path):
    picked = suite_cases("all")
    assert len(picked) == len({c.request for _, c in picked}) == 144
    assert [c for source, c in picked if source == "regression"] == list(cases())
    assert [c for _, c in suite_cases("baseline")] == sample()
    assert all(item in picked for item in suite_cases("baseline"))
    assert picked[-24:] == suite_cases("expanded")
    for source, count, memories in (("regression", 112, 50), ("student", 8, 50), ("expanded", 24, 150)):
        assert sum(part == source for part, _ in picked) == count
        db = sample_store(tmp_path / f"{source}.db", source)
        assert len(db.rows("SELECT id FROM memories")) == memories


def test_balanced_suite_retains_both_samples_and_adds_independent_regression_cases():
    picked = suite_cases("balanced")
    assert len(picked) == len({c.request for _, c in picked}) == 72
    assert picked[:24] == suite_cases("baseline")
    assert picked[48:] == suite_cases("expanded")
    assert all(source == "regression" for source, c in picked[24:48])
    assert {c.group for _, c in picked[24:48]} == {c.group for c in cases()}
    assert {c.fault for _, c in picked if c.fault} == {"read_work", "read_courses", "read_personal"}


def test_summarize_run_keeps_judge_tokens_separate_and_missing_usage_unknown():
    row = dict(success=True, facts_passed=True, recall=None, tools=True, tool_count=1, tokens=100,
               usage=dict(sent=1, responses=[dict(tokens=100)]),
               judge_usage=dict(sent=1, responses=[dict(tokens=25)]))
    pending = dict(row, success=None, judge_usage=dict(sent=1, responses=[]))
    assert summarize_run([row])["judge_tokens"] == 25
    summary = summarize_run([row, pending])
    assert summary["passed"] == summary["pending"] == 1
    assert summary["task_success"] is None and summary["judge_tokens"] is None
    assert summary["main_tokens"] == 200 and summary["main_requests"] == 2


def test_exam_time_is_distinct_from_revision_deadline(tmp_path):
    store = Store(tmp_path / "sample.db", first=BASE)
    case = next(c for c in sample() if c.group == "inbox")
    data = facts(store, case)
    assert answer_matches(case, data, "计算机网络，9月7日 16:50，一教 B203")
    assert not answer_matches(case, data, "计算机网络，9月7日 10:00，一教 B203")
    call = dict(name="search_messages", domain="study", sender="教务办")
    assert tools_match(case, data, [call])
    assert not tools_match(case, data, [call, call])
    assert not tools_match(case, data, [dict(call, domain="work")])


@pytest.mark.asyncio
async def test_review_guard_skips_empty_and_unexpected_failure():
    judge = AsyncMock()
    case = sample()[0]
    for data in ({}, {"reply": "  "}, {"reply": "无法生成计划", "status": "failed"}):
        review = await review_answer(judge, case, data)
        assert not review["passed"] and review["source"] == "guard"
    judge.ask.assert_not_awaited()


@pytest.mark.asyncio
async def test_review_material_keeps_actual_receipts_separate_from_reference(tmp_path):
    case = next(c for c in sample() if c.group == "cross")
    store = Store(tmp_path / "review.db", first=BASE)
    evidence = {}
    row = await evaluate_case(case, store, Model(False), evidence=evidence)
    data = review_material(case, evidence)
    assert row["success"] and row["tools"]
    assert {e["domain"] for e in data["reference"]["events"]} == {"study", "life"}
    assert any(e["domain"] == "work" for e in evidence["reference"]["events"])
    assert all(o["result"]["events"] and o["args"]["day"] == case.day for o in data["observations"])
    assert "success" not in data and "expected_calls" not in data


@pytest.mark.asyncio
async def test_date_dependent_review_distinguishes_real_but_unrelated_events():
    case = next(c for c in sample() if c.group == "dependent")
    day = case.day
    published = case.reads[0][1]
    events = [dict(day=day, title="分享会", start_at="14:00"), dict(day=day, title="实习", start_at="12:00")]
    evidence = dict(reply="两场不在同一天", reference={"events": events},
                    observations=[{"result": {"events": [dict(events[1], day=published)]}},
                                  {"result": {"meetings": [dict(date=day, title="分享会", start="14:00")]}}])
    facts = review_material(case, evidence)["reference"]["required_events"]
    assert [e["retrieved"] for e in facts] == [True, False]
    assert facts[1]["day"] == day and evidence["reference"]["events"] == events


@pytest.mark.asyncio
async def test_review_keeps_successful_todo_evidence_despite_calendar_timeout(tmp_path):
    case = next(c for c in sample() if c.fault)
    store = Store(tmp_path / "review.db", first=BASE)
    evidence = {}
    await evaluate_case(case, store, Model(False), evidence=evidence)
    evidence["observations"].append({"tool": "list_tasks", "result": {"tasks": [{"id": "ST-101"}]}})
    judge = AsyncMock()
    judge.ask.return_value = Review(passed=True, reason="说明了部分缺失")
    review = await review_answer(judge, case, evidence)
    assert review["source"] == "model"
    data = judge.ask.call_args.args[2]
    assert not any(e["domain"] == "study" for e in data["reference"]["events"])
    assert any(r.get("error") == "TimeoutError" for r in data["observations"])
    assert data["observations"][-1]["result"]["tasks"][0]["id"] == "ST-101"


def test_expanded_suite_is_isolated_and_resolvable(tmp_path):
    base = sample_store(tmp_path / "original.db", "baseline")
    extra = sample_store(tmp_path / "expanded.db", "expanded")
    new = list(expanded_cases())
    known = {c.request for c in [*cases(), *sample()]}
    assert len(new) == len({c.request for c in new}) == 24
    assert len(known) == 120 and not known.intersection(c.request for c in new)
    for table, count in {"memories": 100, "events": 8, "assignments": 12, "inbox": 4}.items():
        sql = f"SELECT id FROM {table}"
        assert len(extra.rows(sql)) - len(base.rows(sql)) == count
    assert len(extra.rows("SELECT DISTINCT body FROM memories")) == 150
    for case in new:
        if case.target:
            pref, examples = case.target
            assert extra.rows("SELECT kind FROM memories WHERE id=?", (pref,))[0]["kind"] == "semantic"
            for key in examples:
                past, = extra.rows("SELECT * FROM memories WHERE id=?", (key,))
                assert past["kind"] == "episodic" and past["body"][:10] not in case.request
            assert len(extra.events(case.day, "work")) == 1
        elif case.reads:
            items = expected_items(extra, case.reads)
            assert {item["day"] for item in items} == {day for role, day in case.reads if role != "notice"}
            if case.group == "dependent":
                invite, *others = items
                assert others and any(e["start_at"] < invite["end_at"] and e["end_at"] > invite["start_at"]
                                      for e in others) == case.overlap
        else:
            tasks = facts(extra, case)["tasks"]
            assert all(t["due_at"] for t in tasks)
            if case.group == "approval":
                assert bool(tasks[0]["tracked"]) == (case.action == "complete")
            if case.group == "detail" and len(tasks) == 1:
                assert extra.rows("SELECT id FROM assignments WHERE id=?", (tasks[0]["depends_on"],))


def test_expanded_mail_needs_linked_deadline_and_correct_lookup_order(tmp_path):
    store = sample_store(tmp_path / "mail.db", "expanded")
    for case in (c for c in expanded_cases() if c.group == "message_task"):
        data = facts(store, case)
        task, msg = data["tasks"][0], data["message"]
        assert msg["sender"] in case.request and task["id"] in msg["body"]
        assert task["due_at"] not in msg["body"]
        calls = [dict(name="search_messages", domain="work", sender=msg["sender"]),
                 dict(name="get_task", domain=task["domain"], task_id=task["id"])]
        assert tools_match(case, data, calls)
        assert not tools_match(case, data, calls[::-1])
        answer = " ".join([msg["subject"], task["title"]])
        assert not answer_matches(case, data, answer)
        assert answer_matches(case, data, answer + " " + task["due_at"])


def test_questions_name_tasks_and_recall_accepts_equivalent_examples():
    for c in [*cases(), *sample(), *expanded_cases()]:
        assert not re.search(r"(?:ST|WK|LF)-\d+|编号", c.request)
        if c.target:
            assert re.findall(r"\d{4}-\d{2}-\d{2}", c.request) == [c.day]
            pref, examples = c.target
            assert recall_at_four(c.target, [{"id": pref}, {"id": examples[-1]}]) == 1
            assert recall_at_four(c.target, [{"id": e} for e in examples[:4]] + [{"id": pref}]) == .5


def test_review_quality_and_tool_efficiency_are_independent():
    row = dict(facts_passed=True, tools=False, tokens=110, tool_count=3, recall=0.0)
    apply_review(row, {"passed": True})
    assert row["success"]
    apply_review(row, {"passed": False})
    result = summarize([row], "model")
    assert result["facts_pass_rate"] == 1 and result["task_success"] == 0
    assert result["mean_tool_calls"] == 3
    apply_review(row, {"error": "TimeoutError"})
    assert summarize([row], "model")["task_success"] is None
    row["facts_passed"] = False
    apply_review(row, {"passed": True})
    assert not row["success"]


def test_card_only_required_on_explicit_request_when_conflicting(tmp_path):
    store = Store(tmp_path / "schedule.db", first=BASE)
    c = next(c for c in cases() if c.group == "memory")
    result = {"meta": {}, "reply": "实习会议和课程冲突，建议把会议推迟到下课后。"}
    assert valid_plan(store, c, store.events(c.day), result)
    assert not valid_plan(store, replace(c, requires_card=True), store.events(c.day), result)


@pytest.mark.asyncio
async def test_advice_requires_current_facts_without_prescribing_words(tmp_path, monkeypatch):
    case = next(c for c in cases() if c.group == "memory")
    store = Store(tmp_path / "advice.db", first=BASE)
    events = [e for e in store.events(case.day) if e["domain"] in ("work", "study")]

    async def stub(case, store, model, evidence):
        evidence.update(calls=[], observations=[{"result": {"events": events}}])
        return {"meta": dict(status="completed", route=dict(day=case.day, intent="query"),
                             memories=[], tokens=0), "reply": "先上课，下课后再参加会议。"}

    monkeypatch.setattr("pilot.evaluate.run_case", stub)
    assert (await evaluate_case(case, store, Model(False)))["facts_passed"]
    events.clear()
    assert not (await evaluate_case(case, store, Model(False)))["facts_passed"]


def test_publication_date_does_not_override_actual_date(tmp_path):
    c = next(c for c in expanded_cases() if c.group == "dependent" and not c.overlap)
    store = sample_store(tmp_path / "schedule.db", "expanded")
    events = expected_items(store, c.reads)
    notice, item = events
    answer = (f"{notice['title']}发布日 {c.reads[0][1]}，实际举行日 {notice['day']}，{notice['start_at']}。"
              f"当天的{item['title']} {item['start_at']}。两项不构成冲突。")
    assert matches_facts(c, events, answer)
    assert not matches_facts(c, events, answer.replace(item["start_at"], "17:00"))


def test_detail_questions_accept_title_lookups_and_require_actual_deadlines(tmp_path):
    store = sample_store(tmp_path / "tasks.db", "expanded")
    for case in (c for c in [*sample(), *expanded_cases()] if c.group == "detail"):
        data = facts(store, case)
        tasks = data["tasks"]
        assert all(t["title"] in case.request for t in tasks)
        assert tools_match(case, data, [dict(name="get_task", domain=t["domain"], title=t["title"]) for t in tasks])
        if len(tasks) == 2:
            reply = "\n".join(f"{t['title']} {t['due_at']}" for t in tasks)
            assert answer_matches(case, data, reply)
            assert not answer_matches(case, data, reply.replace(tasks[0]["due_at"], tasks[1]["due_at"]))
        else:
            assert answer_matches(case, data, f"先完成{data['prerequisite']}，预计{tasks[0]['minutes']}分钟。")
