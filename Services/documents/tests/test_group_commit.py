"""Exercise the actual SQLite schema on private temporary files."""

import multiprocessing
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager

import pytest

from Services.documents import group_commit
from Services.documents.wiring import make_grouped_storage
from Services.journal.wiring import make_journal_sink


def record(i=1):
    return {"journal": "verdict", "process": "inspector", "boot": "boot", "seq": i, "data": {"seq": i}}


def _client_process(channel):
    with closing(channel):
        group_commit.GroupClient(channel).write([record()], time.monotonic() + 15)


def test_killed_client_after_commit_can_replay_exact_envelope(tmp_path):
    """Crash our isolated client while the PM holds the response to a committed transaction."""
    # As in production, own the sockets (and multiprocessing's resource
    # sharer thread on Windows) inside a separate manager process.
    manager = multiprocessing.get_context("spawn").Process(target=_crash_scenario, args=(tmp_path,))
    manager.start()
    manager.join(30)
    if manager.is_alive():
        manager.terminate()
        manager.join(5)
        pytest.fail("manager failed to close after client death")
    assert manager.exitcode == 0


def _crash_scenario(tmp_path):
    path = tmp_path / "main.db"
    with closing(make_grouped_storage({"db_path": str(path)})) as owner:
        connect = owner.start_writer()
        committed, release = threading.Event(), threading.Event()
        original = owner._writer.commit

        def delayed_ack(conn, records, deadline):
            count = original(conn, records, deadline)
            committed.set()
            release.wait(10)
            return count

        owner._writer.commit = delayed_ack
        client = connect()
        child = multiprocessing.get_context("spawn").Process(target=_client_process, args=(client,))
        child.start()
        client.close()
        try:
            assert committed.wait(12)
            assert child.is_alive()
        finally:
            if child.is_alive():
                child.terminate()
            child.join(5)
            release.set()
        assert child.exitcode != 0 and not child.is_alive()
        assert owner.write_batch_sync([record()], 2) == 1
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT pos, seq FROM documents").fetchall() == [(1, 1)]


@contextmanager
def pair(path):
    cfg = {"db_path": str(path)}
    with closing(make_grouped_storage(cfg)) as owner, closing(make_grouped_storage(cfg)) as child:
        connect = owner.start_writer()
        child.bind_writer(connect())
        yield owner, child


def test_replay_after_restart_and_conflicting_reuse(tmp_path):
    path = tmp_path / "main.db"
    with pair(path) as (_, child):
        assert child.write_batch_sync([record()], 1) == 1
    with pair(path) as (_, child):
        assert child.write_batch_sync([record(), record(2)], 1) == 2
        with pytest.raises(RuntimeError, match="refused"):
            child.write_batch_sync([record(3), dict(record(), summary="different")], 1)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT pos,seq FROM documents ORDER BY pos").fetchall() == [(1, 1), (2, 2)]


def test_two_process_channels_share_commit_and_ack_after_return(tmp_path, monkeypatch):
    path = tmp_path / "main.db"
    monkeypatch.setattr(group_commit, "_WINDOW", 0.1)
    with pair(path) as (owner, child), ThreadPoolExecutor(2) as pool:
        commit = owner._writer.commit
        done, release = threading.Event(), threading.Event()

        def pause(conn, records, deadline):
            count = commit(conn, records, deadline)
            assert count == 2
            done.set()
            assert release.wait(2)
            return count

        owner._writer.commit = pause
        first = pool.submit(child.write_batch_sync, [record()], 3)
        second = pool.submit(owner.write_batch_sync, [record(2)], 3)
        try:
            assert done.wait(2)
            with closing(sqlite3.connect(path)) as db:
                assert db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 2
            assert not first.done() and not second.done()
        finally:
            release.set()
        assert first.result() == second.result() == 1


def test_real_lock_expires_no_late_ack(tmp_path):
    path = tmp_path / "main.db"
    with pair(path) as (owner, child), closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        start = time.monotonic()
        with pytest.raises((OSError, RuntimeError)):
            child.write_batch_sync([record()], 0.05)
        assert time.monotonic() - start < 0.5
        time.sleep(0.08)
        db.rollback()
        assert owner.write_batch_sync([record(2)], 1) == 1
        assert db.execute("SELECT seq FROM documents").fetchall() == [(2,)]


def test_size_timeout_broken_channel_and_no_fallback(tmp_path):
    path = tmp_path / "main.db"
    with pair(path) as (owner, child):
        with pytest.raises(ValueError):
            child.write_batch_sync([dict(record(), summary="я" * 32768)], 1)
        with pytest.raises(TimeoutError):
            child.write_batch_sync([record()], 0)
        owner.close()
        with pytest.raises(OSError):
            child.write_batch_sync([record()], 1)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0


def test_late_commit_disconnects_client(tmp_path):
    with pair(tmp_path / "main.db") as (owner, child):
        release = threading.Event()

        def stalled(conn, records, deadline):
            release.wait(1)
            return len(records)

        owner._writer.commit = stalled
        try:
            with pytest.raises(TimeoutError):
                child.write_batch_sync([record()], 0.03)
        finally:
            release.set()
        with pytest.raises(OSError):
            child.write_batch_sync([record(2)], 1)


@pytest.mark.parametrize("delivery", ["sync", "queued"])
def test_confirmation_requires_declared_sync_journal(tmp_path, delivery):
    path = tmp_path / "main.db"
    config = {
        "storages": {
            "main": {"factory": "Services.documents.wiring:make_grouped_storage", "config": {"db_path": str(path)}}
        },
        "default_storage": "main",
        "journals": {"verdict": {"delivery": delivery, "storage": "main"}},
    }
    with closing(make_journal_sink(config)) as pm, closing(make_journal_sink(config)) as child:
        child.bind_process("inspector")
        assert not child.can_confirm("verdict")
        child.bind_document_writers(pm.start_document_writers()())
        assert not child.append_confirmed({"kind": "absent"})
        assert not child.append_confirmed({"kind": "verdict", "trace_id": "x" * 9000, "inspection_key": ["a", "b", 1]})
        assert child.append_confirmed({"kind": "verdict", "summary": "reject"}) is (delivery == "sync")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == int(delivery == "sync")


def test_in_memory_sync_is_not_durable():
    with closing(
        make_journal_sink(
            {
                "default_storage": "main",
                "storages": {"main": {"factory": "Services.journal.memory_storage:make", "config": {}}},
                "journals": {"verdict": {"delivery": "sync", "storage": "main"}},
            }
        )
    ) as journal:
        assert journal.append({"kind": "verdict"})
        assert not journal.append_confirmed({"kind": "verdict"})


def test_sqlite_full_rolls_back_both_position_and_document(tmp_path):
    path = tmp_path / "main.db"
    with pair(path) as (owner, child):
        commit = owner._writer.commit
        failures = []

        def at_quota(conn, records, deadline):
            pages = conn.exec_driver_sql("PRAGMA page_count").scalar_one()
            conn.exec_driver_sql(f"PRAGMA max_page_count={pages}").close()
            try:
                return commit(conn, records, deadline)
            except Exception as exc:
                failures.append(exc.orig.sqlite_errorcode)
                raise

        owner._writer.commit = at_quota
        with pytest.raises(RuntimeError, match="refused"):
            child.write_batch_sync([dict(record(), data={"large": "x" * 50000})], 1)
        assert failures == [sqlite3.SQLITE_FULL]
    with pair(path) as (_, child):
        assert child.write_batch_sync([record(2)], 1) == 1
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT pos, seq FROM documents").fetchall() == [(1, 2)]


def test_public_buffer_connects_to_journal_without_camera_plugin(tmp_path):
    from multiprocess_framework.modules.channel_routing_module import ConfirmedBuffer

    path = tmp_path / "main.db"
    cfg = {
        "default_storage": "main",
        "storages": {
            "main": {"factory": "Services.documents.wiring:make_journal_storage", "config": {"db_path": str(path)}}
        },
        "journals": {"audit": {"delivery": "sync", "storage": "main"}},
    }
    with closing(make_journal_sink(cfg)) as journal:
        journal.bind_process("test")
        buf = ConfirmedBuffer(journal.append_confirmed)
        assert buf.submit("ticket", {"kind": "audit", "summary": "example"})
        assert buf.flush() and buf.close()
        assert journal.append({"kind": "audit", "summary": "still usable"})
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT summary FROM documents ORDER BY pos").fetchall() == [("example",), ("still usable",)]
