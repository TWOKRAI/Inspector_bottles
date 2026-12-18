"""Run the same journal contract on disposable PostgreSQL. Never use an existing DSN."""

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from uuid import uuid4

import pytest

from Services.documents.wiring import make_postgres_storage

pytest.register_assert_rewrite("Services.journal.tests.storage_contract")
from Services.journal.tests.storage_contract import StorageContractSuite  # noqa: E402

_KEY = "INSPECTOR_TEST_JOURNAL_DSN"


@pytest.fixture(scope="module")
def postgres():
    if os.environ.get("H12_POSTGRES") != "1":
        pytest.skip("set H12_POSTGRES=1 for disposable PostgreSQL integration")
    from Services.documents.testing.postgres_cluster import temporary_postgres

    with temporary_postgres() as dsn, pytest.MonkeyPatch.context() as patch:
        for key in list(os.environ):
            if key.upper().startswith("PG"):
                patch.delenv(key)
        patch.setenv(_KEY, dsn)
        yield


def config():
    return {"dsn_env": _KEY, "schema": "inspector_" + uuid4().hex}


class TestPostgresContract(StorageContractSuite):
    @pytest.fixture(autouse=True)
    def _stores(self, postgres):
        with ExitStack() as stack:
            self._stack = stack
            yield

    def make_storage(self):
        return self._stack.enter_context(closing(make_postgres_storage(config())))


def test_no_implicit_database_or_inline_credentials(monkeypatch):
    monkeypatch.delenv(_KEY, raising=False)
    for cfg in ({}, {"dsn_env": _KEY}, {"url": "postgresql://test"}, {"schema": "public", "dsn_env": _KEY}):
        with pytest.raises(ValueError):
            make_postgres_storage(cfg)


def test_dsn_file_requires_one_explicit_source(tmp_path):
    path = tmp_path / "journal.dsn"
    for cfg in ({"dsn_file": "relative.dsn"}, {"dsn_file": str(path)}, {"dsn_file": str(path), "dsn_env": _KEY}):
        with pytest.raises(ValueError):
            make_postgres_storage(cfg)
    path.write_text("invalid-secret", encoding="utf-8")
    with pytest.raises(ValueError) as failure:
        make_postgres_storage({"dsn_file": str(path)})
    assert "invalid-secret" not in str(failure.value)


def test_dsn_file_works_without_environment(postgres, tmp_path, monkeypatch):
    path = tmp_path / "journal.dsn"
    path.write_text(os.environ[_KEY], encoding="utf-8")
    monkeypatch.delenv(_KEY)
    with closing(make_postgres_storage({"dsn_file": str(path), "schema": config()["schema"]})) as store:
        assert store.write_batch_sync([{"journal": "verdict"}], 2) == 1


@pytest.mark.parametrize("declared", [False, True])
def test_missing_postgres_does_not_confirm_through_default_sqlite(tmp_path, monkeypatch, declared):
    from Services.journal.wiring import make_journal_sink

    monkeypatch.delenv(_KEY, raising=False)
    cfg = {
        "default_storage": "main",
        "storages": {
            "main": {
                "factory": "Services.documents.wiring:make_journal_storage",
                "config": {"db_path": str(tmp_path / "main.db")},
            },
            "verdict_pg": {"factory": "Services.documents.wiring:make_postgres_storage", "config": config()},
        },
        "journals": {
            "audit": {"storage": "main", "delivery": "sync"},
            "verdict": {"storage": "verdict_pg", "delivery": "sync", "protected": True},
        },
    }
    if not declared:
        del cfg["storages"]["verdict_pg"]
    with closing(make_journal_sink(cfg)) as journal:
        assert journal.can_confirm("audit")
        assert not journal.can_confirm("verdict")
        assert not journal.append_confirmed({"journal": "verdict", "summary": "must fail"})


def test_concurrent_commits_replay_and_retention(postgres):
    cfg = config()
    with ExitStack() as stack:
        stores = [stack.enter_context(closing(make_postgres_storage(cfg))) for _ in range(4)]

        def publish(i):
            row = {"journal": "verdict", "boot": "epoch", "process": f"p{i}", "seq": 1, "summary": "проба"}
            store = stores[i]
            assert store.write_batch_sync([row], 2) == 1
            assert store.write_batch_sync([row], 2) == 1
            with pytest.raises(RuntimeError):
                store.write_batch_sync([dict(row, summary="conflict")], 2)
            with pytest.raises(RuntimeError):
                store.write_batch_sync([{"journal": "legacy"}, dict(row, summary="conflict")], 2)

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(publish, range(4)))
        store = stores[0]
        assert [row["pos"] for row in store.read({"journal": "verdict"})["records"]] == [1, 2, 3, 4]
        assert store.advance_age_clock(10, 11, 12) == 10
        assert stores[1].advance_age_clock(5, 6, 7) == 10
        assert store.age_clock() == {"age": 10, "wall": 11, "mono": 12}
        assert store.claim_pass("r", 100, lambda: 5)
        assert not stores[2].claim_pass("r", 100, lambda: 6)
        assert store.purge_aged("verdict", before_age=11, keep_last=None) == 4


def test_mixed_numeric_filter_lists(postgres):
    with closing(make_postgres_storage(config())) as store:
        seq = 2**60 + 1
        store.write_batch([{"journal": "verdict", "ts": 2.5, "seq": seq}])
        for field, values, n in (("ts", [1, 2.5], 1), ("seq", [1.5, seq], 1), ("seq", [1.5, seq - 1, float("inf")], 0)):
            assert len(store.read({"journal": "verdict", "where": {field: values}})["records"]) == n


def test_reopen_during_inserts(postgres):
    cfg = config()
    with closing(make_postgres_storage(cfg)) as writer, ThreadPoolExecutor(2) as pool:

        def append():
            for n in range(50):
                writer.write_batch_sync([{"journal": "verdict", "summary": str(n)}], 3)

        pending = pool.submit(append)
        for _ in range(5):
            with closing(make_postgres_storage(cfg)) as reader:
                assert reader.read({"journal": "verdict"})["records"] is not None
        pending.result()
        assert len(writer.read({"journal": "verdict", "limit": 50})["records"]) == 50


@pytest.mark.parametrize("hazard", ["unlogged", "trigger"])
def test_unsafe_schema_cannot_confirm(postgres, hazard):
    import psycopg
    from psycopg import sql

    cfg = config()
    schema = sql.Identifier(cfg["schema"])
    with closing(make_postgres_storage(cfg)) as store:
        with psycopg.connect(os.environ[_KEY], autocommit=True) as db:
            db.execute(sql.SQL("SET search_path = {}").format(schema))
            if hazard == "unlogged":
                db.execute("ALTER TABLE documents SET UNLOGGED")
            else:
                db.execute("CREATE FUNCTION skip() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RETURN NULL; END$$")
                db.execute("CREATE TRIGGER skip BEFORE INSERT ON documents FOR EACH ROW EXECUTE FUNCTION skip()")
            with pytest.raises(RuntimeError):
                store.write_batch_sync([{"journal": "verdict"}], 2)
            assert db.execute("SELECT value FROM journal_meta WHERE key='pos'").fetchone() == ("0",)
        with pytest.raises(RuntimeError):
            make_postgres_storage(cfg)


@pytest.mark.parametrize("after_commit", [False, True])
def test_interrupted_commit_never_confirms_and_exact_retry_is_safe(postgres, monkeypatch, after_commit):
    row = {"journal": "verdict", "boot": "boot", "process": "line", "seq": 7, "summary": "reject"}
    with closing(make_postgres_storage(config())) as store:
        original = store._adapter.connection

        @contextmanager
        def interrupted():
            with original() as connection:
                yield connection
                if not after_commit:
                    # The INSERT and position change are still uncommitted.
                    connection.connection.driver_connection.close()
            if after_commit:
                # The database committed but the caller never received an answer.
                raise ConnectionError("lost commit response")

        with monkeypatch.context() as patch:
            patch.setattr(store._adapter, "connection", interrupted)
            with pytest.raises(RuntimeError):
                store.write_batch_sync([row], 2)
        assert len(store.read({"journal": "verdict"})["records"]) == int(after_commit)
        assert store.write_batch_sync([row], 2) == 1
        assert [r["pos"] for r in store.read({"journal": "verdict"})["records"]] == [1]


def test_changed_epoch_and_incomplete_restore(postgres):
    import psycopg
    from psycopg import sql

    cfg = config()
    with closing(make_postgres_storage(cfg)) as store, psycopg.connect(os.environ[_KEY], autocommit=True) as db:
        db.execute(sql.SQL("SET search_path = {}").format(sql.Identifier(cfg["schema"])))
        db.execute("UPDATE journal_meta SET value='new' WHERE key='epoch'")
        with pytest.raises(RuntimeError):
            store.write_batch_sync([{"journal": "verdict"}], 2)
        assert db.execute("SELECT count(*) FROM documents").fetchone() == (0,)
        db.execute("DELETE FROM journal_meta WHERE key='pos'")
        with pytest.raises(RuntimeError):
            make_postgres_storage(cfg)
