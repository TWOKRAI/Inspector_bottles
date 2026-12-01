"""Общий набор приёмочных тестов хранилища журнала (задача 1.2, слепой RED).

Purpose: один набор свойств порта ``IJournalStorage`` для любого хранилища с записью (память, SQL).
Набор трогает только методы порта: ``write_batch``, ``read``, ``capabilities``, ``purge``,
``policy``, ``set_policy``, ``close``.

Подключение хранилища (свой файл ``test_<хранилище>_contract.py``)::

    pytest.register_assert_rewrite("Services.journal.tests.storage_contract")
    from Services.journal.tests.storage_contract import StorageContractSuite

    class TestMyStorage(StorageContractSuite):
        def make_storage(self):
            return make_my_storage()  # каждый вызов — новое пустое хранилище

Источники ожиданий: ``contract-v1.md`` плана ``plans/2026-11-27_journal-unified-service`` — разделы
«Чтение», «Хранилище в памяти», «Порядок и тождество», «Копия data», «Политика хранилища через порт»,
«Дополнения поправки 35» (новее всех). Ожидаемые значения — литералы. ``pos`` набор считает
сравнимой через ``>`` внутри одного хранилища (память, SQL); курсоры не разбирает.
"""

from __future__ import annotations

import copy

import pytest

from Services.journal.interfaces import ENVELOPE_V1_FIELDS, IJournalStorage

__all__ = ["StorageContractSuite"]

_POS_ASC = [["pos", "asc"]]
_POS_DESC = [["pos", "desc"]]
_TS_ASC = [["ts", "asc"]]

# Все 27 полей конверта кроме ``data`` (поправка 19) — это ``filter``; ``sort`` — они же и ``pos``.
_FILTER_FIELDS = [
    "v",
    "journal",
    "ts",
    "process",
    "source",
    "boot",
    "seq",
    "event",
    "level",
    "level_no",
    "repeats",
    "node",
    "summary",
    "origin",
    "author",
    "author_check",
    "author_verified",
    "subject",
    "subject_kind",
    "op",
    "job_id",
    "ref_seq",
    "outcome",
    "reason_code",
    "reason",
    "dur_ms",
    "group",
]
_SORT_FIELDS = [*_FILTER_FIELDS, "pos"]


def _envelope(summary: str, /, **fields) -> dict:
    """Полный конверт v1; ``summary`` — метка записи в проверках."""
    record = copy.deepcopy(ENVELOPE_V1_FIELDS)
    record.update(v=1, journal="j", ts=100.0, process="p1", source="p1", boot="b1", event="e", summary=summary)
    record.update(fields)
    return record


def _without(record: dict, *names: str) -> dict:
    return {key: value for key, value in record.items() if key not in names}


def _write(storage: IJournalStorage, *records: dict) -> None:
    assert storage.write_batch(list(records)) == len(records)


def _write_labels(storage: IJournalStorage, labels: str, **fields) -> None:
    """По одной записи на букву, одним вызовом ``write_batch`` на запись (порядок ``pos`` = порядок букв)."""
    for label in labels:
        _write(storage, _envelope(label, **fields))


def _read(storage: IJournalStorage, **query) -> dict:
    """Страница журнала ``j`` без ошибки."""
    page = storage.read({"journal": "j", **query})
    assert page["error"] is None, f"read {query} -> {page['error']}"
    return page


def _labels(page: dict) -> list[str]:
    return [record["summary"] for record in page["records"]]


def _pages(storage: IJournalStorage, **query) -> list[list[str]]:
    """Все страницы запроса по цепочке ``next``: список меток каждой страницы."""
    pages: list[list[str]] = []
    for _ in range(200):  # потолок: курсор, не двигающийся вперёд, не вешает тест
        page = _read(storage, **query)
        pages.append(_labels(page))
        if page["records"]:
            assert page["next"] == page["records"][-1]["cursor"]
        if not page["has_more"]:
            return pages
        assert page["records"], "has_more=True на странице без записей"
        query["after"] = page["next"]
    pytest.fail(f"страницы не кончаются: {pages[:5]}")


def _all(storage: IJournalStorage, **query) -> list[str]:
    return [label for page in _pages(storage, **query) for label in page]


def _cursor_of(storage: IJournalStorage, label: str, **query) -> str:
    for record in _read(storage, limit=1000, **query)["records"]:
        if record["summary"] == label:
            return record["cursor"]
    pytest.fail(f"записи {label!r} нет в чтении {query}")


def _sort_rows(*rows: tuple[str, dict]) -> list[dict]:
    """Записи сортировки: ``(метка, поля)``; значение ``None`` — поля в записи нет вовсе."""
    out = []
    for label, fields in rows:
        record = _envelope(label, **{k: v for k, v in fields.items() if v is not None})
        out.append(_without(record, *[k for k, v in fields.items() if v is None]))
    return out


# ``ts`` повторяются и идут не в порядке записи; у половины записей (b, d, f, h) ``subject`` пуст:
# у b, d, h поля нет вовсе, у f оно явно ``""``.
_TIES = _sort_rows(
    ("a", {"ts": 30.0, "subject": "b"}),
    ("b", {"ts": 10.0, "subject": None}),
    ("c", {"ts": 20.0, "subject": "A"}),
    ("d", {"ts": 10.0, "subject": None}),
    ("e", {"ts": 30.0, "subject": "a"}),
    ("f", {"ts": 20.0, "subject": ""}),
    ("g", {"ts": 10.0, "subject": "b"}),
    ("h", {"ts": 20.0, "subject": None}),
)
# Кодовые точки: Z (005A) < a (0061) < я (044F) < ё (0451).
_CODE_POINTS = _sort_rows(
    ("p", {"subject": "ё"}),
    ("q", {"subject": "a"}),
    ("r", {"subject": "я"}),
    ("s", {"subject": "Z"}),
)
# Умолчание ``repeats`` — 1 (не 0): запись без поля встаёт между 0 и 2.
_REPEATS_DEFAULT = _sort_rows(
    ("two", {"repeats": 2}),
    ("absent", {"repeats": None}),
    ("zero", {"repeats": 0}),
)

_SORT_CASES = {
    "ts_asc": (_TIES, [["ts", "asc"]], "b d g c f h a e"),
    "ts_desc": (_TIES, [["ts", "desc"]], "e a h f c g d b"),
    "subject_asc": (_TIES, [["subject", "asc"]], "b d f h c e a g"),
    "subject_desc": (_TIES, [["subject", "desc"]], "g a e c h f d b"),
    "subject_asc_ts_desc": (_TIES, [["subject", "asc"], ["ts", "desc"]], "f h b d c e a g"),
    "subject_desc_ts_asc": (_TIES, [["subject", "desc"], ["ts", "asc"]], "g a e c d b h f"),
    "pos_desc": (_TIES, [["pos", "desc"]], "h g f e d c b a"),
    "code_points": (_CODE_POINTS, [["subject", "asc"]], "s q r p"),
    "default_is_envelope_default": (_REPEATS_DEFAULT, [["repeats", "asc"]], "zero absent two"),
}

# (метка, subject, level_no, author_verified) в порядке записи.
_WHERE_ROWS = (
    ("r1", "y", 9, False),
    ("r2", "x", 13, False),
    ("r3", "y", 17, False),
    ("r4", "y", 9, False),
    ("r5", "x", 17, True),
    ("r6", "x", 9, False),
    ("r7", "y", 13, False),
    ("r8", "y", 13, False),
    ("r9", "x", 21, False),
    ("r10", "y", 5, False),
)

# where, прочие ключи запроса, ожидаемые страницы целиком (лишняя пустая страница = неверный ``has_more``).
_WHERE_CASES = {
    "scalar": ({"subject": "x"}, {"limit": 2}, [["r2", "r5"], ["r6", "r9"]]),
    "membership": ({"level_no": [5, 21]}, {"limit": 1}, [["r9"], ["r10"]]),
    "empty_list": ({"subject": []}, {"limit": 2}, [[]]),
    "no_match": ({"subject": "nobody"}, {"limit": 2}, [[]]),
    "bool": ({"author_verified": True}, {"limit": 2}, [["r5"]]),
    "gte": ({"level_no": {"gte": 13}}, {"limit": 3}, [["r2", "r3", "r5"], ["r7", "r8", "r9"]]),
    "lte": ({"level_no": {"lte": 9}}, {"limit": 3}, [["r1", "r4", "r6"], ["r10"]]),
    "gt": ({"level_no": {"gt": 13}}, {"limit": 2}, [["r3", "r5"], ["r9"]]),
    "lt": ({"level_no": {"lt": 9}}, {"limit": 2}, [["r10"]]),
    "two_ops": ({"level_no": {"gt": 9, "lt": 21}}, {"limit": 3}, [["r2", "r3", "r5"], ["r7", "r8"]]),
    "two_fields": ({"subject": "x", "level_no": {"gte": 13}}, {"limit": 2}, [["r2", "r5"], ["r9"]]),
    "with_order": (
        {"subject": "x"},
        {"limit": 1, "order": [["level_no", "asc"]]},
        [["r6"], ["r2"], ["r5"], ["r9"]],
    ),
}

# Порядок записи: a ts=30, b ts=10, c ts=40, d ts=20, e ts=30.
_RANGE_ROWS = (("a", 30.0), ("b", 10.0), ("c", 40.0), ("d", 20.0), ("e", 30.0))
_RANGE_CASES = {
    "since_and_until": ({"since": 20.0, "until": 30.0, "limit": 2}, [["a", "d"], ["e"]]),
    "since": ({"since": 30.0, "limit": 2}, [["a", "c"], ["e"]]),
    "until": ({"until": 20.0, "limit": 2}, [["b", "d"]]),
    "point": ({"since": 30.0, "until": 30.0, "limit": 5}, [["a", "e"]]),
    "after_all": ({"since": 41.0}, [[]]),
    "inverted": ({"since": 30.0, "until": 20.0}, [[]]),
    "with_where": ({"since": 20.0, "where": {"summary": ["a", "b", "c"]}, "limit": 1}, [["a"], ["c"]]),
    "with_order": (
        {"since": 20.0, "until": 30.0, "order": [["ts", "desc"]], "limit": 1},
        [["e"], ["a"], ["d"]],
    ),
}

_SECRET = "SECRET-VALUE-7731"

# Отбор ``prefix`` (1.8a): значения поля в порядке записи, условие, метки результата; ``""`` пишется с меткой ``empty``.
_PREFIX_SOURCE_CASES = {
    "dot_boundary": (
        ("Plugins.hub", "Plugins.hub.x", "Plugins.hubX"),
        {"prefix": "Plugins.hub"},
        ["Plugins.hub", "Plugins.hub.x"],
    ),
    "underscore_and_case": (("a_b", "a_b.c", "axb.c", "A_B.c"), {"prefix": "a_b"}, ["a_b", "a_b.c"]),
    "with_lt": (("a", "a.b", "a.b.c", "ab", ""), {"prefix": "a", "lt": "a.b.c"}, ["a", "a.b"]),
    "wildcard_is_literal": (("c*", "c*.d", "cx.d"), {"prefix": "c*"}, ["c*", "c*.d"]),
    "high_code_points": (("e.􏿿", "e.￿z"), {"prefix": "e"}, ["e.􏿿", "e.￿z"]),
    "equality_keeps_case": (("A_b", "a_b"), {"prefix": "a_b"}, ["a_b"]),
}

# Негодный запрос: (ключи поверх {"journal": "j"}, код). Значение ``_SECRET`` не должно попасть в ``detail``.
_BAD_QUERIES = {
    "no_journal": ({"journal": None}, "bad_query"),
    "unknown_key": ({"nope": _SECRET}, "bad_query"),
    "limit_zero": ({"limit": 0}, "bad_query"),
    "limit_over_max": ({"limit": 1001}, "bad_query"),
    "limit_bool": ({"limit": True}, "bad_query"),
    "limit_str": ({"limit": _SECRET}, "bad_query"),
    "after_garbage": ({"after": _SECRET}, "bad_query"),
    "where_not_dict": ({"where": _SECRET}, "bad_query"),
    "where_list": ({"where": [["subject", _SECRET]]}, "bad_query"),
    "where_empty_ops": ({"where": {"level_no": {}}}, "bad_query"),
    "where_str_for_int": ({"where": {"level_no": _SECRET}}, "bad_query"),
    "where_bool_for_int": ({"where": {"level_no": True}}, "bad_query"),
    "where_int_for_str": ({"where": {"subject": 7731}}, "bad_query"),
    "where_op_value_type": ({"where": {"level_no": {"gte": _SECRET}}}, "bad_query"),
    "where_list_item_type": ({"where": {"level_no": [13, _SECRET]}}, "bad_query"),
    "since_str": ({"since": _SECRET}, "bad_query"),
    "since_bool": ({"since": True}, "bad_query"),
    "until_str": ({"until": _SECRET}, "bad_query"),
    "until_bool": ({"until": False}, "bad_query"),
    "order_not_list": ({"order": _SECRET}, "bad_query"),
    "order_empty": ({"order": []}, "bad_query"),
    "order_flat_pair": ({"order": ["ts", "asc"]}, "bad_query"),
    "order_short_pair": ({"order": [["ts"]]}, "bad_query"),
    "order_long_pair": ({"order": [["ts", "asc", "asc"]]}, "bad_query"),
    "order_direction": ({"order": [["ts", _SECRET]]}, "bad_query"),
    "where_unknown_field": ({"where": {"nope": _SECRET}}, "unsupported"),
    "where_data": ({"where": {"data": _SECRET}}, "unsupported"),
    "where_pos": ({"where": {"pos": 1}}, "unsupported"),
    "where_unknown_op": ({"where": {"subject": {"ne": _SECRET}}}, "unsupported"),
    "order_data": ({"order": [["data", "asc"]]}, "unsupported"),
    "order_unknown_field": ({"order": [["nope", "asc"]]}, "unsupported"),
    "order_second_field_data": ({"order": [["ts", "asc"], ["data", "asc"]]}, "unsupported"),
    "text": ({"text": _SECRET}, "unsupported"),
    "fields": ({"fields": ["ts"]}, "unsupported"),
    "journal_list": ({"journal": ["j", "k"]}, "unsupported"),
}

# Чужой по форме курсор: (порядок, которым курсор получен; порядок, с которым он подан).
_FOREIGN_CURSORS = {
    "key_too_short": (_TS_ASC, [["ts", "asc"], ["subject", "asc"]]),
    "key_too_long": ([["ts", "asc"], ["subject", "asc"]], _TS_ASC),
    "str_key_for_number": ([["subject", "asc"]], _TS_ASC),
    "number_key_for_str": (_TS_ASC, [["subject", "asc"]]),
}

_POLICY = {"rev": "r1", "journals": {"verdict": {"retention_sec": 60.0, "cap_rows": 10}}}


def _policy_literal() -> dict:
    return {"rev": "r1", "journals": {"verdict": {"retention_sec": 60.0, "cap_rows": 10}}}


class StorageContractSuite:
    """Набор свойств порта ``IJournalStorage``; наследник задаёт ``make_storage``."""

    def make_storage(self) -> IJournalStorage:
        """Новое пустое хранилище на каждый вызов."""
        raise NotImplementedError("наследник набора обязан вернуть новое пустое хранилище")

    @pytest.fixture
    def storage(self):
        made = self.make_storage()
        yield made
        made.close()

    # -- запись --------------------------------------------------------------

    def test_write_batch_returns_count_and_reads_in_write_order(self, storage):
        assert storage.write_batch([_envelope("a"), _envelope("b"), _envelope("c")]) == 3
        records = _read(storage)["records"]
        assert [r["summary"] for r in records] == ["a", "b", "c"]
        assert records[0]["pos"] < records[1]["pos"] < records[2]["pos"]

    def test_write_batch_empty_returns_zero(self, storage):
        assert storage.write_batch([]) == 0
        assert _read(storage)["records"] == []

    @pytest.mark.parametrize("bad", [object(), float("nan"), {1, 2}], ids=["object", "nan", "set"])
    def test_write_batch_bad_record_writes_nothing(self, storage, bad):
        batch = [_envelope("good"), _envelope("bad", data={"x": bad}), _envelope("tail")]
        with pytest.raises(Exception):  # noqa: B017 — порт не называет класс исключения
            storage.write_batch(batch)
        assert _read(storage)["records"] == []

    def test_failed_batch_keeps_earlier_records_and_accepts_next(self, storage):
        _write_labels(storage, "a")
        with pytest.raises(Exception):  # noqa: B017
            storage.write_batch([_envelope("b"), _envelope("bad", data={"x": object()})])
        _write_labels(storage, "c")
        assert _all(storage) == ["a", "c"]

    def test_read_record_has_envelope_pos_and_cursor(self, storage):
        written = _envelope("a", subject="s", level_no=13, data={"k": [1, {"n": None}]})
        _write(storage, copy.deepcopy(written))
        (record,) = _read(storage)["records"]
        assert isinstance(record["cursor"], str)
        assert _without(record, "pos", "cursor") == written

    def test_stored_data_is_not_shared_with_writer(self, storage):
        record = _envelope("a", data={"k": [1]})
        _write(storage, record)
        record["data"]["k"].append(2)
        assert _read(storage)["records"][0]["data"] == {"k": [1]}

    def test_stored_data_is_not_shared_with_reader(self, storage):
        _write(storage, _envelope("a", data={"k": [1]}))
        _read(storage)["records"][0]["data"]["k"].append(2)
        assert _read(storage)["records"][0]["data"] == {"k": [1]}

    @pytest.mark.parametrize(
        "data",
        [{"_truncated": True, "_bytes": 20000, "_head": "abc"}, {"blob": "x" * 20000}],
        ids=["already_truncated", "large"],
    )
    def test_data_is_read_as_written(self, storage, data):
        _write(storage, _envelope("a", data=copy.deepcopy(data)))
        assert _read(storage)["records"][0]["data"] == data

    def test_pos_and_cursor_of_writer_are_ignored(self, storage):
        _write(storage, {**_envelope("a"), "pos": 987654, "cursor": "writer-cursor"})
        (record,) = _read(storage)["records"]
        assert record["pos"] != 987654
        assert record["cursor"] != "writer-cursor"
        assert record["data"] == {}

    def test_extra_top_level_key_read_in_data(self, storage):
        _write(storage, {**_envelope("a"), "serial": "X1"})
        _write(storage, {**_envelope("b", data={"serial": "own"}), "serial": "X2"})
        first, second = _read(storage)["records"]
        assert first["data"] == {"serial": "X1"}
        assert second["data"] == {"serial": "own", "extra.serial": "X2"}
        assert "serial" not in first
        assert "serial" not in second

    def test_missing_field_reads_envelope_default(self, storage):
        _write(storage, {"journal": "j", "summary": "bare"})
        (record,) = _read(storage)["records"]
        assert _without(record, "pos", "cursor") == {
            "v": 0,
            "journal": "j",
            "ts": 0.0,
            "process": "",
            "source": "",
            "boot": "",
            "seq": 0,
            "event": "",
            "level": "",
            "level_no": 0,
            "repeats": 1,
            "node": "",
            "summary": "bare",
            "origin": "",
            "author": "",
            "author_check": "",
            "author_verified": False,
            "subject": "",
            "subject_kind": "",
            "op": "",
            "job_id": "",
            "ref_seq": 0,
            "outcome": "",
            "reason_code": "",
            "reason": "",
            "dur_ms": 0.0,
            "data": {},
            "group": "",
        }
        # Отбор видит то же значение, что и чтение.
        assert _all(storage, where={"subject": "", "repeats": 1}) == ["bare"]

    # -- страницы, курсор ----------------------------------------------------

    def test_read_returns_only_requested_journal(self, storage):
        _write(storage, _envelope("a"), _envelope("x", journal="other"), _envelope("b"))
        assert _all(storage) == ["a", "b"]

    def test_page_has_port_keys(self, storage):
        page = _read(storage)
        assert sorted(page) == ["dropped", "error", "has_more", "lost", "next", "records", "v"]
        assert page["v"] == 1

    @pytest.mark.parametrize(
        "count, expected",
        [(5, [["a", "b"], ["c", "d"], ["e"]]), (4, [["a", "b"], ["c", "d"]])],
        ids=["remainder", "exact_multiple"],
    )
    def test_limit_pages(self, storage, count, expected):
        _write_labels(storage, "abcde"[:count])
        assert _pages(storage, limit=2) == expected

    def test_default_limit_is_100(self, storage):
        storage.write_batch([_envelope(str(i)) for i in range(101)])
        page = _read(storage)
        assert len(page["records"]) == 100
        assert page["has_more"] is True

    def test_limit_1000_is_accepted(self, storage):
        _write_labels(storage, "ab")
        assert _all(storage, limit=1000) == ["a", "b"]

    def test_default_order_equals_pos_asc(self, storage):
        _write(storage, _envelope("a", ts=30.0), _envelope("b", ts=10.0), _envelope("c", ts=20.0))
        assert _all(storage, limit=1) == ["a", "b", "c"]
        assert _all(storage, limit=1, order=_POS_ASC) == ["a", "b", "c"]

    def test_empty_page_keeps_after(self, storage):
        _write_labels(storage, "ab")
        after = _read(storage)["next"]
        page = _read(storage, after=after)
        assert (page["records"], page["next"], page["has_more"], page["lost"]) == ([], after, False, False)

    def test_initial_cursor_of_empty_storage_sees_later_writes(self, storage):
        start = _read(storage)["next"]
        assert isinstance(start, str)
        _write_labels(storage, "ab")
        assert _all(storage, after=start) == ["a", "b"]

    def test_record_cursor_resumes_after_that_record(self, storage):
        _write_labels(storage, "abc")
        assert _all(storage, after=_cursor_of(storage, "a")) == ["b", "c"]

    def test_cursor_of_purged_record_still_resumes(self, storage):
        _write_labels(storage, "abc")
        after = _cursor_of(storage, "b")
        assert storage.purge("j", keep_last=1) == 2
        assert _labels(_read(storage, after=after)) == ["c"]

    # -- порядок -------------------------------------------------------------

    @pytest.mark.parametrize("case", list(_SORT_CASES))
    def test_sort_ties_and_defaults_exact_order(self, storage, case):
        rows, order, expected = _SORT_CASES[case]
        for row in rows:
            _write(storage, copy.deepcopy(row))
        for limit in (1, 2, 3, 100):
            assert _all(storage, order=order, limit=limit) == expected.split(), f"limit={limit}"

    def test_desc_pages_reach_all_without_duplicates(self, storage):
        _write_labels(storage, "abcdefg")
        first = _read(storage, order=_POS_DESC, limit=3)
        assert (_labels(first), first["has_more"]) == (["g", "f", "e"], True)
        _write_labels(storage, "h")  # новая запись между страницами в продолжение не попадает
        second = _read(storage, order=_POS_DESC, limit=3, after=first["next"])
        assert (_labels(second), second["has_more"]) == (["d", "c", "b"], True)
        third = _read(storage, order=_POS_DESC, limit=3, after=second["next"])
        assert (_labels(third), third["has_more"]) == (["a"], False)
        empty = _read(storage, order=_POS_DESC, limit=3, after=third["next"])
        assert (empty["records"], empty["next"], empty["has_more"]) == ([], third["next"], False)

    def test_desc_pos_cursor_resumes_asc(self, storage):
        _write_labels(storage, "abc")
        newest = _read(storage, order=_POS_DESC, limit=1)
        middle = _cursor_of(storage, "b", order=_POS_DESC)
        _write_labels(storage, "de")
        assert _all(storage, order=_POS_ASC, after=newest["next"]) == ["d", "e"]
        assert _all(storage, order=_POS_ASC, after=middle) == ["c", "d", "e"]

    def test_late_smaller_ts_skipped_by_ts_cursor_seen_by_pos_cursor(self, storage):
        _write(storage, _envelope("a", ts=10.0))
        _write(storage, _envelope("b", ts=20.0))
        ts_cursor = _read(storage, order=_TS_ASC)["next"]
        pos_cursor = _read(storage, order=_POS_ASC)["next"]
        _write(storage, _envelope("late", ts=15.0))
        assert _all(storage, order=_TS_ASC, after=ts_cursor) == []
        assert _all(storage, order=_POS_ASC, after=pos_cursor) == ["late"]
        # При порядке по pos из курсора берётся только pos, чем бы курсор ни был получен.
        assert _all(storage, order=_POS_ASC, after=ts_cursor) == ["late"]

    # -- отбор ---------------------------------------------------------------

    @pytest.mark.parametrize("case", list(_WHERE_CASES))
    def test_where_filters_before_limit(self, storage, case):
        for label, subject, level_no, verified in _WHERE_ROWS:
            _write(storage, _envelope(label, subject=subject, level_no=level_no, author_verified=verified))
        where, query, expected = _WHERE_CASES[case]
        assert _pages(storage, where=copy.deepcopy(where), **query) == expected

    @pytest.mark.parametrize("case", list(_RANGE_CASES))
    def test_since_until_inclusive(self, storage, case):
        for label, ts in _RANGE_ROWS:
            _write(storage, _envelope(label, ts=ts))
        query, expected = _RANGE_CASES[case]
        assert _pages(storage, **copy.deepcopy(query)) == expected

    # -- негодный запрос, способности ----------------------------------------

    @pytest.mark.parametrize("case", [*_BAD_QUERIES, *_FOREIGN_CURSORS])
    def test_bad_query_and_unsupported(self, storage, case):
        _write(storage, _envelope("a", subject="s1"), _envelope("b", subject="s2"))
        if case in _BAD_QUERIES:
            extra, code = _BAD_QUERIES[case]
            query = {"journal": "j", **copy.deepcopy(extra)}
            if query["journal"] is None:
                del query["journal"]
        else:
            source, target = _FOREIGN_CURSORS[case]
            query = {"journal": "j", "order": target, "after": _read(storage, order=source, limit=1)["next"]}
            code = "bad_query"
        page = storage.read(query)
        assert page["error"] is not None, f"запрос принят: {page['records']}"
        assert page["error"]["code"] == code
        assert page["records"] == []
        assert page["has_more"] is False
        assert isinstance(page["next"], str)
        if "after" in query:
            assert page["next"] == query["after"]
        detail = page["error"]["detail"]
        assert _SECRET not in detail
        assert "7731" not in detail

    def test_capabilities_have_port_keys(self, storage):
        assert sorted(storage.capabilities()) == [
            "cap",
            "count",
            "data_filter",
            "durable",
            "filter",
            "filter_ops",
            "retention",
            "shared",
            "sort",
            "text",
        ]

    def test_capabilities_declare_filter_and_sort(self, storage):
        caps = storage.capabilities()
        assert sorted(caps["filter"]) == sorted(_FILTER_FIELDS)
        assert sorted(caps["sort"]) == sorted(_SORT_FIELDS)
        assert sorted(caps["filter_ops"]) == ["gt", "gte", "lt", "lte", "prefix"]

    # -- отбор по поддереву ``prefix`` (1.8a) ---------------------------------

    def test_prefix_selects_subtree(self, storage):
        for group in ("a", "a.b", "a.b.c", "ab", ""):
            _write(storage, _envelope(group or "empty", group=group))
        assert _all(storage, where={"group": {"prefix": "a"}}) == ["a", "a.b", "a.b.c"]
        assert _all(storage, where={"group": {"prefix": "a.b"}}) == ["a.b", "a.b.c"]
        assert _all(storage, where={"group": {"prefix": ""}}) == ["a", "a.b", "a.b.c", "ab", "empty"]

    @pytest.mark.parametrize("case", list(_PREFIX_SOURCE_CASES))
    def test_prefix_on_other_string_fields(self, storage, case):
        sources, condition, expected = _PREFIX_SOURCE_CASES[case]
        for source in sources:
            _write(storage, _envelope(source or "empty", source=source))
        assert _all(storage, where={"source": dict(condition)}) == expected

    def test_prefix_stays_anded_with_journal_and_cursor(self, storage):
        _write(storage, _envelope("j1", source="a"))
        _write(storage, _envelope("other", journal="k", source="a.y"))
        _write(storage, _envelope("j2", source="a.x"))
        _write(storage, _envelope("j3", source="a"))
        assert _pages(storage, where={"source": {"prefix": "a"}}, limit=2) == [["j1", "j2"], ["j3"]]

    def test_empty_prefix_keeps_later_conditions(self, storage):
        _write(storage, _envelope("level0", level_no=0), _envelope("level1", level_no=1))
        assert _all(storage, where={"source": {"prefix": ""}, "level_no": 1}) == ["level1"]

    def test_prefix_bad_forms(self, storage):
        _write(storage, _envelope("a", level_no=1, group="a"))
        for where in (
            {"level_no": {"prefix": 1}},
            {"ts": {"prefix": 1.0}},
            {"level_no": {"prefix": "1"}},
            {"author_verified": {"prefix": True}},
            {"group": {"prefix": 5}},
        ):
            page = storage.read({"journal": "j", "where": where})
            assert page["error"] is not None, f"запрос принят: {where} -> {page['records']}"
            assert (page["error"]["code"], page["records"]) == ("bad_query", []), where
        page = storage.read({"journal": "j", "where": {"level_no": {"prefix": 7731}}})
        assert page["error"] is not None, page["records"]
        assert page["error"]["code"] == "bad_query"
        assert "7731" not in page["error"]["detail"]
        assert sorted(storage.capabilities()["filter_ops"]) == ["gt", "gte", "lt", "lte", "prefix"]

    # -- уборка --------------------------------------------------------------

    def test_purge_older_than_ts_is_strict(self, storage):
        _write(storage, _envelope("a", ts=10.0), _envelope("b", ts=20.0), _envelope("c", ts=30.0))
        assert storage.purge("j", older_than_ts=20.0) == 1
        assert _all(storage) == ["b", "c"]

    def test_purge_keep_last_is_by_pos(self, storage):
        _write(storage, _envelope("a", ts=30.0), _envelope("b", ts=10.0), _envelope("c", ts=20.0))
        assert storage.purge("j", keep_last=2) == 1
        assert _all(storage) == ["b", "c"]

    def test_purge_age_then_keep_last(self, storage):
        for label, ts in (("a", 30.0), ("b", 10.0), ("c", 40.0), ("d", 50.0)):
            _write(storage, _envelope(label, ts=ts))
        assert storage.purge("j", older_than_ts=20.0, keep_last=2) == 2
        assert _all(storage) == ["c", "d"]

    def test_purge_keep_last_zero_removes_all(self, storage):
        _write_labels(storage, "abc")
        assert storage.purge("j", keep_last=0) == 3
        assert _all(storage) == []

    def test_purge_without_limits_removes_nothing(self, storage):
        _write_labels(storage, "ab")
        assert storage.purge("j") == 0
        assert _all(storage) == ["a", "b"]

    def test_purge_leaves_other_journal(self, storage):
        _write(storage, _envelope("a"), _envelope("x", journal="other"), _envelope("b"))
        assert storage.purge("j", keep_last=0) == 2
        assert _labels(storage.read({"journal": "other"})) == ["x"]

    def test_purge_unknown_journal_returns_zero(self, storage):
        _write_labels(storage, "a")
        assert storage.purge("nobody", keep_last=0) == 0
        assert _all(storage) == ["a"]

    def test_purge_does_not_reset_pos(self, storage):
        _write_labels(storage, "abc")
        last = _read(storage)["records"][-1]
        storage.purge("j", keep_last=0)
        _write_labels(storage, "d")
        page = _read(storage, after=last["cursor"])
        assert _labels(page) == ["d"]
        assert page["records"][0]["pos"] > last["pos"]

    # -- lost ----------------------------------------------------------------

    def test_purge_all_then_write_cursor_lost(self):
        storage = self.make_storage()
        _write_labels(storage, "abc")
        after = _read(storage, limit=1)["next"]
        assert storage.purge("j", keep_last=0) == 3
        emptied = _read(storage, after=after)
        assert (emptied["lost"], emptied["records"], emptied["next"]) == (True, [], after)
        _write_labels(storage, "d")
        page = _read(storage, after=after)
        assert (page["lost"], _labels(page)) == (True, ["d"])
        assert _read(storage, after=after, order=_POS_ASC)["lost"] is True
        storage.close()

        # Уборка ДРУГОГО журнала (его pos больше курсора) этому журналу потери не даёт.
        neighbour = self.make_storage()
        _write(neighbour, _envelope("a"))
        _write(neighbour, _envelope("x", journal="other"))
        _write(neighbour, _envelope("y", journal="other"))
        _write(neighbour, _envelope("b"))
        after_a = _read(neighbour, limit=1)["next"]
        assert neighbour.purge("other", keep_last=0) == 2
        page = _read(neighbour, after=after_a)
        assert (page["lost"], _labels(page)) == (False, ["b"])
        neighbour.close()

    def test_cursor_at_purged_mark_is_not_lost(self, storage):
        _write_labels(storage, "ab")
        after_b = _read(storage)["next"]
        assert storage.purge("j", keep_last=0) == 2
        assert _read(storage, after=after_b)["lost"] is False

    def test_read_without_after_is_not_lost(self, storage):
        _write_labels(storage, "abc")
        storage.purge("j", keep_last=1)
        assert _read(storage)["lost"] is False
        assert _read(storage, after="")["lost"] is False

    @pytest.mark.parametrize("order", [_POS_DESC, _TS_ASC], ids=["pos_desc", "ts_asc"])
    def test_purge_does_not_set_lost_under_other_order(self, storage, order):
        _write(storage, _envelope("a", ts=10.0), _envelope("b", ts=20.0), _envelope("c", ts=30.0))
        after = _cursor_of(storage, "a", order=order)
        assert storage.purge("j", keep_last=1) == 2
        assert _read(storage, order=order, after=after)["lost"] is False

    @pytest.mark.parametrize("order", [_POS_ASC, _POS_DESC, _TS_ASC], ids=["pos_asc", "pos_desc", "ts_asc"])
    def test_cursor_of_other_epoch_is_lost(self, storage, order):
        previous = self.make_storage()
        _write_labels(previous, "ab")
        foreign = _read(previous, order=order, limit=1)["next"]
        previous.close()
        _write_labels(storage, "c")
        assert _read(storage, order=order, after=foreign)["lost"] is True

    # -- политика ------------------------------------------------------------

    def test_policy_is_empty_before_set(self, storage):
        assert storage.policy() == {}

    def test_set_policy_then_policy_returns_copy(self, storage):
        given = copy.deepcopy(_POLICY)
        storage.set_policy(given)
        given["journals"]["verdict"]["cap_rows"] = 999  # вложенное: поверхностной копии мало
        got = storage.policy()
        assert got == _policy_literal()
        got["journals"]["verdict"]["cap_rows"] = 555
        assert storage.policy() == _policy_literal()

    def test_set_policy_replaces_whole(self, storage):
        storage.set_policy(copy.deepcopy(_POLICY))
        storage.set_policy({"rev": "r2", "journals": {"audit": {"retention_sec": None, "cap_rows": None}}})
        assert storage.policy() == {"rev": "r2", "journals": {"audit": {"retention_sec": None, "cap_rows": None}}}

    def test_set_policy_not_json_raises_and_keeps_previous(self, storage):
        storage.set_policy(copy.deepcopy(_POLICY))
        broken = {"rev": "r2", "journals": {"verdict": {"retention_sec": object(), "cap_rows": 1}}}
        with pytest.raises(Exception):  # noqa: B017
            storage.set_policy(broken)
        assert storage.policy() == _policy_literal()

    # -- закрытие ------------------------------------------------------------

    def test_close_twice_is_not_an_error(self, storage):
        storage.close()
        storage.close()

    def test_write_after_close_raises_and_read_works(self, storage):
        _write_labels(storage, "a")
        storage.close()
        with pytest.raises(Exception):  # noqa: B017
            storage.write_batch([_envelope("b")])
        assert _all(storage) == ["a"]

    def test_after_close_policy_reads_and_set_policy_raises(self, storage):
        storage.set_policy(copy.deepcopy(_POLICY))
        storage.close()
        with pytest.raises(Exception):  # noqa: B017
            storage.set_policy({"rev": "r2", "journals": {}})
        assert storage.policy() == _policy_literal()
