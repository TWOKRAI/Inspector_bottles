"""Предупреждение об отклонённом ``sync_busy_timeout_sec`` (задача JIW, пункты D1-D3, слепой RED).

Источник ожиданий — текст задачи ``docs/reports/2026-12-02_journal-interval-warn-spec.md``: «Acceptance criteria»,
блок «Обёртка ``Services/documents``». Реализации при написании не было; значения и тексты записей — литералы.

Перехват — подмена ``Services.documents.wiring._logger``: ``modules/conftest.py`` каталогу ``Services/documents/tests``
не действует, и живой ``LoggerManager`` соседнего теста оставил бы ``caplog`` пустым. Подмена от него не зависит.
Каждое «записи нет» идёт в паре с достижимостью: на негодном значении запись ЕСТЬ.
Хранилище D2 — настоящий SQLite во временном каталоге. Вызовы синхронные, ожиданий по времени нет.
"""

from __future__ import annotations

import pytest

from Services.documents import wiring

_NAN = float("nan")
_DEFAULT = 2.0

# D1: значение -> причина
_D1 = [
    pytest.param("x", "строка, нужно число", id="string"),
    pytest.param(True, "bool, нужно число", id="bool"),
    pytest.param(_NAN, "не конечное число", id="nan"),
    pytest.param(0, "не больше 0", id="zero"),
    pytest.param(-1, "не больше 0", id="minus-one"),
    pytest.param(61, "больше 60", id="above-cap"),
    pytest.param(None, "тип NoneType, нужно число", id="none"),
    pytest.param(10**400, "не конечное число", id="huge-int"),
]


def _line(reason: str) -> str:
    return f"documents: sync_busy_timeout_sec негоден — {reason}; взято 2.0"


class _Lines:
    """Двойник ``_logger``: копит тексты WARNING (``msg % args``, если аргументы есть)."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def warning(self, msg, *args, **kwargs) -> None:
        self.lines.append(msg % args if args else msg)

    def info(self, *args, **kwargs) -> None:
        pass

    debug = info
    error = info


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)  # data/documents.db не открывается ни при какой ошибке стенда


@pytest.fixture
def lines(monkeypatch) -> list[str]:
    stub = _Lines()
    monkeypatch.setattr(wiring, "_logger", stub)
    return stub.lines


def _assert_channel_is_live(lines: list[str]) -> None:
    """Достижимость: на негодном значении запись ЕСТЬ — перехват не пуст из-за стенда."""
    lines.clear()
    assert wiring._sync_wait({"sync_busy_timeout_sec": "x"}) == _DEFAULT
    assert lines == [_line("строка, нужно число")]
    lines.clear()


def _open(tmp_path, label: str, **config):
    """Настоящее хранилище; возвращает действующее значение ``sync_busy_timeout_sec``."""
    store = wiring.make_journal_storage({"db_path": str(tmp_path / f"{label}.db"), **config})
    try:
        return store.sync_busy_timeout_sec
    finally:
        store.close()


def _about_key(lines: list[str]) -> list[str]:
    """Только записи про наш ключ: открытие нового файла пишет и чужие WARNING (миграция ``auto_vacuum``)."""
    return [line for line in lines if "sync_busy_timeout_sec" in line]


# -- D1 ----------------------------------------------------------------------------------


def test_d1_absent_key_gives_default_silently(lines):
    assert wiring._sync_wait({}) == _DEFAULT
    assert lines == []
    _assert_channel_is_live(lines)


@pytest.mark.parametrize(("raw", "reason"), _D1)
def test_d1_bad_value_gives_default_and_exactly_one_warning_with_its_reason(lines, raw, reason):
    assert wiring._sync_wait({"sync_busy_timeout_sec": raw}) == _DEFAULT
    assert lines == [_line(reason)]


@pytest.mark.parametrize(("raw", "expected"), [(0.5, 0.5), (60, 60.0)], ids=["half", "cap-edge"])
def test_d1_good_value_is_returned_silently(lines, raw, expected):
    assert wiring._sync_wait({"sync_busy_timeout_sec": raw}) == expected
    assert lines == []
    _assert_channel_is_live(lines)


def test_d1_config_check_off_silences_the_bad_value(lines):
    # достижимость: тот же ключ без режима пишет
    assert wiring._sync_wait({"sync_busy_timeout_sec": "x"}) == _DEFAULT
    assert lines == [_line("строка, нужно число")]
    lines.clear()
    assert wiring._sync_wait({"sync_busy_timeout_sec": "x", "config_check": "off"}) == _DEFAULT
    assert lines == []


# -- D2 ----------------------------------------------------------------------------------


def test_d2_real_storage_config_check_off_reaches_the_helper_and_is_silent(tmp_path, lines):
    """``config_check`` не вырезан ``_JOURNAL_KEYS``: режим доходит до проверки ключа."""
    # достижимость: без режима на боевом пути запись есть
    assert _open(tmp_path, "reach", sync_busy_timeout_sec="x") == _DEFAULT
    assert _about_key(lines) == [_line("строка, нужно число")]
    lines.clear()

    assert _open(tmp_path, "off", sync_busy_timeout_sec="x", config_check="off") == _DEFAULT
    assert _about_key(lines) == []


def test_d2_real_storage_config_check_warn_gives_one_warning(tmp_path, lines):
    assert _open(tmp_path, "warn", sync_busy_timeout_sec="x", config_check="warn") == _DEFAULT
    assert _about_key(lines) == [_line("строка, нужно число")]


def test_d2_real_storage_without_config_check_gives_one_warning(tmp_path, lines):
    assert _open(tmp_path, "none", sync_busy_timeout_sec="x") == _DEFAULT
    assert _about_key(lines) == [_line("строка, нужно число")]


# -- D3 ----------------------------------------------------------------------------------


def test_d3_cap_by_busy_timeout_stays_silent(tmp_path, lines):
    """Срез ``sync_busy_timeout_sec`` до ``busy_timeout_sec`` — не брак значения: записи нет."""
    assert _open(tmp_path, "cap", sync_busy_timeout_sec=5.0, busy_timeout_sec=3.0) == 3.0
    assert _about_key(lines) == []
    _assert_channel_is_live(lines)
