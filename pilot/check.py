"""Read-only diagnostics. Never creates a database/schema or invokes a model."""
import sys

from .config import REDIS_DB, REDIS_PREFIX, chat_ready, connect_pg, load_settings, postgres_dsn, redis_client, setting


def check():
    load_settings()
    ok = True
    print("聊天模型", "已配置，未发起请求" if chat_ready() else "未配置完整，离线回放")
    try:
        dsn = postgres_dsn()
        if dsn:
            with connect_pg(dsn) as db:
                db.execute("SET TRANSACTION READ ONLY")
                vector, can_create, schema_exists = db.execute("""
                    SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname='vector'),
                    has_database_privilege(current_database(),'CREATE'),
                    to_regnamespace('lifepilot') IS NOT NULL""").fetchone()
                print("PostgreSQL 已连接，pgvector", "已启用" if vector else "未启用")
                if not schema_exists and not can_create:
                    print("当前账号不能创建 lifepilot schema，请先在项目库中授权或创建该 schema。")
                    ok = False
                if setting("EMBED_MODEL") and not vector:
                    print("当前配置需要启用 vector 扩展。")
                    ok = False
        else:
            print("PostgreSQL 未配置，当前使用 SQLite")
    except Exception as exc:
        print("PostgreSQL 无法连接或配置不完整", type(exc).__name__)
        ok = False
    try:
        client = redis_client()
        if client:
            with client:
                client.ping()
            print(f"Redis 已通过 PING，使用 {REDIS_DB} 号库，键前缀 {REDIS_PREFIX}")
        else:
            print("Redis 未配置，查询直接读取数据库")
    except Exception as exc:
        print("Redis 无法连接", type(exc).__name__)
        ok = False
    return ok


if __name__ == "__main__":
    sys.exit(0 if check() else 1)
