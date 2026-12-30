"""Initialize samples and optionally rewrite workplace notifications with a model."""
import asyncio
import argparse
from .config import configured_store, load_settings
from pydantic import BaseModel, Field
from .model import Model


class Notices(BaseModel):
    bodies: list[str] = Field(min_length=1, max_length=20)


async def enrich(store, model):
    notes = store.rows("SELECT * FROM notices ORDER BY id")
    updates = []
    for i in range(0, len(notes), 20):
        batch = notes[i:i+20]
        output = await model.ask(Notices,
            "逐条将模拟飞书消息改写成自然的工作通知。顺序、数量、会议名和原意不变。"
            "不要加人名、链接、日期或时间。每条最多100字。", [n["body"] for n in batch])
        for note, text in zip(batch, output.bodies, strict=True):
            if not 0 < len(text.strip()) <= 100 or note["body"].split(" · ")[0] not in text:
                raise ValueError(f"第 {note['id']} 条校验失败，未写入数据库")
            updates.append((text, note["id"]))
    with store.tx() as q:
        q("UPDATE notices SET body=? WHERE id=?", updates, many=True)
    return len(updates)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--enrich", action="store_true", help="Rewrite synthetic notices using your chosen model")
    args = parser.parse_args()
    load_settings()
    db = configured_store()
    if args.enrich:
        llm = Model()
        if not llm.name:
            raise SystemExit("请先配置 PILOT_MODEL 和 PILOT_BASE_URL")
        print("已改写模拟通知", asyncio.run(enrich(db, llm)))
    else:
        counts = db.rows("""SELECT (SELECT COUNT(*) FROM events) AS events,
                          (SELECT COUNT(*) FROM inbox) AS inbox,
                          (SELECT COUNT(*) FROM assignments) AS tasks,
                          (SELECT COUNT(*) FROM assignments WHERE tracked=1) AS tracked""")[0]
        print("样例已就绪，保留已有记录。当前共 {events} 条日程，{inbox} 条收件箱消息，"
              "{tasks} 项任务，其中 {tracked} 项已加入待办。".format(**counts))
