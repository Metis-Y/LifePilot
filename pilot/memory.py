import json
from math import sqrt

from .model import Report
from .store import dump


def grams(text):
    text = "".join(c for c in text.lower() if c.isalnum())
    return {text[i:i+2] for i in range(len(text) - 1)} or {text}


async def recall(store, model, text, k=4):
    rows = store.rows("SELECT * FROM memories ORDER BY id")
    terms = grams(text)
    scores = {}
    for r in rows:
        other = grams(r["body"])
        scores[r["id"]] = len(terms & other) / sqrt(len(terms) * len(other))
    if model.embedding and rows:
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
        if store.dsn:
            for row in store.rows("""SELECT id, 1 - ((embedding::jsonb->>'v')::vector <=> ?::vector) AS score
                                   FROM memories WHERE embedding::jsonb->>'model'=?""", (dump(query), model.embedding)):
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
    # Prevent many similar past episodes from hiding all explicit preferences.
    selected = []
    for row in ranked:
        if row["kind"] not in {r["kind"] for r in selected}:
            selected.append(row)
    selected.extend(r for r in ranked if r not in selected)
    return [{key: r[key] for key in ("id", "kind", "body")} for r in selected[:k]]


async def compact(model, summary, history, question, pending):
    transcript = "\n".join(f"{row['role']} {row['body']}" for row in history)
    current = question + dump(pending)
    if model.count(current) >= model.budget * .75:
        raise ValueError("当前请求过长，请缩短输入或提高上下文预算。")
    if not history or model.count(summary + transcript + current) < model.budget * .75:
        return summary + "\n" + transcript, 0
    if model.name:
        brief = await model.ask(Report, "把已有摘要和会话增量合并为300字以内的摘要，保留日期、约束、决定、待办。",
                                {"summary": summary, "history": transcript})
        return brief.text, history[-1]["id"]
    # Only a sample, extract user statements within a byte budget for offline testing.
    user_text = " ".join(r["body"] for r in history if r["role"] == "user")
    return (summary + " " + user_text).encode()[-model.budget // 2:].decode(errors="ignore"), history[-1]["id"]
