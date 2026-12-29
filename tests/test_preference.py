import json
from unittest.mock import AsyncMock

import pytest

from pilot.memory import recall, save_memory
from pilot.model import Model, PreferenceDecision, Route
from pilot.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "preferences.sqlite")


def decision(action, target=None, quote=""):
    return PreferenceDecision(route=Route(intent="memory", day="2026-11-01", domains=[]),
                              action=action, target_id=target, change_quote=quote)


@pytest.mark.asyncio
@pytest.mark.parametrize("question,quote", [
    ("查一下明天的会议", "我不喜欢开早会"),
    ("假如我不喜欢开早会呢", "我不喜欢开早会"),
    ("我不喜欢开早会，但请不要记住", "我不喜欢开早会"),
    ("仅限今天，下午不安排会议", "仅限今天，下午不安排会议"),
])
async def test_untrusted_preference_is_not_sent_for_review(store, question, quote):
    review = AsyncMock()
    result, _ = await save_memory(store, Model(False), question, quote, review)
    assert result["status"] == "ignored"
    review.assert_not_called()
    assert len(store.rows("SELECT id FROM memories")) == 50


@pytest.mark.asyncio
async def test_ambiguous_and_invalid_changes_never_overwrite(store):
    text = "早上八点前可以安排会议"
    before = store.rows("SELECT * FROM memories ORDER BY id")
    for choice in (decision("ignore"), decision("uncertain"), decision("update", "pref-5"),
                   decision("update", "pref-5", "以后" + text),
                   decision("update", "past-0", "以后" + text)):
        question = "以后" + text if choice.target_id == "past-0" else text
        result, _ = await save_memory(store, Model(False), question, text, AsyncMock(return_value=choice))
        assert result["status"] in {"ignored", "uncertain"}
    assert store.rows("SELECT * FROM memories ORDER BY id") == before


@pytest.mark.asyncio
async def test_replacement_refreshes_vector_and_guards_against_stale_review(store):
    old = store.rows("SELECT id,body FROM memories WHERE id='pref-5'")[0]
    assert store.save_preference(old["body"].rstrip("。"))["status"] == "duplicate"
    model = Model(False)
    model.embedding = "mock-vector"
    new = "以后早上八点前可以安排会议"

    async def embed(texts):
        return [[1., 0.] if text == new else [0., 1.] for text in texts]

    model.embed = embed
    review = AsyncMock(return_value=decision("update", old["id"], new))
    result, _ = await save_memory(store, model, new, new, review)
    assert result == {"status": "updated", "id": old["id"]}
    assert old["id"] in review.await_args.args[1]
    assert not any(k.startswith("past-") for k in review.await_args.args[1])
    row = store.rows("SELECT body,embedding FROM memories WHERE id=?", (old["id"],))[0]
    assert row["body"] == new and json.loads(row["embedding"]) == {"model": "mock-vector", "v": [1., 0.]}
    assert store.save_preference("过期写入", replace=old)["status"] == "uncertain"
    items = await recall(store, model, new)
    assert items[0]["body"] == new
    assert all(r["kind"] == "semantic" for r in items)
    items = await recall(store, model, new + "，参考之前课程冲突的处理")
    assert {r["kind"] for r in items} == {"semantic", "episodic"}
