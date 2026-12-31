"""Offline checks for the sampling and scoring code. No chat or judge requests."""
from unittest.mock import AsyncMock

import pytest

from pilot.baseline import BASE, sample, sample_store
from pilot.evaluate import Review, cases, evaluate_case, expected_items, review_answer, review_material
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
            prefs, past = [extra.rows("SELECT * FROM memories WHERE id=?", (key,))[0] for key in case.target]
            assert prefs["kind"] == "semantic" and past["kind"] == "episodic"
            assert past["body"][:10] in case.request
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
        calls = [dict(name="search_messages", domain=msg["domain"], sender=msg["sender"]),
                 dict(name="get_task", domain=task["domain"], task_id=task["id"])]
        assert tools_match(case, data, calls)
        assert not tools_match(case, data, calls[::-1])
        answer = " ".join([msg["subject"], task["id"], task["title"]])
        assert not answer_matches(case, data, answer)
        assert answer_matches(case, data, answer + " " + task["due_at"])
