"""Resolve project settings without exposing credentials to the browser or logs."""
import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

ROOT = Path(__file__).resolve().parents[1]
REDIS_PREFIX = "lifepilot:"
REDIS_DB = 0


def load_settings():
    load_dotenv(ROOT / ".env", interpolate=False, encoding="utf-8-sig")


def setting(key, fallback=""):
    return os.getenv("PILOT_" + key, "").strip() or fallback


def chat_ready():
    return bool(setting("MODEL") and setting("BASE_URL"))


def provider(kind=""):
    """Share the main key only when the API endpoints match."""
    base = setting("BASE_URL").rstrip("/")
    endpoint = setting(kind + "BASE_URL", base).rstrip("/")
    key = setting(kind + "API_KEY")
    if not key and base and endpoint == base:
        key = setting("API_KEY")
    return endpoint, key


def postgres_dsn():
    if setting("DSN"):
        return setting("DSN")
    if not setting("PG_HOST"):
        return ""
    if not setting("PG_USER") or not setting("PG_DATABASE"):
        raise ValueError("PostgreSQL 还缺少 PILOT_PG_USER 或 PILOT_PG_DATABASE")
    return make_conninfo(host=setting("PG_HOST"), port=int(setting("PG_PORT","5432")),
                         user=setting("PG_USER"), dbname=setting("PG_DATABASE"),
                         password=os.getenv("PILOT_PG_PASSWORD") or None)


def redis_client():
    host = setting("REDIS_HOST")
    if not host:
        return None
    if int(setting("REDIS_DB", "0")) != REDIS_DB:
        raise ValueError("LifePilot 统一使用 Redis 0 号库，通过 lifepilot: 前缀隔离项目键")
    return Redis(host=host, port=int(setting("REDIS_PORT","6379")), db=REDIS_DB,
                 username=setting("REDIS_USER") or None, password=os.getenv("PILOT_REDIS_PASSWORD") or None,
                 decode_responses=True, socket_timeout=2, socket_connect_timeout=2, retry=Retry(NoBackoff(), 0))


def connect_pg(dsn, **kwargs):
    return psycopg.connect(dsn, connect_timeout=5, **kwargs)


def configured_store():
    from .store import Store
    return Store(ROOT / "runtime/pilot.sqlite", postgres_dsn(), cache=redis_client())
