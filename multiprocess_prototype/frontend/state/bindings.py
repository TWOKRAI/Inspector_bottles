"""bindings.py — Реактивные подписки виджетов на пути StateStore.

GuiStateBindings регистрирует обратные вызовы через DataReceiverBridge.set_state_callback().
При поступлении сообщения {'data_type': 'state_delta', 'path': '...', 'value': ...}
находит все подписки с matching pattern и вызывает setter соответствующего виджета.

Fan-out подписка на УЗЕЛ (шаблон без ``**``) получает изменения и тогда, когда писатель
шлёт листовые дельты (``merge``): узел помечается грязным, а на маркере конца пачки
(``state_batch_end``) читается из read-model и отдаётся одним вызовом (Task 2.8f).

Хранение виджетов — через weakref.ref для автоматической уборки при удалении.
Авто-уборка также через сигнал widget.destroyed.
"""

from __future__ import annotations


from multiprocess_framework.modules.logger_module import get_std_logger
from multiprocess_framework.modules.state_store_module.core import (
    match_pattern,
    split_pattern,
    static_prefix,
)
from multiprocess_framework.modules.state_store_module.core.leaf_copy import project_leaves
import weakref
from dataclasses import dataclass
from typing import Any, Callable, Protocol, TYPE_CHECKING, runtime_checkable

from PySide6.QtWidgets import QWidget

from .delta_message import STATE_BATCH_END, STATE_DELTA
from .glob_match import match_glob

if TYPE_CHECKING:
    from multiprocess_prototype.frontend.bridge_impl import DataReceiverBridge

# Несовместимость виджета со значением — ожидаемая ситуация (не валим GUI), но по
# правилу 5 не глушим молча: логируем на debug, чтобы видеть при отладке биндингов.
_logger = get_std_logger(__name__)


@runtime_checkable
class _ReadModelLike(Protocol):
    """Минимальный контракт read-model для replay и сборки узла (duck-typed, для тестов-фейков).

    Совместим с ``TelemetryViewModel`` (frontend_module.state): даёт снимок
    поддерева по префиксу (``snapshot("")`` — полный снимок ``{path: value}``) и
    значение узла (``get_node``: dict из листьев, лист или ``default``).
    """

    def snapshot(self, prefix: str) -> dict[str, Any]: ...

    def get_node(self, path: str, default: Any = None) -> Any: ...


def read_leaf(bindings: GuiStateBindings | None, path: str) -> Any:
    """Прочитать один лист локального снимка между пачками, без подписки и IPC.

    Внутри callback текущей дельты используйте её значение. Модель обновляется после callback.
    """
    model = getattr(bindings, "read_model", None)
    if model is None:
        return None
    # У полной модели get читает один ключ за O(1). Минимальная модель даёт только get_node.
    get = getattr(model, "get", None)
    return get(path) if get is not None else model.get_node(path)


# ---------------------------------------------------------------------------
# Property setters — маппинг имени свойства на вызов метода виджета
# ---------------------------------------------------------------------------

# Sentinel: «reset-значение для delete не задано». Отличает «сбрасывать в None»
# (reset=None) от «не трогать виджет при удалении» (reset не передан).
_UNSET: Any = object()


class _Deleted:
    """Sentinel-тип для delete в fan-out callback (path, value). Отличает
    удаление узла от легитимного None-значения. repr — для читаемых логов."""

    _instance = None

    def __new__(cls) -> "_Deleted":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "DELETED"

    def __bool__(self) -> bool:
        return False


# Публичный sentinel: fan-out получает его как value при удалении узла.
DELETED = _Deleted()


_PROP_SETTERS: dict[str, Callable[[QWidget, Any], None]] = {
    "value": lambda w, v: w.setValue(v),  # type: ignore[attr-defined]
    "text": lambda w, v: w.setText(str(v)),  # type: ignore[attr-defined]
    "checked": lambda w, v: w.setChecked(bool(v)),  # type: ignore[attr-defined]
    "currentText": lambda w, v: w.setCurrentText(str(v)),  # type: ignore[attr-defined]
    "plainText": lambda w, v: w.setPlainText(str(v)),  # type: ignore[attr-defined]
}


# ---------------------------------------------------------------------------
# BindingHandle — дескриптор одной подписки
# ---------------------------------------------------------------------------


@dataclass
class BindingHandle:
    """Дескриптор одной подписки виджета на путь StateStore.

    Attributes:
        pattern: glob-паттерн пути, например 'processes.*.state.fps'.
        widget_ref: weakref на Qt-виджет; None если виджет уже уничтожен.
        prop: имя свойства виджета ('value', 'text', 'checked', ...).
        formatter: опциональный конвертор значения перед применением setter.
        reset: значение, применяемое к виджету при удалении узла
            (delete-дельта). _UNSET (по умолчанию) → виджет при удалении не
            трогаем (только не пушим мусор). reset=None → сбросить в None
            (через formatter/setter).
    """

    pattern: str
    widget_ref: weakref.ref
    prop: str
    formatter: Callable[[Any], Any] | None = None
    reset: Any = _UNSET


# ---------------------------------------------------------------------------
# FanoutHandle — дескриптор одной fan-out подписки
# ---------------------------------------------------------------------------


@dataclass(eq=False)
class FanoutHandle:
    """Дескриптор одной fan-out подписки (см. ``bind_fanout``).

    Сравнение — по идентичности (eq=False): два bind_fanout с одинаковыми
    аргументами дают РАЗНЫЕ хэндлы, unbind_fanout снимает ровно свою подписку.

    Attributes:
        pattern: glob-паттерн пути StateStore.
        callback: вызывается как callback(path, value) на каждую matching дельту
            и на собранный узел по маркеру конца пачки (см. ``bind_fanout``).
        owner_ref: weakref на виджет-владелец; None — подписка без владельца.
    """

    pattern: str
    callback: Callable[[str, Any], None]
    owner_ref: weakref.ref | None = None


# ---------------------------------------------------------------------------
# GuiStateBindings — менеджер подписок
# ---------------------------------------------------------------------------


class GuiStateBindings:
    """Менеджер реактивных подписок GUI-виджетов на пути StateStore.

    Занимает слот DataReceiverBridge.set_state_callback.
    Qt QueuedConnection уже обеспечен в bridge — дополнительных мьютексов
    и перекидывания на main thread не нужно.

    Использование:
        bindings = GuiStateBindings(process._bridge)
        handle = bindings.bind("processes.cam.state.fps", fps_label, "text")
        # ... позже, при необходимости:
        bindings.unbind(handle)
    """

    def __init__(
        self,
        bridge: "DataReceiverBridge",
        read_model: "_ReadModelLike | None" = None,
        ensure_subscription: Callable[[str], Any] | None = None,
        release_subscription: Callable[[str], Any] | None = None,
    ) -> None:
        """Инициализировать и занять state_callback у bridge.

        Args:
            bridge: экземпляр DataReceiverBridge (уже инициализированный).
            read_model: единый read-model состояния (``TelemetryViewModel``),
                выступающий источником late-binding-снимка. Если задан, bind()/
                bind_fanout() сразу применяют к виджету последнее известное
                значение (replay через ``read_model.snapshot("")``) — закрывает
                разрыв ленивых вкладок, созданных после прохождения разовых дельт.
                При None replay не выполняется. Единый источник снимка (вместо
                отдельного кэша) — read-model мирит запись и late-binding-чтение.
            ensure_subscription: опциональный колбэк (обычно
                StateProxy.ensure_subscription) — bind()/bind_fanout() вызывают
                его на pattern, чтобы серверная подписка гарантированно
                существовала (авто-подписка, 5.9). Закрывает класс ошибок
                «панель мертва, забыли wildcard». refcount живёт в proxy.
            release_subscription: симметричный колбэк для unbind — снимает
                ссылку на подписку (при обнулении refcount proxy отписывается).
        """
        self._ensure_subscription = ensure_subscription
        self._release_subscription = release_subscription
        self._bindings: list[BindingHandle] = []
        # Fan-out подписки (FanoutHandle) — callback(path, value) на каждую
        # дельту с matching path. В отличие от bind (один виджет), позволяет
        # подписчику динамически создавать виджеты по обнаруженным ключам
        # (например строки рантайм-воркеров processes.X.workers.*).
        self._fanouts: list[FanoutHandle] = []
        # Грязные узлы (Task 2.8f): пара (подписка, путь узла) ждёт маркера конца пачки.
        # dict, а не set: порядок вызовов — порядок первой пометки, повтор не дублирует.
        self._dirty_nodes: dict[tuple[FanoutHandle, str], None] = {}
        # Единый read-model — источник late-binding-снимка (public: секции могут
        # читать актуальное сами, напр. io_debug при выборе плагин-ноды).
        self.read_model = read_model
        bridge.set_state_callback(self._on_state_msg)

    def _replay_projection(self, pattern: str) -> list[tuple[str, Any]]:
        """Выдача из копии при привязке — КЛИЕНТСКАЯ проекция листьев на шаблон (ADR-SS-024 A3).

        Серверный replay до Task 2.8 другой: ``state_store_manager.py`` (~:464) выбрасывает
        dict-узел, а не отдаёт его целиком. Правила сойдутся после Task 2.8 (S1 + П2).
        """
        if self.read_model is None:
            return []
        try:
            snap = self.read_model.snapshot(static_prefix(pattern.strip(".")))
        except Exception:
            return []
        return project_leaves(pattern, snap)

    # ------------------------------------------------------------------
    # Авто-подписка (5.9): bind/unbind ↔ proxy.ensure/release_subscription
    # ------------------------------------------------------------------

    def _ensure(self, pattern: str) -> None:
        """Гарантировать серверную подписку на pattern (если задан колбэк)."""
        if self._ensure_subscription is None:
            return
        try:
            self._ensure_subscription(pattern)
        except Exception as exc:
            _logger.debug("bindings: ensure_subscription('%s') failed: %s", pattern, exc)

    def _release(self, pattern: str) -> None:
        """Снять ссылку на подписку pattern (если задан колбэк)."""
        if self._release_subscription is None:
            return
        try:
            self._release_subscription(pattern)
        except Exception as exc:
            _logger.debug("bindings: release_subscription('%s') failed: %s", pattern, exc)

    # ------------------------------------------------------------------
    # Публичное API
    # ------------------------------------------------------------------

    def bind(
        self,
        path: str,
        widget: QWidget,
        prop: str = "value",
        *,
        formatter: Callable[[Any], Any] | None = None,
        reset: Any = _UNSET,
    ) -> BindingHandle:
        """Подписать виджет на изменения по glob-паттерну.

        После вызова при каждом state_delta-сообщении с matching path
        будет вызван setter виджета.

        Args:
            path: glob-паттерн пути StateStore.
            widget: Qt-виджет, чьё свойство нужно обновлять.
            prop: имя свойства ('value', 'text', 'checked', 'currentText',
                  'plainText', или любой метод через getattr).
            formatter: опциональный конвертор; вызывается перед setter.
            reset: значение, применяемое при удалении узла (delete-дельта).
                По умолчанию (_UNSET) удаление не меняет виджет — но дельта
                всё равно доставлена и классифицирована (никакого мусора
                вместо sentinel MISSING в виджет не попадёт).

        Returns:
            BindingHandle — дескриптор для последующего unbind().
        """
        handle = BindingHandle(
            pattern=path,
            widget_ref=weakref.ref(widget),
            prop=prop,
            formatter=formatter,
            reset=reset,
        )
        self._bindings.append(handle)

        # Авто-подписка: серверная подписка на pattern гарантированно есть.
        self._ensure(handle.pattern)

        # Авто-уборка при уничтожении виджета Qt
        widget.destroyed.connect(lambda *_: self.unbind_widget(widget))

        # Replay: сразу применить последнее известное значение из read-model.
        # Нужно для ленивых вкладок, созданных ПОСЛЕ прохождения разовых дельт
        # (например processes.X.state.status публикуется один раз при смене статуса).
        for _cached_path, cached_value in self._replay_projection(handle.pattern):
            self._apply_to_widget(handle, cached_value)

        return handle

    def bind_fanout(
        self,
        pattern: str,
        callback: Callable[[str, Any], None],
        owner: QWidget | None = None,
    ) -> FanoutHandle:
        """Подписать fan-out callback на glob-паттерн (динамическое обнаружение).

        В отличие от ``bind`` (привязка к одному виджету), fan-out вызывает
        ``callback(path, value)`` на КАЖДУЮ дельту с matching path. Это нужно,
        когда набор ключей заранее неизвестен — например рантайм-воркеры
        ``processes.{proc}.workers.*.status``: подписчик сам решает, создать ли
        новую строку для обнаруженного воркера.

        Сразу проигрывает закэшированные значения (replay) — как ``bind``, чтобы
        ленивые панели увидели уже опубликованные ключи.

        Узел из листьев (Task 2.8f): дельта ГЛУБЖЕ шаблона без ``**``, префикс которой
        матчит шаблон, не вызывает callback сразу. На маркере конца пачки приходит один
        ``callback(путь_узла, read_model.get_node(путь_узла, DELETED))``. Нужен
        read_model. Read-model хранит только листья: узел без листьев приходит как
        ``DELETED`` (на сервере он ``{}``), пустой вложенный dict из узла пропадает.
        Узел содержит лишь то, что read-model успел получить.

        ВНИМАНИЕ: дедупа нет — повторный bind_fanout с теми же аргументами
        создаёт ВТОРУЮ подписку. Владелец жизненного цикла обязан снять старую
        через unbind_fanout(handle) / unbind_by_owner(owner).

        Args:
            pattern: glob-паттерн пути StateStore.
            callback: вызывается как callback(path, value) на каждую matching дельту.
            owner: опциональный виджет-владелец; при его destroyed подписка
                автоматически снимается (защита от dangling-callback).

        Returns:
            FanoutHandle — дескриптор для последующего unbind_fanout().
        """
        handle = FanoutHandle(
            pattern=pattern,
            callback=callback,
            owner_ref=weakref.ref(owner) if owner is not None else None,
        )
        self._fanouts.append(handle)

        # Авто-подписка на pattern fan-out (как для bind).
        self._ensure(pattern)

        if owner is not None:
            # Авто-уборка при уничтожении владельца — через идемпотентный
            # unbind_fanout: повторный вызов (после ручного unbind) безопасен.
            owner.destroyed.connect(lambda *_: self.unbind_fanout(handle))

        # Replay значений из read-model.
        for cached_path, cached_value in self._replay_projection(pattern):
            try:
                callback(cached_path, cached_value)
            except Exception:
                pass

        return handle

    def unbind_fanout(self, handle: FanoutHandle) -> None:
        """Снять конкретную fan-out подписку по дескриптору (идемпотентно).

        Args:
            handle: дескриптор, ранее возвращённый bind_fanout().
        """
        try:
            self._fanouts.remove(handle)
        except ValueError:
            return  # Уже снята — не падаем и не отпускаем подписку повторно
        self._release(handle.pattern)

    def unbind_by_owner(self, owner: QWidget) -> None:
        """Снять ВСЕ fan-out подписки данного виджета-владельца.

        Подписки без владельца (owner=None) не затрагиваются. Попутно
        выметаются хэндлы с уже умершим владельцем (weakref пуст) — их
        подписка в любом случае осиротела.

        Args:
            owner: виджет, переданный в bind_fanout(owner=...).
        """
        kept: list[FanoutHandle] = []
        removed: list[FanoutHandle] = []
        for h in self._fanouts:
            if h.owner_ref is None:
                kept.append(h)
                continue
            ref = h.owner_ref()
            if ref is None or ref is owner:
                removed.append(h)  # целевой владелец или мёртвый weakref — снять
                continue
            kept.append(h)
        self._fanouts = kept
        for h in removed:
            self._release(h.pattern)

    def unbind(self, handle: BindingHandle) -> None:
        """Удалить конкретную подписку по дескриптору.

        Args:
            handle: дескриптор, ранее возвращённый bind().
        """
        try:
            self._bindings.remove(handle)
        except ValueError:
            return  # Уже удалена — не падаем и не отпускаем подписку повторно
        self._release(handle.pattern)

    def unbind_widget(self, widget: QWidget) -> None:
        """Удалить все подписки для данного виджета.

        Вызывается автоматически по сигналу widget.destroyed,
        но может быть вызван и вручную.

        Args:
            widget: Qt-виджет, чьи подписки нужно снять.
        """
        removed = [h for h in self._bindings if h.widget_ref() is widget]
        self._bindings = [h for h in self._bindings if h.widget_ref() is not widget]
        for h in removed:
            self._release(h.pattern)

    def clear(self) -> None:
        """Снять ВСЕ подписки — и виджетные, и fan-out."""
        patterns = [h.pattern for h in self._bindings] + [h.pattern for h in self._fanouts]
        self._bindings.clear()
        self._fanouts.clear()
        for pat in patterns:
            self._release(pat)

    # ------------------------------------------------------------------
    # Внутренний callback для bridge
    # ------------------------------------------------------------------

    def _on_state_msg(self, msg_dict: dict) -> None:
        """Обработчик state-сообщений из DataReceiverBridge.

        Вызывается в Qt main thread (Qt QueuedConnection обеспечен bridge).

        Формат ожидаемого сообщения:
            {'data_type': 'state_delta', 'path': 'processes.cam.state.fps', 'value': 25.3}

        Ф5.19: принимаем также ``gui_local_metric`` — GUI-локальные метрики
        (chain_fps/latency/trace_*), измеряемые самим фронтендом и адресованные
        панели «Все процессы». Это НЕ IPC state-дельта (в топологию/стор не течёт),
        но питает те же path-биндинги — раньше маскировалось под фейковый state_delta.

        Маркер ``state_batch_end`` (Task 2.8f) отдаёт накопленные грязные узлы.
        Сообщения с другим data_type или без ключей path/value — игнорируются.

        Args:
            msg_dict: словарь сообщения.
        """
        data_type = msg_dict.get("data_type")
        if data_type == STATE_BATCH_END:
            self._flush_dirty_nodes()
            return
        # Проверяем обязательные поля
        if data_type not in (STATE_DELTA, "gui_local_metric"):
            return
        path = msg_dict.get("path")
        if path is None or "value" not in msg_dict:
            return

        value = msg_dict["value"]
        # Полный Delta (5.9): удаление узла отличается флагом deleted, а не
        # значением. При delete не пушим value (там None-заглушка envelope,
        # раньше — sentinel MISSING) в виджет: применяем reset подписки, если
        # задан; иначе виджет не трогаем (дельта всё равно доставлена).
        deleted = bool(msg_dict.get("deleted"))

        # Собираем «мёртвые» дескрипторы для последующей уборки
        dead: list[BindingHandle] = []

        for handle in self._bindings:
            # Проверяем, жив ли виджет
            if handle.widget_ref() is None:
                dead.append(handle)
                continue

            # Проверяем совпадение паттерна
            if not match_glob(handle.pattern, path):
                continue

            if deleted:
                if handle.reset is not _UNSET:
                    self._apply_to_widget(handle, handle.reset)
                # reset не задан → удаление доставлено, но виджет не трогаем
                continue

            self._apply_to_widget(handle, value)

        # Убираем мёртвые weakref-ы. ВАЖНО: отпускаем подписку (_release), иначе
        # refcount паттерна в proxy не декрементится, если reap опередил
        # widget.destroyed→unbind_widget (единственный другой release-путь) →
        # серверная подписка утекает (5.20 review #1).
        if dead:
            for d in dead:
                try:
                    self._bindings.remove(d)
                except ValueError:
                    continue
                self._release(d.pattern)

        # Fan-out: динамическое обнаружение ключей (создание строк подписчиком).
        # При delete передаём sentinel DELETED (не None), чтобы динамический
        # потребитель мог отличить удаление узла от легитимного None-значения и
        # удалить строку/запись (5.9 review #2). Прежние потребители, делающие
        # `if not isinstance(value, dict): return`, DELETED (не dict) пропускают —
        # обратная совместимость.
        fanout_value = DELETED if deleted else value
        segs = tuple(path.strip(".").split("."))
        # Узел собирается только из IPC-дельт: за ними идёт маркер, за gui_local_metric — нет.
        assemble = data_type == STATE_DELTA and self.read_model is not None
        for fanout in list(self._fanouts):
            if match_glob(fanout.pattern, path):
                # Точный путь отдаётся сейчас и снимает ожидающий вызов того же узла. Снимаем
                # ДО callback: дельта, поданная из него, обязана пометить узел заново.
                self._dirty_nodes.pop((fanout, ".".join(segs)), None)
                try:
                    fanout.callback(path, fanout_value)
                except Exception as exc:
                    _logger.debug("bindings: fan-out callback failed on %s (pattern %s): %s", path, fanout.pattern, exc)
            elif assemble:
                self._mark_dirty(fanout, segs)

    def _mark_dirty(self, fanout: FanoutHandle, segs: tuple[str, ...]) -> None:
        """Пометить узел подписки грязным, если дельта ``segs`` лежит под ним (шаблон без ``**``)."""
        pattern_segs = split_pattern(fanout.pattern.strip("."))
        depth = len(pattern_segs)
        if len(segs) <= depth or "**" in pattern_segs:
            return
        if match_pattern(pattern_segs, segs[:depth]):
            self._dirty_nodes[(fanout, ".".join(segs[:depth]))] = None

    def _flush_dirty_nodes(self) -> None:
        """Маркер конца пачки: по одному вызову на грязную пару с узлом из read-model.

        Узел читается ЗДЕСЬ, а не при дельте: read-model получает дельту после bindings.
        Набор забирается до вызовов — дельты из callback ждут следующего маркера.
        """
        dirty, self._dirty_nodes = self._dirty_nodes, {}
        for fanout, node in dirty:
            # Проверка на каждом шаге: подписку мог снять callback предыдущей пары.
            if fanout not in self._fanouts:
                continue
            try:
                fanout.callback(node, self.read_model.get_node(node, DELETED))
            except Exception as exc:
                _logger.debug("bindings: node callback failed on %s (pattern %s): %s", node, fanout.pattern, exc)

    def _apply_to_widget(self, handle: BindingHandle, value: Any) -> bool:
        """Применить значение к виджету подписки через setter.

        Общая логика для live-дельт (_on_state_msg) и replay из кэша (bind).

        Args:
            handle: дескриптор подписки.
            value: сырое значение (formatter применяется здесь).

        Returns:
            False если виджет уже уничтожен (weakref пуст), иначе True.
        """
        widget = handle.widget_ref()
        if widget is None:
            return False

        display_value = handle.formatter(value) if handle.formatter else value

        setter = _PROP_SETTERS.get(handle.prop)
        if setter is not None:
            try:
                setter(widget, display_value)
            except Exception as exc:
                _logger.debug("bindings: setter '%s' failed on %s: %s", handle.prop, handle.pattern, exc)
        else:
            # Fallback: getattr(widget, prop)(value)
            try:
                method = getattr(widget, handle.prop, None)
                if callable(method):
                    method(display_value)
            except Exception as exc:
                _logger.debug("bindings: fallback method '%s' failed on %s: %s", handle.prop, handle.pattern, exc)
        return True
