from datetime import date
import os
from unittest.mock import Mock

import fakeredis
import pytest
from psycopg.conninfo import conninfo_to_dict
from redis.exceptions import ConnectionError

from pilot.config import chat_ready, postgres_dsn, provider, redis_client
from pilot.model import Model
from pilot.store import Store


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("PILOT_"):
            monkeypatch.delenv(key)


def test_config(monkeypatch):
    assert not postgres_dsn()
    assert redis_client() is None
    monkeypatch.setenv("PILOT_PG_HOST", "vm.test")
    with pytest.raises(ValueError):
        postgres_dsn()
    monkeypatch.setenv("PILOT_PG_USER", "app")
    monkeypatch.setenv("PILOT_PG_PASSWORD", "a b'7@#?%")
    monkeypatch.setenv("PILOT_PG_DATABASE", "appdb")
    args = conninfo_to_dict(postgres_dsn())
    assert args["host"] == "vm.test" and args["port"] == "5432"
    assert args["password"] == "a b'7@#?%"
    monkeypatch.setenv("PILOT_REDIS_HOST", "redis.test")
    with redis_client() as client:
        assert client.connection_pool.connection_kwargs["port"] == 6379
        assert client.connection_pool.connection_kwargs["db"] == 0
    monkeypatch.setenv("PILOT_REDIS_DB", "1")
    with pytest.raises(ValueError, match="0 号库"):
        redis_client()


def test_separate_provider_keys(monkeypatch):
    monkeypatch.setenv("PILOT_BASE_URL", "https://chat.invalid/v1")
    monkeypatch.setenv("PILOT_API_KEY", "only-for-chat")
    monkeypatch.setenv("PILOT_EMBED_BASE_URL","https://vectors.invalid/v1")
    assert Model().embed_key == ""
    monkeypatch.setenv("PILOT_EMBED_API_KEY","only-for-embedding")
    assert Model().embed_key == "only-for-embedding"
    monkeypatch.setenv("PILOT_EVAL_BASE_URL","https://judge.invalid/v1")
    assert provider("EVAL_") == ("https://judge.invalid/v1", "")
    monkeypatch.setenv("PILOT_EVAL_BASE_URL","https://chat.invalid/v1/")
    assert provider("EVAL_") == ("https://chat.invalid/v1", "only-for-chat")


def test_name_only_keeps_offline_demo(monkeypatch):
    monkeypatch.setenv("PILOT_MODEL","deepseek-flash")
    assert not chat_ready() and not Model().name
    assert not Model(judge=True).name


def test_cache_isolation_ttl_cache_hits_and_failure(tmp_path,monkeypatch):
    client = fakeredis.FakeRedis(decode_responses=True)
    store = Store(tmp_path/"test.sqlite", cache=client)
    day = date.today().isoformat()
    reference = store.events(day, "study")
    key = f"lifepilot:{store.cache_id}:v1:study:{day}"
    assert 0 < client.ttl(key) <= 300
    reads = Mock(wraps=store.rows)
    monkeypatch.setattr(store, "rows", reads)
    assert store.events(day,"study") == reference
    reads.assert_not_called()
    store.events(day,"work")
    store.events(day)
    assert reads.call_count == 2
    assert list(client.scan_iter()) == [key]
    other = Store(tmp_path/"other.sqlite", cache=client)
    assert other.cache_id != store.cache_id
    client.set(key, "bad data")
    assert store.events(day,"study") == reference
    client.get = Mock(side_effect=ConnectionError("offline"))
    assert store.events(day,"study") == reference
    assert reads.call_count == 4
