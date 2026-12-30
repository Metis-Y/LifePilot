"""Offline checks for the sampling and scoring code. No chat or judge requests."""
from pilot.baseline import BASE, sample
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
