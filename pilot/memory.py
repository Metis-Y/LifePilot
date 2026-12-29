import asyncio
import json
import re
from math import sqrt

from .model import Report
from .store import dump, preference_key


def grams(text):
    text = "".join(c for c in text.lower() if c.isalnum())
    return {text[i:i+2] for i in range(len(text) - 1)} or {text}


async def rank_memories(store, model, text, *, semantic_only=False):
    scope = " WHERE kind='semantic'" if semantic_only else ""
    rows = store.rows("SELECT * FROM memories" + scope + " ORDER BY id")
    terms = grams(text)
    scores = {}
    embedding = None
    for r in rows:
        other = grams(r["body"])
        scores[r["id"]] = len(terms & other) / sqrt(len(terms) * len(other))
    if model.embedding:
        missing = [r for r in rows if not r["embedding"] or
                   json.loads(r["embedding"])["model"] != model.embedding]
        for i in range(0, len(missing), 32):
            group = missing[i:i+32]
            vectors = await model.embed([r["body"] for r in group])
            with store.tx() as q:
                for r, v in zip(group, vectors, strict=True):
                    r["embedding"] = dump({"model": model.embedding, "v": v})
                    q("UPDATE memories SET embedding=? WHERE id=? AND body=?", (r["embedding"], r["id"], r["body"]))
        query = (await model.embed([text]))[0]
        embedding = dump({"model": model.embedding, "v": query})
        if store.dsn:
            sql = """SELECT id, 1 - ((embedding::jsonb->>'v')::vector <=> ?::vector) AS score
                     FROM memories WHERE embedding::jsonb->>'model'=?"""
            if semantic_only:
                sql += " AND kind='semantic'"
            for row in store.rows(sql, (dump(query), model.embedding)):
                if row["id"] in scores:
                    scores[row["id"]] += row["score"]
        else:
            norm = sqrt(sum(x*x for x in query))
            for row in rows:
                v = json.loads(row["embedding"])["v"]
                scores[row["id"]] += sum(a*b for a, b in zip(query, v, strict=True)) / max(
                    norm * sqrt(sum(x*x for x in v)), 1e-12)
    ranked = sorted((r for r in rows if scores[r["id"]] > 0),
                    key=lambda r: scores[r["id"]], reverse=True)
    return ranked, embedding


async def recall(store, model, text, k=4):
    ranked, _ = await rank_memories(store, model, text)
    # Prevent many similar past episodes from hiding all explicit preferences.
    selected = []
    for row in ranked:
        if row["kind"] not in {r["kind"] for r in selected}:
            selected.append(row)
    selected.extend(r for r in ranked if r not in selected)
    return [{key: r[key] for key in ("id", "kind", "body")} for r in selected[:k]]


async def save_memory(store, model, question, content, review):
    """Only the current user's own words may become a durable preference."""
    content = content.strip()
    if (not preference_key(content) or len(content) > 400 or content not in question
            or re.search(r"仅限今天|仅限明天|只限这次|这一次|这次临时|仅这次", content)
            or re.search(r"(?:不要|不用|别|禁止)(?:把.{0,12})?(?:记住|记下|保存|记录|存入)|假如|假设|如果我", question)):
        return {"status": "ignored"}, None
    ranked, embedding = await rank_memories(store, model, content, semantic_only=True)
    candidates = {row["id"]: row["body"] for row in ranked[:5]}
    decision = await review(content, candidates)
    result = {"status": "uncertain"}
    target = decision.target_id
    if decision.action == "ignore":
        result = {"status": "ignored"}
    elif decision.action == "duplicate" and target in candidates:
        result = {"status": "duplicate", "id": target}
    elif decision.action == "add" and not target:
        result = await asyncio.to_thread(store.save_preference, content, embedding)
    elif decision.action == "update" and target in candidates:
        quote = decision.change_quote.strip()
        if content in quote and quote in question and re.search(
                r"改为|改成|改一下|取消|不再|现在|今后|以后|从.+起|之前|原来|调整为|换成", quote):
            result = await asyncio.to_thread(store.save_preference, content, embedding,
                                             replace={"id": target, "body": candidates[target]})
    return result, decision.route


def native_messages(history):
    """Keep role boundaries and tool links, strip local SQL IDs."""
    return [{k: v for k, v in row.items() if k != "id"} for row in history]


async def compact(model, summary, history, question, pending):
    messages = native_messages(history)
    current = question + dump(pending)
    if model.count(current) >= model.budget * .75:
        raise ValueError("当前请求过长，请缩短输入或提高上下文预算。")
    if not history or model.count(summary + dump(messages) + current) < model.budget * .75:
        return summary, 0
    if model.name:
        brief = await model.ask(Report, "把已有摘要和会话增量合并为300字以内的摘要，保留日期、约束、决定、待办。",
                                {"summary": summary}, messages=[*messages, {
                                    "role": "user", "content": "请更新会话摘要，不要执行新的操作。"
                                }])
        return brief.text, history[-1]["id"]
    # Only a sample, extract user statements within a byte budget for offline testing.
    user_text = " ".join(r["content"] for r in history if r["role"] == "user")
    return (summary + " " + user_text).encode()[-model.budget // 2:].decode(errors="ignore"), history[-1]["id"]
