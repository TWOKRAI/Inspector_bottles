"""Опасности хранилища в памяти (задача 1.2, тесты автора GREEN).

Порядок и курсор под одновременной записью и уборкой, отдельность политики, края поправки 39
(``contract-v1.md`` плана ``plans/2026-11-27_journal-unified-service``). Ожидания — литералы.
Вызовы, которые могут повиснуть, идут в потоке-демоне со сроком.
"""

from __future__ import annotations

import copy
import json
import threading

import pytest

from Services.journal import make_journal_sink, memory_storage
from Services.journal.interfaces import ENVELOPE_V1_FIELDS
from Services.journal.memory_storage import make

_DEADLINE_S = 10.0


def _envelope(summary: str, /, **fields) -> dict:
    record = copy.deepcopy(ENVELOPE_V1_FIELDS)
    record.update(v=1, journal="j", ts=100.0, process="p1", source="p1", boot="b1", event="e", summary=summary)
    record.update(fields)
    return record


def _labels(page: dict) -> list[str]:
    return [record["summary"] for record in page["records"]]


def _ok(storage, **query) -> dict:
    page = storage.read({"journal": "j", **query})
    assert page["error"] is None, page["error"]
    return page


def _code(storage, **query) -> str | None:
    page = storage.read({"journal": "j", **query})
    if page["error"] is None:
        return None
    assert page["records"] == []
    assert page["lost"] is False
    return page["error"]["code"]


def _run_threads(targets: list) -> list[BaseException]:
    """Запустить цели в потоках-демонах, дождаться со сроком; вернуть исключения потоков."""
    errors: list[BaseException] = []

    def guarded(target):
        try:
            target()
        except BaseException as exc:  # noqa: BLE001 — исключение потока возвращается тесту
            errors.append(exc)

    threads = [threading.Thread(target=guarded, args=(t,), daemon=True) for t in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(_DEADLINE_S)
        assert not thread.is_alive(), "поток не завершился за срок: взаимная блокировка?"
    return errors


@pytest.fixture
def storage():
    made = make({})
    yield made
    made.close()


# -- одновременность -------------------------------------------------------


def test_reader_by_pos_cursor_sees_every_write_once_during_concurrent_writers(storage):
    writers, batches, per_batch = 4, 50, 5
    seen: list[int] = []
    done = threading.Event()

    def writer(index: int):
        def run():
            for b in range(batches):
                batch = [_envelope(f"w{index}-{b}-{i}") for i in range(per_batch)]
                assert storage.write_batch(batch) == per_batch

        return run

    def reader():
        after = ""
        while True:
            finished = done.is_set()
            page = _ok(storage, after=after, limit=7)
            seen.extend(record["pos"] for record in page["records"])
            after = page["next"]
            if finished and not page["has_more"]:
                return

    writer_threads = [writer(i) for i in range(writers)]
    errors: list[BaseException] = []
    reader_thread = threading.Thread(target=lambda: _guard(reader, errors), daemon=True)
    reader_thread.start()
    errors += _run_threads(writer_threads)
    done.set()
    reader_thread.join(_DEADLINE_S)
    assert not reader_thread.is_alive()
    assert errors == []
    assert len(seen) == 1000
    assert seen == sorted(seen)
    assert len(set(seen)) == 1000


def _guard(target, errors: list) -> None:
    try:
        target()
    except BaseException as exc:  # noqa: BLE001
        errors.append(exc)


def test_concurrent_read_write_purge_never_duplicates_or_raises(storage):
    rounds = 200
    pages: list[list[int]] = []

    def writer():
        for i in range(rounds):
            storage.write_batch([_envelope(f"a{i}"), _envelope(f"o{i}", journal="other")])

    def purger():
        for _ in range(rounds):
            storage.purge("j", keep_last=20)
            storage.purge("other", keep_last=0)

    def reader():
        for _ in range(rounds):
            for order in ([["pos", "desc"]], [["ts", "asc"], ["summary", "desc"]]):
                after = ""
                chain: list[int] = []
                for _ in range(50):
                    page = _ok(storage, order=order, after=after, limit=9)
                    chain.extend(record["pos"] for record in page["records"])
                    if not page["has_more"]:
                        break
                    after = page["next"]
                pages.append(chain)

    assert _run_threads([writer, purger, reader]) == []
    for chain in pages:
        assert len(chain) == len(set(chain)), "запись встретилась дважды в одной цепочке страниц"
    # После всех потоков: последние 20 записей "j" (a180…a199) по pos, "other" пуст.
    storage.purge("j", keep_last=20)
    storage.purge("other", keep_last=0)
    final = _ok(storage, limit=1000)
    assert _labels(final) == [f"a{i}" for i in range(180, 200)]
    assert _ok(storage, limit=1000, order=[["pos", "asc"]])["records"] == final["records"]
    assert storage.read({"journal": "other"})["records"] == []


def test_concurrent_set_policy_and_policy_see_whole_policies(storage):
    policies = [{"rev": f"r{i}", "journals": {"j": {"retention_sec": float(i), "cap_rows": i}}} for i in range(20)]
    allowed = {json.dumps(policy, sort_keys=True) for policy in policies} | {"{}"}
    snapshots: list[str] = []

    def setter():
        for _ in range(50):
            for policy in policies:
                storage.set_policy(policy)

    def getter():
        for _ in range(1000):
            got = storage.policy()
            snapshots.append(json.dumps(got, sort_keys=True))
            got["journals"] = "испорчено читателем"  # своя копия: хранилище не видит

    assert _run_threads([setter, getter, getter]) == []
    assert len(snapshots) == 2000
    assert set(snapshots) <= allowed  # ни одной смеси двух политик
    assert storage.policy() == policies[-1]


# -- порядок и курсор -------------------------------------------------------


def test_ts_cursor_of_purged_record_resumes_strictly_after_its_key(storage):
    for label, ts in (("a", 10.0), ("b", 20.0), ("c", 20.0), ("d", 30.0)):
        storage.write_batch([_envelope(label, ts=ts)])
    after_b = next(r["cursor"] for r in _ok(storage, order=[["ts", "asc"]])["records"] if r["summary"] == "b")
    assert storage.purge("j", older_than_ts=25.0) == 3
    storage.write_batch([_envelope("e", ts=20.0)])  # тот же ts, большая pos — после курсора b
    page = _ok(storage, order=[["ts", "asc"]], after=after_b)
    assert (_labels(page), page["lost"]) == (["e", "d"], False)


def test_desc_order_where_before_limit_and_has_more_exact(storage):
    for i, subject in enumerate("xyxyxyx"):
        storage.write_batch([_envelope(f"r{i}", subject=subject)])
    first = _ok(storage, where={"subject": "x"}, order=[["pos", "desc"]], limit=2)
    assert (_labels(first), first["has_more"]) == (["r6", "r4"], True)
    second = _ok(storage, where={"subject": "x"}, order=[["pos", "desc"]], limit=2, after=first["next"])
    assert (_labels(second), second["has_more"]) == (["r2", "r0"], False)


def test_record_key_is_not_shared_between_readers_of_different_orders(storage):
    storage.write_batch([_envelope("a", ts=1.0), _envelope("b", ts=2.0)])
    by_pos = _ok(storage)["records"][0]
    by_ts = _ok(storage, order=[["ts", "desc"]])["records"][-1]
    assert by_pos["summary"] == by_ts["summary"] == "a"
    assert by_pos["cursor"] != by_ts["cursor"]


# -- края поправки 39 --------------------------------------------------------


def test_numeric_fields_accept_int_and_float(storage):
    storage.write_batch([_envelope("a", ts=100.0, level_no=13), _envelope("b", ts=50.0, level_no=9)])
    assert _labels(_ok(storage, where={"ts": 100})) == ["a"]
    assert _labels(_ok(storage, where={"level_no": 13.0})) == ["a"]
    assert _labels(_ok(storage, where={"level_no": [9.0]})) == ["b"]
    assert _labels(_ok(storage, since=60, until=100)) == ["a"]


@pytest.mark.parametrize(
    "where",
    [
        {"ts": float("nan")},
        {"level_no": None},
        {"subject": None},
        {"author_verified": None},
        {"level_no": [13, None]},
        {"level_no": {"gte": float("nan")}},
        {"level_no": {"gte": None}},
        {"author_verified": {"gte": True}},
        {"author_verified": 1},
        {"subject": ("x",)},
    ],
    ids=[
        "nan",
        "none_num",
        "none_str",
        "none_bool",
        "none_in_list",
        "nan_op",
        "none_op",
        "bool_op",
        "int_for_bool",
        "tuple",
    ],
)
def test_where_bad_types_are_bad_query(storage, where):
    storage.write_batch([_envelope("a")])
    assert _code(storage, where=where) == "bad_query"


def test_bool_membership_and_string_order_ops_by_code_points(storage):
    for label, subject, verified in (("p", "ё", True), ("q", "a", False), ("r", "я", True), ("s", "Z", False)):
        storage.write_batch([_envelope(label, subject=subject, author_verified=verified)])
    assert _labels(_ok(storage, where={"author_verified": [True]})) == ["p", "r"]
    assert _labels(_ok(storage, where={"subject": {"gte": "a"}})) == ["p", "q", "r"]
    assert _labels(_ok(storage, where={"subject": {"gt": "я"}})) == ["p"]


@pytest.mark.parametrize("bad", [float("nan"), True])
def test_since_nan_or_bool_is_bad_query(storage, bad):
    assert _code(storage, since=bad) == "bad_query"


def test_since_and_until_none_are_absent_keys(storage):
    storage.write_batch([_envelope("a", ts=1.0), _envelope("b", ts=2.0)])
    assert _labels(_ok(storage, since=None, until=None)) == ["a", "b"]
    assert _labels(_ok(storage, since=None, until=1.0)) == ["a"]


@pytest.mark.parametrize("query", [{"order": None}, {"where": None}], ids=["order_none", "where_none"])
def test_order_or_where_none_is_bad_query(storage, query):
    assert _code(storage, **query) == "bad_query"


def test_foreign_epoch_cursor_wins_over_its_form(storage):
    previous = make({})
    previous.write_batch([_envelope("old")])
    foreign = _ok(previous, order=[["ts", "asc"]])["next"]  # key длины 1
    previous.close()
    storage.write_batch([_envelope("a", subject="s"), _envelope("b", subject="t")])
    page = _ok(storage, order=[["ts", "asc"], ["subject", "desc"]], after=foreign)  # здесь нужен key длины 2
    assert (page["lost"], _labels(page)) == (True, ["b", "a"])


def test_error_page_lost_is_false_even_for_purged_cursor(storage):
    for label in "abc":
        storage.write_batch([_envelope(label)])
    after = _ok(storage, limit=1)["next"]
    storage.purge("j", keep_last=0)
    assert _ok(storage, after=after)["lost"] is True
    bad = storage.read({"journal": "j", "after": after, "limit": 0})
    assert (bad["error"]["code"], bad["lost"], bad["next"]) == ("bad_query", False, after)


def test_extra_key_prefix_repeats_until_free(storage):
    record = {**_envelope("a", data={"k": 1, "extra.k": 2}), "k": 3}
    storage.write_batch([record])
    assert _ok(storage)["records"][0]["data"] == {"k": 1, "extra.k": 2, "extra.extra.k": 3}
    assert record["data"] == {"k": 1, "extra.k": 2}  # пачку писателя хранилище не меняет


def test_extra_key_not_json_rejects_whole_batch(storage):
    with pytest.raises((TypeError, ValueError)):
        storage.write_batch([_envelope("good"), {**_envelope("bad"), "blob": object()}])
    assert _ok(storage)["records"] == []


def test_policy_is_stored_as_json_round_trip(storage):
    storage.set_policy({"rev": "r1", "journals": {"j": {"retention_sec": 1.0, "cap_rows": 2}}, 7: ("a", "b")})
    assert storage.policy() == {"rev": "r1", "journals": {"j": {"retention_sec": 1.0, "cap_rows": 2}}, "7": ["a", "b"]}


@pytest.mark.parametrize(
    "broken",
    [{"rev": "r2", "journals": {"j": {"retention_sec": float("nan"), "cap_rows": 1}}}, ["rev", "r2"]],
    ids=["nan", "not_dict"],
)
def test_bad_policy_raises_and_keeps_previous(storage, broken):
    previous = {"rev": "r1", "journals": {}}
    storage.set_policy(previous)
    with pytest.raises((TypeError, ValueError)):
        storage.set_policy(broken)
    assert storage.policy() == {"rev": "r1", "journals": {}}


def test_policy_given_dict_is_not_kept_by_reference(storage):
    given = {"rev": "r1", "journals": {"j": {"retention_sec": None, "cap_rows": 5}}}
    storage.set_policy(given)
    given["journals"]["j"]["cap_rows"] = 99
    given["rev"] = "changed"
    assert json.dumps(storage.policy(), sort_keys=True) == (
        '{"journals": {"j": {"cap_rows": 5, "retention_sec": null}}, "rev": "r1"}'
    )


# -- ревью 1 задачи 1.2 (F1–F4, F6) -----------------------------------------

_PAIR = "\ud83d" + "\ude00"  # два отдельных суррогата: ensure_ascii склеил бы их в один символ


def _chain(read, query: dict, pages: int = 10) -> list:
    """Все страницы по ``next``; потолок страниц — зацикленный курсор не вешает тест."""
    out: list = []
    for _ in range(pages):
        page = read(query)
        assert page["error"] is None, page["error"]
        out.extend(page["records"])
        if not page["has_more"]:
            return out
        query = {**query, "after": page["next"]}
    pytest.fail(f"страницы не кончаются: {[r['seq'] for r in out]}")


@pytest.mark.parametrize("direction", ["desc", "asc"])
def test_f1_cursor_keeps_separate_surrogates_storage(storage, direction):
    for seq, subject in ((1, "a"), (2, _PAIR), (3, "")):
        storage.write_batch([_envelope(f"s{seq}", seq=seq, subject=subject)])
    records = _chain(storage.read, {"journal": "j", "order": [["subject", direction]], "limit": 1})
    expected = [2, 1, 3] if direction == "desc" else [3, 1, 2]
    assert [r["seq"] for r in records] == expected


def test_f1_cursor_keeps_separate_surrogates_journal():
    """Через ``record`` суррогаты теперь ``?``: тест держит курсор для строк, уже лежащих в хранилище."""
    journal = make_journal_sink(
        {
            "default_storage": "s",
            "storages": {"s": {"factory": "Services.journal.memory_storage:make", "config": {}}},
            "journals": {"j": {}},
        }
    )
    try:
        for seq, subject in enumerate(("a", _PAIR, ""), start=1):
            journal._storages["s"].write_batch([_envelope(f"s{seq}", seq=seq, subject=subject)])
        records = _chain(journal.read, {"journal": "j", "order": [["subject", "desc"]], "limit": 1})
        assert [r["seq"] for r in records] == [2, 1, 3]
        assert records[0]["subject"] == _PAIR
    finally:
        journal.close(timeout=1)


def test_f2_writer_to_other_journal_does_not_wait_for_filtering(storage, monkeypatch):
    storage.write_batch([_envelope(f"r{i}") for i in range(5)])
    entered, release = threading.Event(), threading.Event()
    real = memory_storage._matches

    def slow_matches(row, plan):
        if not entered.is_set():
            entered.set()
            release.wait(5.0)
        return real(row, plan)

    monkeypatch.setattr(memory_storage, "_matches", slow_matches)
    reader = threading.Thread(target=lambda: storage.read({"journal": "j", "where": {"subject": ""}}), daemon=True)
    reader.start()
    try:
        assert entered.wait(5.0), "чтение не дошло до отбора"
        writer = threading.Thread(target=lambda: storage.write_batch([_envelope("x", journal="other")]), daemon=True)
        writer.start()
        writer.join(2.0)
        assert not writer.is_alive(), "запись в другой журнал ждёт отбора чужого чтения"
    finally:
        release.set()
        reader.join(_DEADLINE_S)
    assert not reader.is_alive()


def test_f2_large_membership_list_is_not_quadratic(storage):
    storage.write_batch([_envelope(f"r{i}", seq=i) for i in range(20000)])
    box: dict = {}
    values = list(range(100000, 160000)) + [7, 19999]
    reader = threading.Thread(
        target=lambda: box.update(page=storage.read({"journal": "j", "where": {"seq": values}})), daemon=True
    )
    reader.start()
    reader.join(3.0)
    assert not reader.is_alive(), "вхождение в список из 60002 значений по 20000 записям дольше 3 с"
    assert [r["seq"] for r in box["page"]["records"]] == [7, 19999]


@pytest.mark.parametrize(
    "field, value",
    [
        ("ts", float("nan")),
        ("ts", float("inf")),
        ("dur_ms", float("-inf")),
        ("ts", "100"),
        ("ts", True),
        ("level_no", 10**400),
        ("level_no", True),
        ("seq", None),
        ("subject", 5),
        ("subject", None),
        ("author_verified", 1),
        ("author_verified", "true"),
    ],
    ids=[
        "ts_nan",
        "ts_inf",
        "dur_ms_minus_inf",
        "ts_str",
        "ts_bool",
        "level_no_huge",
        "level_no_bool",
        "seq_none",
        "subject_int",
        "subject_none",
        "verified_int",
        "verified_str",
    ],
)
def test_f3_wrong_typed_envelope_field_rejects_whole_batch(storage, field, value):
    with pytest.raises((TypeError, ValueError)):
        storage.write_batch([_envelope("good"), _envelope("bad", **{field: value})])
    assert _ok(storage)["records"] == []


def test_f3_numeric_fields_take_int_and_large_finite(storage):
    storage.write_batch([_envelope("a", ts=5, level_no=10**300, dur_ms=1, seq=2.0)])
    (record,) = _ok(storage)["records"]
    assert (record["ts"], record["level_no"], record["dur_ms"], record["seq"]) == (5, 10**300, 1, 2.0)


@pytest.mark.parametrize(
    "query",
    [
        {"k" * 1000: 1},
        {f"{i:03d}" + "k" * 1000: 1 for i in range(100)},
        {"where": {"f" * 1000: 1}},
        {"where": {"subject": {"o" * 1000: 1}}},
        {"order": [["o" * 1000, "asc"]]},
        {"where": {"subject": {}}, "x": 1},
    ],
    ids=["unknown_key", "many_unknown_keys", "where_field", "where_op", "order_field", "mixed"],
)
def test_f4_detail_cuts_echoed_names(storage, query):
    page = storage.read({"journal": "j", **query})
    detail = page["error"]["detail"]
    assert len(detail) <= 1000, len(detail)
    for letter in "kfo":
        assert letter * 65 not in detail


def test_f6_reader_sees_none_or_all_of_a_batch_in_flight(storage):
    entered, release = threading.Event(), threading.Event()

    class _SlowRows(dict):
        calls = 0

        def setdefault(self, key, default=None):
            _SlowRows.calls += 1
            if _SlowRows.calls == 2:  # вторая запись пачки из трёх
                entered.set()
                release.wait(5.0)
            return super().setdefault(key, default)

    storage._rows = _SlowRows()
    box: dict = {}
    writer = threading.Thread(
        target=lambda: storage.write_batch([_envelope("a"), _envelope("b"), _envelope("c")]), daemon=True
    )
    writer.start()
    try:
        assert entered.wait(5.0), "запись не дошла до второй записи пачки"
        reader = threading.Thread(target=lambda: box.update(page=storage.read({"journal": "j"})), daemon=True)
        reader.start()
        reader.join(0.3)
    finally:
        release.set()
    writer.join(_DEADLINE_S)
    reader.join(_DEADLINE_S)
    assert not writer.is_alive() and not reader.is_alive()
    assert len(box["page"]["records"]) in (0, 3), _labels(box["page"])


# -- ревью 2 задачи 1.2 -------------------------------------------------------


def test_r2_reader_sorts_its_snapshot_not_a_batch_written_meanwhile(storage, monkeypatch):
    storage.write_batch([_envelope(f"r{i}", ts=float(i)) for i in range(5)])
    reader_in, reader_go, writer_in, writer_go = (threading.Event() for _ in range(4))
    real = memory_storage._matches

    def slow_matches(row, plan):
        if not reader_in.is_set():
            reader_in.set()
            reader_go.wait(5.0)
        return real(row, plan)

    class _SlowRows(dict):
        calls = 0

        def setdefault(self, key, default=None):
            _SlowRows.calls += 1
            if _SlowRows.calls == 2:  # первая запись пачки уже в списке, вторая ждёт
                writer_in.set()
                writer_go.wait(5.0)
            return super().setdefault(key, default)

    monkeypatch.setattr(memory_storage, "_matches", slow_matches)
    storage._rows = _SlowRows(storage._rows)
    box: dict = {}
    reader = threading.Thread(
        target=lambda: box.update(page=storage.read({"journal": "j", "order": [["ts", "asc"]]})), daemon=True
    )
    writer = threading.Thread(
        target=lambda: storage.write_batch([_envelope(f"w{i}", ts=10.0 + i) for i in range(3)]), daemon=True
    )
    try:
        reader.start()
        assert reader_in.wait(5.0), "чтение не дошло до отбора"
        writer.start()
        assert writer_in.wait(5.0), "запись не дошла до второй записи пачки"
        reader_go.set()
        reader.join(_DEADLINE_S)
    finally:
        reader_go.set()
        writer_go.set()
    writer.join(_DEADLINE_S)
    assert not reader.is_alive() and not writer.is_alive()
    assert _labels(box["page"]) == ["r0", "r1", "r2", "r3", "r4"]


class _UnhashableStr(str):
    __hash__ = None  # type: ignore[assignment]


def test_r2_unhashable_str_in_where_list_does_not_raise(storage):
    storage.write_batch([_envelope("a", event="e"), _envelope("b", event="x")])
    page = storage.read({"journal": "j", "where": {"event": [_UnhashableStr("e")]}})
    assert (page["error"], _labels(page)) == (None, ["a"])


def test_r2_unhashable_str_stored_value_does_not_break_membership(storage):
    storage.write_batch([_envelope("a", event=_UnhashableStr("e")), _envelope("b", event="x")])
    page = storage.read({"journal": "j", "where": {"event": ["e", "y"]}})
    assert (page["error"], _labels(page)) == (None, ["a"])
    assert type(page["records"][0]["event"]) is str  # читателю — обычная строка, не объект писателя
