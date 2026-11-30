# -*- coding: utf-8 -*-
"""conditions.py — await_condition: серверное ожидание вместо поллинга (B.2).

Один вызов «сделал → дождался → проверил» вместо 3–10 round-trip'ов агента.
Аналог ``kubectl wait`` / Playwright ``waitFor`` / своего же ``qt_wait_for``.

Три вида условий (``kind``):

  * ``state_path`` — ``spec={"path", "value"}``: точное значение пути в локальном
    telemetry read-model (проекция ``state.changed``-дельт);
  * ``event_matches`` — ``spec={"plane", "pattern"}``: в плоскости B.1 появилось
    событие, чей command или path матчится glob-паттерном (классификация — тот же
    :func:`~backend_ctl.events._classify`, что у колец: нет второго классификатора);
  * ``metric_threshold`` — ``spec={"path", "op", "value"}``: числовая метрика пути
    пересекла порог (``>``/``>=``/``<``/``<=``/``==``/``!=``). Путь, не встречавшийся
    среди наблюдённых read-model и не входящий в трекаемые суффиксы, помечается
    ``unknown_metric: true`` + ``candidates`` (ближайшие наблюдённые пути, difflib) —
    и в немедленном ответе, и в диагнозе таймаута (BCTL-ADR-007). Консервативно:
    пустой свод read-model — проверка пропускается, маркер не ставится (см.
    :func:`_unknown_metric_diagnosis`).

Механика без поллинга: временный подписчик событийного канала + ``threading.Event``.
Порядок race-free: подписаться → проверить начальное состояние (read-model) →
ждать; событие между проверкой и подпиской потеряться не может. Колбэк исполняется
в reader-потоке и обязан быть лёгким (только сравнение + set()).

Ожидание блокирует ВЫЗЫВАЮЩИЙ поток driver'а (для MCP — поток tools/call);
жёсткий cap таймаута ставит MCP-слой (``MAX_EVENTS_TIMEOUT``). Таймаут возвращает
ДИАГНОЗ (что ждали, что видели последним, сколько событий пришло), не пустоту:
«ждал и не дождался» и «не туда смотрел» должны различаться с первого взгляда.

Дельты с маркером удаления узла (:data:`~backend_ctl.events.MISSING_MARKER`)
в сравнение значений/порогов не участвуют (удаление — не значение).
"""

from __future__ import annotations

import difflib
import fnmatch
import operator
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from ._node_read import read_node
from .events import (
    ALL_PLANE,
    MISSING_MARKER,
    OBSERVABILITY_RECORD_COMMAND,
    PLANES,
    _classify,
    iter_state_deltas,
)

# Виды условий (валидация входа — обучающая ошибка, не таймаут).
KINDS: tuple[str, ...] = ("state_path", "event_matches", "metric_threshold")

_OPS: Dict[str, Callable[[Any, Any], bool]] = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}

#: Дефолт ожидания (сек); потолок для MCP ставит mcp_tools.MAX_EVENTS_TIMEOUT.
DEFAULT_AWAIT_TIMEOUT: float = 10.0

# Какие плоскости вообще возможны для данного wire-command — пре-фильтр предиката
# event_matches (зеркало веток _classify; команды вне карты попадают только в other).
_PLANE_CANDIDATES: Dict[Any, tuple[str, ...]] = {
    "state.changed": ("state", "telemetry"),
    "log.record": ("logs",),
    "ui.event": ("ui",),
    OBSERVABILITY_RECORD_COMMAND: ("logs", "errors", "stats", "other"),
}


def _error(text: str) -> Dict[str, Any]:
    return {"success": False, "error": text}


def _is_ancestor_path(candidate: str, watched: str) -> bool:
    """True, если ``candidate`` — предок ``watched`` по СЕГМЕНТАМ пути (Т.2).

    Удаление узла состояния удаляет всё поддерево: дельта по ``processes.gui``
    делает бессмысленным ожидание ``processes.gui.state.plugins.capture.capture_fps``,
    даже когда её ``path`` не совпадает с наблюдаемым буквально. Сравнение —
    ТОЛЬКО по границе сегмента (``candidate + "."``), не текстовый префикс:
    ``processes.gu`` — префикс строки ``processes.gui.x``, но НЕ предок по
    сегментам (последний сегмент оборван на середине имени, ``gu`` ≠ ``gui``);
    наивный ``str.startswith(candidate)`` без добавленной точки ловится сюда
    ложным срабатыванием.

    Стоимость: одна конкатенация строк + ``str.startswith`` на дельту, для
    которой уже подтверждено ``new_value == MISSING_MARKER`` (см. вызовы) —
    предикат живёт в reader-потоке, но до этой проверки доходят только
    дельты-удаления, не каждая дельта подряд.
    """
    return watched.startswith(candidate + ".")


def _match_targets(view: Dict[str, Any]) -> List[str]:
    """Строки, по которым матчится glob event_matches: command + path'ы события."""
    targets: List[str] = []
    cmd = view.get("command")
    if isinstance(cmd, str):
        targets.append(cmd)
    data = view.get("data")
    if isinstance(data, dict):
        path = data.get("path")
        if isinstance(path, str):
            targets.append(path)
    targets.extend(delta["path"] for delta in iter_state_deltas(view))
    return targets


class _Waiter:
    """Состояние одного ожидания: предикат, диагностика, сигнал попадания.

    Колбэк (reader-поток) и вызывающий поток разделяют состояние под ``_lock``;
    первый сработавший источник (начальная проверка или событие) фиксирует
    ``matched`` — повторные срабатывания игнорируются.
    """

    def __init__(self, predicate: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]) -> None:
        self._predicate = predicate
        self._hit = threading.Event()
        self._lock = threading.Lock()
        self.matched: Optional[Dict[str, Any]] = None
        self.events_seen = 0
        self.last_seen: Optional[Dict[str, Any]] = None
        # Т.2: отказы предиката — считаемый факт, а не тишина (см. ``offer``).
        self.predicate_failures = 0
        self.first_predicate_error: Optional[str] = None
        # Н4 (ревью Ф1+Ф2): удаление ПРЕДКА живёт отдельно от ``last_seen``.
        # Раньше оно писалось тем же ``note`` и затирало последнее наблюдённое
        # ЗНАЧЕНИЕ, если стояло в пакете позже него: ответ по таймауту терял
        # «видел 25 по нужному пути» и показывал только «поддерево удалено».
        # Это два разных факта, и оба нужны для разбора — храним оба.
        self.subtree_deleted: Optional[Dict[str, Any]] = None
        # Доп. диагностика, собранная на этапе setup_condition (сейчас — unknown_metric
        # у metric_threshold); пусто для остальных kind — их ответ не меняется ни на байт.
        self.diagnostics: Dict[str, Any] = {}

    def offer(self, msg: Dict[str, Any]) -> None:
        """Колбэк событийного канала (reader-поток): лёгкая проверка + set().

        Отказ предиката НЕ роняет reader — но и не исчезает (Т.2). Раньше
        ``except: return`` глотал сообщение целиком вместе с возможным
        совпадением в его хвосте, и ответ по таймауту выглядел как «релевантных
        наблюдений не было»: тот же класс дефекта, который эта задача и чинит —
        система наблюдаемости, неспособная рассказать о собственном отказе.
        Считаем отказы и называем первый; ответ по таймауту их печатает.
        """
        try:
            found = self._predicate(msg)
        except Exception as exc:  # noqa: BLE001 — предикат не должен ронять reader
            with self._lock:
                self.predicate_failures += 1
                if self.first_predicate_error is None:
                    self.first_predicate_error = f"{type(exc).__name__}: {exc}"
            return
        with self._lock:
            self.events_seen += 1
            if found is not None and self.matched is None:
                self.matched = found
                self._hit.set()

    def resolve_initial(self, found: Optional[Dict[str, Any]]) -> None:
        """Зачесть результат начальной проверки (read-model) как попадание."""
        if found is None:
            return
        with self._lock:
            if self.matched is None:
                self.matched = found
                self._hit.set()

    def note(self, observation: Dict[str, Any]) -> None:
        """Запомнить последнее релевантное наблюдение для таймаут-диагноза."""
        with self._lock:
            self.last_seen = observation

    def note_subtree_deletion(self, observation: Dict[str, Any]) -> None:
        """Запомнить удаление ПРЕДКА — не затирая наблюдённое значение (Н4).

        Первое удаление и побеждает: последующие ничего не добавляют к
        диагнозу («поддерево уже снесли»), а перезапись прятала бы самый
        ранний — то есть объясняющий — момент.
        """
        with self._lock:
            if self.subtree_deleted is None:
                self.subtree_deleted = observation
            # В ``last_seen`` удаление попадает ТОЛЬКО если там пусто. Так
            # выполняются оба требования разом: приёмка Т.2 хочет видеть
            # диагноз вместо пустоты, а Н4 запрещает затирать им наблюдённое
            # ЗНАЧЕНИЕ. Обратный порядок (сначала снос, потом значение) не
            # ломается: ``note`` перезапишет ``last_seen`` значением, а снос
            # останется в своём ключе.
            if self.last_seen is None:
                self.last_seen = observation

    def wait(self, timeout: float) -> bool:
        return self._hit.wait(timeout)


def await_condition(
    drv: Any,
    kind: str,
    spec: Optional[Dict[str, Any]],
    *,
    timeout: float = DEFAULT_AWAIT_TIMEOUT,
) -> Dict[str, Any]:
    """Дождаться условия на живом потоке событий driver'а (см. докстроку модуля).

    Returns:
        Успех: ``{"success": True, "kind", "matched": {...}, "elapsed_sec"}`` —
        ``matched`` несёт сработавшее значение/событие. Таймаут:
        ``{"success": False, "timed_out": True, "waited": spec, "elapsed_sec",
        "events_seen", "last_seen", "hint"?, "unknown_metric"?, "candidates"?}`` —
        диагноз, не пустота (``unknown_metric``/``candidates`` — только у
        ``metric_threshold`` с неопознанным путём, см. :func:`_unknown_metric_diagnosis`).
        Невалидный вход → error-dict сразу (обучающий текст, без ожидания).
    """
    setup = setup_condition(drv, kind, spec)
    if isinstance(setup, dict):  # ошибка валидации kind/spec
        return setup
    waiter, initial_check = setup

    started = time.monotonic()
    # Порядок race-free: подписка ДО начальной проверки — событие в зазоре
    # не теряется (повторное срабатывание гасит _Waiter).
    listener = drv.subscribe(waiter.offer)
    try:
        waiter.resolve_initial(initial_check())
        waiter.wait(max(0.0, timeout))
    finally:
        drv.unsubscribe(listener)

    elapsed = round(time.monotonic() - started, 3)
    with waiter._lock:
        matched, events_seen, last_seen = waiter.matched, waiter.events_seen, waiter.last_seen
        predicate_failures = waiter.predicate_failures
        first_predicate_error = waiter.first_predicate_error
        subtree_deleted = waiter.subtree_deleted
    if matched is not None:
        return {"success": True, "kind": kind, "matched": matched, "elapsed_sec": elapsed}

    out: Dict[str, Any] = {
        "success": False,
        "timed_out": True,
        "kind": kind,
        "waited": dict(spec),
        "elapsed_sec": elapsed,
        "events_seen": events_seen,
        "last_seen": last_seen,
    }
    # Н4: удаление предка — отдельный ключ, а не замена last_seen. Пустой
    # last_seen рядом с ним читается «значения не видели, зато видели снос»;
    # непустой — «видели и значение, и снос», и порядок больше не решает,
    # какой из двух фактов доживёт до ответа.
    if subtree_deleted is not None:
        out["subtree_deleted"] = subtree_deleted
    # Т.2: отказавший предикат объясняет пустой last_seen — без этой строки
    # «наблюдений не было» и «наблюдения были, но их разбор упал» неотличимы.
    if predicate_failures:
        out["predicate_failures"] = predicate_failures
        out["first_predicate_error"] = first_predicate_error
    # unknown_metric/candidates (только metric_threshold с неопознанным путём) — собраны
    # на setup, ДО ожидания; для известных путей и прочих kind словарь пуст — update({})
    # не меняет ответ ни на байт (BCTL-ADR-007).
    out.update(waiter.diagnostics)
    # Подсказка — по отсутствию РЕЛЕВАНТНЫХ наблюдений (note), не любых событий:
    # фоновый трафик (log.record/ui.event при активном watch-профиле) не должен
    # гасить диагноз «нужные дельты/события так и не пришли».
    if last_seen is None:
        out["hint"] = (
            "за время ожидания не было ни одного релевантного наблюдения (дельты нужного "
            "пути / события плоскости) — активна ли подписка (watch_like_gui / "
            "state_subscribe на нужный паттерн)?"
        )
    return out


# ---- Настройка предикатов по kind: (waiter, initial_check) либо error-dict ----


def setup_condition(drv: Any, kind: str, spec: Optional[Dict[str, Any]], *, scan_history: bool = False):
    """Собрать ``(waiter, initial_check)`` по ``(kind, spec)`` либо вернуть error-dict.

    Публичная точка переиспользования предикатов: живой :func:`await_condition`
    и offline-реплей (``recorder.replay_await_condition``) строят один и тот же
    предикат из одних настройщиков — без второго парсера условий. Валидация
    ``kind``/``spec`` — обучающая ошибка (error-dict), не таймаут.

    Args:
        scan_history: искать совпадение ещё и в УЖЕ НАКОПЛЕННЫХ кольцах событий, а не
            только среди новых (Task 4.2). Ставит ТОЛЬКО replay-путь: над записью
            «будущего» нет, а при дефолтном ``position='end'`` playhead уже в конце —
            ``event_matches`` не мог совпасть в принципе и всегда отдавал
            ``end_of_recording``. Живой await семантику не меняет: там «ждём новое» —
            это ровно то, что просили, а прошлое читается через ``events_page``.
    """
    if kind not in KINDS:
        return _error(f"неизвестный kind {kind!r}: ожидаю один из {list(KINDS)}")
    if not isinstance(spec, dict):
        return _error(f"spec должен быть dict, получено {type(spec).__name__}")
    if kind == "state_path":
        return _setup_state_path(drv, spec)
    if kind == "metric_threshold":
        return _setup_metric_threshold(drv, spec)
    return _setup_event_matches(spec, drv=drv, scan_history=scan_history)


def _setup_state_path(drv: Any, spec: Dict[str, Any]):
    path, value = spec.get("path"), spec.get("value")
    if not isinstance(path, str) or not path:
        return _error("state_path требует spec.path (строка-путь state-дерева)")

    def predicate(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for delta in iter_state_deltas(msg):
            delta_path = delta.get("path")
            if delta_path == path:
                new_value = delta.get("new_value")
                if new_value == MISSING_MARKER:
                    # Удаление узла — не значение, но наблюдение релевантное: диагноз
                    # «видел удаление» информативнее пустого last_seen.
                    waiter.note({"path": path, "deleted": True, "source": "delta"})
                    continue
                waiter.note({"path": path, "value": new_value, "source": "delta"})
                if new_value == value:
                    return {"path": path, "value": new_value, "source": "delta"}
                continue
            # Т.2: дельта по ЧУЖОМУ пути — релевантна, только если это удаление
            # ПРЕДКА наблюдаемого пути (всё поддерево ушло вместе с ним). Матчем
            # это НЕ считается (условие не выполнено — «удалили», а не «совпало»),
            # но last_seen обязан назвать удалённого предка, иначе таймаут отдаёт
            # пустой диагноз, хотя релевантное наблюдение БЫЛО.
            if (
                isinstance(delta_path, str)
                and delta.get("new_value") == MISSING_MARKER
                and _is_ancestor_path(delta_path, path)
            ):
                waiter.note_subtree_deletion({"path": path, "deleted": True, "ancestor": delta_path, "source": "delta"})
        return None

    def initial_check() -> Optional[Dict[str, Any]]:
        exists, current = _read_model_entry(drv, path)
        if not exists:
            return None  # отсутствие узла ≠ значение None — не матчим
        waiter.note({"path": path, "value": current, "source": "read-model"})
        return {"path": path, "value": current, "source": "read-model"} if current == value else None

    waiter = _Waiter(predicate)
    return waiter, initial_check


def _setup_metric_threshold(drv: Any, spec: Dict[str, Any]):
    path, op_name, value = spec.get("path"), spec.get("op"), spec.get("value")
    if not isinstance(path, str) or not path:
        return _error("metric_threshold требует spec.path (полный путь метрики)")
    op = _OPS.get(op_name or "")
    if op is None:
        return _error(f"неизвестный op {op_name!r}: ожидаю один из {sorted(_OPS)}")
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return _error("metric_threshold требует числовой spec.value (порог)")

    def check(candidate: Any, source: str) -> Optional[Dict[str, Any]]:
        # note ДО численного гейта: нечисловое значение по нужному пути — важнейший
        # диагноз («ты смотришь не на метрику»), его нельзя терять из last_seen.
        waiter.note({"path": path, "value": candidate, "source": source})
        if not isinstance(candidate, (int, float)) or isinstance(candidate, bool):
            return None  # не-числа порог не пересекают
        if op(candidate, value):
            return {"path": path, "value": candidate, "op": op_name, "threshold": value, "source": source}
        return None

    def predicate(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for delta in iter_state_deltas(msg):
            delta_path = delta.get("path")
            if delta_path == path:
                new_value = delta.get("new_value")
                if new_value == MISSING_MARKER:
                    waiter.note({"path": path, "deleted": True, "source": "delta"})
                    continue
                found = check(new_value, "delta")
                if found is not None:
                    return found
                continue
            # Т.2: то же требование, что у ``_setup_state_path`` — удаление ПРЕДКА
            # наблюдаемого пути. Диагноз, не пересечение порога (см. helper выше).
            if (
                isinstance(delta_path, str)
                and delta.get("new_value") == MISSING_MARKER
                and _is_ancestor_path(delta_path, path)
            ):
                waiter.note_subtree_deletion({"path": path, "deleted": True, "ancestor": delta_path, "source": "delta"})
        return None

    def initial_check() -> Optional[Dict[str, Any]]:
        exists, current = _read_model_entry(drv, path)
        return check(current, "read-model") if exists else None

    waiter = _Waiter(predicate)
    waiter.diagnostics = _unknown_metric_diagnosis(drv, path)
    return waiter, initial_check


def _setup_event_matches(spec: Dict[str, Any], *, drv: Any = None, scan_history: bool = False):
    plane, pattern = spec.get("plane"), spec.get("pattern")
    if plane == "journal":
        # Предикат живёт на subscribe, а эту плоскость наполняет опрос, не push: ждать нечего.
        return _error("event_matches не видит плоскость 'journal': читай её через events_page(plane='journal')")
    if plane not in (ALL_PLANE, *PLANES):
        offered = [ALL_PLANE, *(name for name in PLANES if name != "journal")]
        return _error(f"event_matches требует spec.plane из {offered}, получено {plane!r}")
    if not isinstance(pattern, str) or not pattern:
        return _error("event_matches требует spec.pattern (glob по command/path события)")

    def predicate(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        # Дешёвый пре-фильтр по command: не гонять полную классификацию (аллокации
        # на каждую дельту) для сообщений, которые в искомую плоскость не попадают, —
        # предикат живёт в reader-потоке и обязан быть лёгким.
        if plane != ALL_PLANE and plane not in _PLANE_CANDIDATES.get(msg.get("command"), ("other",)):
            return None
        # Тот же классификатор, что у колец B.1 — плоскость события едина всюду.
        views = [(ALL_PLANE, msg)] if plane == ALL_PLANE else _classify(msg)
        for view_plane, view in views:
            if view_plane != plane:
                continue
            targets = _match_targets(view)
            if targets:
                waiter.note({"plane": plane, "last_command": view.get("command"), "targets": targets[:3]})
            for target in targets:
                if fnmatch.fnmatchcase(target, pattern):
                    return {"plane": plane, "matched_target": target, "event": view}
        return None

    def initial_check() -> Optional[Dict[str, Any]]:
        # Live: прошлые события — через events_page; ждём только новые.
        if not scan_history or drv is None:
            return None
        # Replay (Task 4.2): «новых» событий не будет — при position='end' лента уже
        # прокручена. Ищем совпадение в уже наполненных кольцах ТЕМ ЖЕ предикатом:
        # второго парсера условий не появляется.
        return _scan_rings(drv, plane, predicate)

    waiter = _Waiter(predicate)
    return waiter, initial_check


def _scan_rings(drv: Any, plane: str, predicate: Any) -> Optional[Dict[str, Any]]:
    """Прогнать предикат по уже накопленным кольцам hub'а (для replay-инициализации).

    Читает недеструктивно и СВОИМ курсором с начала (``cursor=None``), страницами —
    чужие читатели плоскости не затрагиваются. Первое совпадение возвращается сразу.
    Kind ``event_matches`` работает над оригинальными сообщениями arrival-кольца,
    поэтому сканируем ``ALL_PLANE``: классификацию по плоскостям делает сам предикат.
    """
    cursor: Any = None
    while True:
        try:
            page = drv.events_page(ALL_PLANE, cursor=cursor, limit=500)
        except Exception:  # noqa: BLE001 — недоступные кольца не должны ронять await
            return None
        if not page.get("success", True):
            return None
        items = page.get("items") or []
        for item in items:
            event = item.get("event")
            if isinstance(event, dict):
                hit = predicate(event)
                if hit is not None:
                    return hit
        next_cursor = page.get("next_cursor")
        if not items or next_cursor == cursor:
            return None  # догнали хвост — совпадения в записи нет
        cursor = next_cursor


def _read_model_entry(drv: Any, path: str) -> tuple[bool, Any]:
    """(есть ли узел, значение) пути из telemetry read-model driver'а.

    Существование отдельно от значения: узел со значением ``None`` и отсутствие
    узла — разные состояния, «ждать value=None» не должно срабатывать на пустоте.
    Read-model хранит листья (П3): узел собирается обратно в вложенный dict
    (:func:`~backend_ctl._node_read.read_node`, лок берётся внутри него).
    """
    return read_node(drv, path)


def _unknown_metric_diagnosis(drv: Any, path: str) -> Dict[str, Any]:
    """Признак «путь метрики не опознан» для ``metric_threshold`` (BCTL-ADR-007).

    Путь считается неопознанным, если он НЕ встречался среди текущих наблюдённых путей
    read-model И не входит в трекаемые суффиксы (``BackendDriver._telemetry_is_tracked`` —
    та же проверка, что у ``telemetry_history``, второй такой в модуле нет). Возвращает
    ``{"unknown_metric": True, "candidates": [...]}`` либо пустой dict (путь опознан —
    ``out.update({})`` в :func:`await_condition` не меняет ответ ни на байт).

    Консервативно: пустой свод read-model (ничего не наблюдалось вовсе) или сбой его
    чтения — проверка ПРОПУСКАЕТСЯ, пустой dict без всякого ``unknown_metric``. Ложный
    признак на легитимной, но ещё не публиковавшейся метрике хуже его отсутствия — он
    научил бы игнорировать маркер как шумный (тот же аргумент, что для ``last_seen``).
    """
    try:
        with drv._telemetry_lock:
            observed = list(drv._telemetry_model.snapshot(""))
    except Exception:  # noqa: BLE001 — деградация read-model не должна ронять await
        return {}
    # Read-model хранит листья (П3): путь узла опознан, если он лист или префикс листа.
    # read_node здесь НЕ зовём: свой лок выше — обычный Lock, повторный захват вешает.
    prefix = path + "."
    is_known = path in observed or any(key.startswith(prefix) for key in observed)
    if not observed or drv._telemetry_is_tracked(path) or is_known:
        return {}
    # Стиль подсказки — зеркало BCTL-ADR-003 (mcp_errors.suggest_tools): тот же
    # difflib с n=3/cutoff=0.5, тот же принцип «назвать ближайшие валидные имена».
    candidates = difflib.get_close_matches(path, observed, n=3, cutoff=0.5)
    return {"unknown_metric": True, "candidates": candidates}


__all__ = ["await_condition", "setup_condition", "KINDS", "DEFAULT_AWAIT_TIMEOUT"]
