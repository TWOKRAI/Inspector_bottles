"""JoinInspectorManager — корреляция N именованных входов по (camera_id, seq_id).

Обобщение InspectorManager (region fan-in) на generic multi-input join:
вместо count-trigger (total_regions) ждёт НАБОР именованных входов по `data_type`
(напр. {"frame", "overlay"}), коррелируя их по `seq_id`.

Семантика (паттерн ROS ApproximateTimeSynchronizer / GStreamer GstAggregator):
- Полный набор требуемых data_type для seq_id → merge → on_ready([merged]).
- Left-join: primary (напр. "frame") пришёл, окно истекло, second-входов нет →
  эмитим то, что собрано (кадр без overlay). Без primary — дроп (рисовать не на чем).
- Auto-passthrough: если необязательный вход неактивен > inactive_sec (фильтр молчит /
  нет маршрута / упал) — он исключается из ожидаемого набора, primary не ждёт его
  каждый кадр (иначе FPS просядет на ожидании).
- merge: list-ключи (`overlay` и т.п.) конкатенируются («со всех линий суммируются»);
  скаляры — last-wins (primary имеет приоритет, мёржится первым).
- TTL: наборы старше 2*timeout выселяются; счётчик дропов в drop_count.

Items без `data_type` или без `seq_id` → немедленный pass-through (безопасный fallback).
Используется DataReceiver вместо InspectorManager, когда процесс в join-режиме.
"""

from __future__ import annotations

import math
import threading
import time
from typing import Callable, Iterable

from multiprocess_framework.modules.router_module.middleware.frame_shm_middleware import SHM_VIEWS_KEY


class JoinInspectorManager:
    """Корреляция именованных входов (по data_type) по ключу (camera_id, seq_id).

    Args:
        required_inputs: имена входов (значения data_type), напр. {"frame", "overlay"}.
        primary: имя primary-входа (на нём строится left-join), напр. "frame".
        timeout_sec: окно ожидания неполного набора (мал — 50–100мс для real-time).
        list_merge_keys: ключи item, которые при merge конкатенируются (списки фигур).
        inactive_sec: вход, не приходивший дольше — исключается из ожидаемого набора.
        on_ready: callback(items) — список из одного слитого item.
    """

    def __init__(
        self,
        required_inputs: Iterable[str],
        primary: str = "frame",
        timeout_sec: float = 0.08,
        list_merge_keys: Iterable[str] = ("overlay",),
        inactive_sec: float = 1.0,
        on_ready: Callable[[list[dict]], None] | None = None,
        log_info: Callable[[str], None] | None = None,
        log_error: Callable[[str], None] | None = None,
        log_debug: Callable[[str], None] | None = None,
    ) -> None:
        self._required = set(required_inputs)
        self._primary = primary
        self._required.add(primary)  # primary всегда обязателен
        self._timeout_sec = timeout_sec
        self._list_keys = set(list_merge_keys)
        self._inactive_sec = inactive_sec
        self._on_ready = on_ready or (lambda items: None)
        self._log_info = log_info or (lambda msg: None)
        self._log_error = log_error or (lambda msg: None)
        self._log_debug = log_debug or (lambda msg: None)

        # Буфер: {(camera_id, seq_id): {data_type: item}} — camera_id в ключе разводит
        # кадры разных камер с одинаковым seq_id (Ф7 P2), см. on_item.
        self._buffer: dict[tuple, dict[str, dict]] = {}
        # Время первого item набора: {(camera_id, seq_id): monotonic}
        self._timestamps: dict[tuple, float] = {}
        # Последняя активность входа: {data_type: monotonic}
        self._last_seen: dict[str, float] = {}

        self._drop_count = 0
        self._merge_count = 0
        self._lock = threading.Lock()
        self._on_discard = None

    def set_discard_callback(self, callback: Callable[[list[dict], list[dict]], None]) -> None:
        self._on_discard = callback

    def discard_pending(self) -> None:
        with self._lock:
            discarded = [item for group in self._buffer.values() for item in group.values()]
            self._buffer.clear()
            self._timestamps.clear()
            self._last_seen.clear()
        if self._on_discard is not None:
            self._on_discard(discarded, [])

    # ------------------------------------------------------------------
    def _effective_required(self, now: float) -> set[str]:
        """Набор реально ожидаемых входов: primary + недавно активные второстепенные.

        Неактивный второстепенный вход (фильтр молчит / нет маршрута) исключается,
        чтобы primary не ждал его каждый кадр (auto-passthrough).
        """
        eff = {self._primary}
        for dt in self._required:
            if dt == self._primary:
                continue
            last = self._last_seen.get(dt, -math.inf)
            if now - last <= self._inactive_sec:
                eff.add(dt)
        return eff

    def _merge(self, by_type: dict[str, dict]) -> dict:
        """Слить items по data_type в один. primary первым (его скаляры приоритетны);
        list-ключи (overlay) конкатенируются по всем входам. ``_shm_views`` — всегда list-ключ
        (4.7a P-1): билеты view ВСЕХ входов склеиваются в порядке слияния (primary первым), иначе
        дверь отправки проверяла бы только первый вход, а перезапись второго осталась бы незамеченной.
        """
        order = [self._primary] + [dt for dt in by_type if dt != self._primary]
        merged: dict = {}
        for dt in order:
            item = by_type.get(dt)
            if item is None:
                continue
            for k, v in item.items():
                if (k == SHM_VIEWS_KEY or k in self._list_keys) and isinstance(v, list):
                    # новый список на каждом слиянии: список входа не расширяем in-place
                    prev = merged.get(k)
                    merged[k] = (prev if isinstance(prev, list) else []) + v
                elif k not in merged:
                    merged[k] = v
        return merged

    # ------------------------------------------------------------------
    def on_item(self, item: dict) -> None:
        """Принять один item; коррелировать по seq_id, эмитить при полном наборе."""
        data_type = item.get("data_type")
        seq_id = item.get("seq_id")

        # Безопасный fallback: без тегов корреляция невозможна → pass-through.
        if data_type is None or seq_id is None:
            self._on_ready([item])
            return

        # Ф7 P2: ключ корреляции = (camera_id, seq_id). seq_id уникален только В ПРЕДЕЛАХ
        # камеры (per-camera счётчик с modulo) — без camera_id кадры двух камер с одинаковым
        # seq_id молча подменяют друг друга в буфере (cam0.frame склеивался с cam1.overlay).
        # camera_id обычно есть: source-плагины ставят его, overlay-плагины переносят
        # (см. line_filter). camera_id=None (одна камера / нет тега) → прежнее поведение.
        key = (item.get("camera_id"), seq_id)
        now = time.monotonic()
        ready: dict | None = None
        discarded = None
        retained = []
        with self._lock:
            self._last_seen[data_type] = now
            if key not in self._buffer:
                self._buffer[key] = {}
                self._timestamps[key] = now
            if data_type in self._buffer[key]:
                discarded = self._buffer[key][data_type]
                self._log_debug(f"JoinInspectorManager: дубликат data_type='{data_type}' для {key}, перезапись")
            self._buffer[key][data_type] = item
            if discarded is not None and self._on_discard is not None:
                retained = list(self._buffer[key].values())

            eff = self._effective_required(now)
            if eff.issubset(set(self._buffer[key].keys())):
                ready = self._merge(self._buffer[key])
                self._merge_count += 1
                self._buffer.pop(key, None)
                self._timestamps.pop(key, None)

        if discarded is not None and self._on_discard is not None:
            self._on_discard([discarded], retained)
        if ready is not None:
            self._on_ready([ready])

    def check_timeouts(self) -> None:
        """Left-join по истечении окна + TTL-выселение. Вызывать периодически."""
        now = time.monotonic()
        emit: list[dict] = []
        discarded: list[dict] = []
        with self._lock:
            for key in list(self._timestamps.keys()):
                elapsed = now - self._timestamps[key]
                if elapsed <= self._timeout_sec:
                    continue
                by_type = self._buffer.get(key, {})
                if self._primary in by_type:
                    # Left-join: primary есть — эмитим, что собрано (без second-входов).
                    emit.append(self._merge(by_type))
                    self._log_debug(f"JoinInspectorManager: left-join flush {key}, got={sorted(by_type.keys())}")
                else:
                    # Нет primary — рисовать не на чем, дроп.
                    self._drop_count += 1
                    if self._on_discard is not None:
                        discarded.extend(by_type.values())
                    self._log_debug(
                        f"JoinInspectorManager: drop {key} (нет primary "
                        f"'{self._primary}', got={sorted(by_type.keys())})"
                    )
                self._buffer.pop(key, None)
                self._timestamps.pop(key, None)

        if discarded and self._on_discard is not None:
            self._on_discard(discarded, emit)
        for merged in emit:
            self._on_ready([merged])

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._buffer)

    @property
    def drop_count(self) -> int:
        """Сколько наборов выселено без primary (телеметрия)."""
        return self._drop_count

    @property
    def merge_count(self) -> int:
        """Сколько наборов успешно слито (телеметрия)."""
        return self._merge_count
