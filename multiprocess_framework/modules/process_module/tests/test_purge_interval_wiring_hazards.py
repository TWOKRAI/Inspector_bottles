# -*- coding: utf-8 -*-
"""Опасности сшивки: «одна строка на загрузку» для ``purge_interval_sec`` (check-04, блок Б, п. 3).

Слепой ``test_purge_interval_warning.py`` зовёт ``_purge_interval`` напрямую, поэтому двойной вызов
читателя в ``wire_document_sink`` он не видит (0 красных). Здесь — настоящая ``wire_document_sink``
на дублёре процесса (стенд повторяет ``test_journal_seam.py``); суд — по СТРОКАМ журнала с ключом
``purge_interval_sec``, а не по тому, какая функция была вызвана. Перехват — ``caplog`` по логгеру
``ow.__name__`` (синглтон ``LoggerManager`` сбрасывает ``modules/conftest.py``), как в слепом тесте.
Второй канал предупреждений — ``svc.warnings`` (через ``_process_warn`` → ``process_say``): ``caplog``
его не видит, поэтому каждый тест отдельно судит, что строк с ключом там нет (check-04b, В.2).

Каждое «строки нет» стоит рядом с достижимостью: сшивка дошла до чтения ключа — атрибут
``_PURGE_INTERVAL_ATTR`` записан значением из конфига (годное 120 доезжает как 120.0, брак — как
умолчание 3600.0); иначе «нет строки» было бы зелёным и без чтения ключа вовсе.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.managers import observability_wiring as ow

_DEFAULT = 3600.0
_LINE = "documents: purge_interval_sec негоден — строка, нужно число; взято 3600.0"


def _svc_warnings_without_key(svc: "_Svc") -> list[str]:
    """Строки ``svc.warnings`` с ключом — должны быть пусты: этот канал ключ не голосит."""
    return [w for w in svc.warnings if "purge_interval_sec" in w]


class _Svc:
    """Дублёр процесса для сшивки: плоский конфиг с точечной адресацией, имя, список WARNING."""

    def __init__(self, documents_config: dict) -> None:
        self.name = "wiring-hazards"
        self.warnings: list[str] = []
        self._data = {
            "observability_app": {"documents": {"factory": f"{__name__}:_sink_factory", "config": documents_config}}
        }

    def get_config(self, key: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def _log_warning(self, message: str, **kwargs: Any) -> None:
        self.warnings.append(str(message))

    def _log_info(self, message: str, **kwargs: Any) -> None:
        return None


def _sink_factory(config: dict) -> Any:
    raise AssertionError("тест не подставил сток: monkeypatch _sink_factory")


class _PlainSink:
    """Старый сток: только ``append``, без ``bind_process`` и наблюдателя команд."""

    dropped = 0

    def append(self, document: dict) -> bool:
        return True


@pytest.fixture
def wired_svc(monkeypatch: pytest.MonkeyPatch):
    """Собрать дублёр процесса с заданным словарём ``config`` секции documents; фабрика отдаёт ``_PlainSink``."""
    monkeypatch.setattr(sys.modules[__name__], "_sink_factory", lambda config: _PlainSink())
    return _Svc


@pytest.fixture
def purge_lines(caplog: pytest.LogCaptureFixture):
    """Вызываемая выборка: тексты WARNING логгера обёртки с ключом ``purge_interval_sec`` (очередь сбрасывается)."""
    caplog.set_level(logging.DEBUG)

    def take() -> list[str]:
        lines = [
            r.getMessage()
            for r in caplog.records
            if r.name == ow.__name__ and r.levelno == logging.WARNING and "purge_interval_sec" in r.getMessage()
        ]
        caplog.clear()
        return lines

    caplog.clear()
    return take


def test_bad_key_at_wiring_gives_exactly_one_line(wired_svc, purge_lines):
    """``purge_interval_sec: "60"`` -> ровно одна строка с этим ключом на загрузку."""
    svc = wired_svc({"purge_interval_sec": "60"})
    sink = ow.wire_document_sink(svc)
    assert sink is not None
    assert getattr(svc, ow._PURGE_INTERVAL_ATTR) == _DEFAULT
    assert purge_lines() == [_LINE]
    assert _svc_warnings_without_key(svc) == []


def test_good_key_at_wiring_gives_no_line(wired_svc, purge_lines):
    """``purge_interval_sec: 120`` -> ни одной строки; ключ доехал (атрибут 120.0)."""
    svc = wired_svc({"purge_interval_sec": 120})
    sink = ow.wire_document_sink(svc)
    assert sink is not None
    assert getattr(svc, ow._PURGE_INTERVAL_ATTR) == 120.0
    assert purge_lines() == []
    assert _svc_warnings_without_key(svc) == []
    # достижимость: на негодном значении того же ключа строка ЕСТЬ
    assert ow.wire_document_sink(wired_svc({"purge_interval_sec": "60"})) is not None
    assert purge_lines() == [_LINE]


def test_bad_key_with_config_check_off_gives_no_line(wired_svc, purge_lines):
    """``"60"`` вместе с ``config_check: off`` -> ни одной строки; умолчание то же."""
    svc = wired_svc({"purge_interval_sec": "60", "config_check": "off"})
    sink = ow.wire_document_sink(svc)
    assert sink is not None
    assert getattr(svc, ow._PURGE_INTERVAL_ATTR) == _DEFAULT
    assert purge_lines() == []
    assert _svc_warnings_without_key(svc) == []
    # достижимость: тот же ключ без режима пишет
    assert ow.wire_document_sink(wired_svc({"purge_interval_sec": "60"})) is not None
    assert purge_lines() == [_LINE]
