import asyncio
import json
import re
from math import sqrt

from .model import Report
from .store import dump, preference_key


def advice_query(question, events):
    """Look for similar decisions, without importing a whole calendar into the search."""
    if not re.search("协调|建议|推荐|规划|怎么排|如何安排|帮我安排|调整|改期|偏好|习惯|优先|换个|权衡|取舍|留出|腾出", question):
        return ""
    topic = re.sub(r"\d{4}[-年]\d{1,2}[-月]\d{1,2}日?|\d{1,2}月\d{1,2}日|今天|明天|后天", "", question)
    if any(a["domain"] == "study" and b["domain"] == "work" and a["day"] == b["day"]
           and a["start_at"] < b["end_at"] and b["start_at"] < a["end_at"]
           for a in events for b in events):
        topic += " 课程与会议冲突 调整会议"
    return topic.strip()


def advice_context(memories):
    """Memory IDs and historical timestamps are for inspection, not scheduling."""
    return [dict(kind=m["kind"], body=re.sub(r"^\d{4}-\d{2}-\d{2}[，, ]+", "", m["body"])
                 if m["kind"] == "episodic" else m["body"]) for m in memories]


def grams(text):
    text = "".join(c for c in text.lower() if c.isalnum())
    return {text[i:i+2] for i in range(len(text) - 1)} or {text}


async def rank_memories(store, model, text, *, semantic_only=False, use_vectors=True):
    scope = " WHERE kind='semantic'" if semantic_only else ""
    rows = store.rows("SELECT * FROM memories" + scope + " ORDER BY id")
    terms = grams(text)
    scores = {}
    embedding = None
    for r in rows:
        other = grams(r["body"])
        scores[r["id"]] = len(terms & other) / sqrt(len(terms) * len(other))
    if use_vectors and model.embedding:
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


async def recall(store, model, text, k=4, *, use_vectors=True):
    ranked, _ = await rank_memories(store, model, text, use_vectors=use_vectors)
    # Prevent many similar past episodes from hiding all explicit preferences.
    selected = []
    for row in ranked:
        if row["kind"] not in {r["kind"] for r in selected}:
            selected.append(row)
    for row in ranked:
        if len(selected) >= k:
            break
        if row in selected:
            continue
        # Near-duplicate episodes often differ only by date.
        terms = grams(row["body"])
        if any(len(terms & other) / len(terms | other) >= .7
               for other in (grams(s["body"]) for s in selected if s["kind"] == row["kind"])):
            continue
        selected.append(row)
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
