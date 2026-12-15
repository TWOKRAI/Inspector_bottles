"""Тесты для StateProxy и GuiStateProxy.

Все тесты работают без реального RouterManager — используется MockRouter.
Интеграционные тесты используют StateStoreManager напрямую.
GuiStateProxy тестируется без Qt через fallback-режим (delta_sink=None).
"""

from __future__ import annotations

from multiprocess_framework.modules.state_store_module.core.delta import MISSING, Delta
from multiprocess_framework.modules.state_store_module.manager.state_store_manager import StateStoreManager
from multiprocess_framework.modules.state_store_module.proxy.state_proxy import StateProxy
from multiprocess_framework.modules.state_store_module.proxy.gui_state_proxy import GuiStateProxy
import pytest
from ._deterministic_delivery import apply_deterministic_delivery


@pytest.fixture(autouse=True)
def _deterministic_state_delivery(monkeypatch):
    """Ф6.1: коалесцирование ON по дефолту — flush детерминированный, без тика.

    Тесты этого модуля проверяют ЧТО доставлено, а не КОГДА; расписание доставки —
    предмет ``test_delta_coalescing.py``. Подробности — в ``_deterministic_delivery``.
    """
    apply_deterministic_delivery(monkeypatch)


# ---------------------------------------------------------------------------
# MockRouter — мок RouterManager для тестов
# ---------------------------------------------------------------------------


class MockRouter:
    """Мок RouterManager для тестов StateProxy."""

    def __init__(self):
        self.sent: list[dict] = []
        self.handlers: dict[str, object] = {}
        # Для синхронных ответов: command → ответный dict
        self._sync_responses: dict[str, dict] = {}

    def send_async(self, msg, priority="normal"):
        """Сохраняет сообщение в списке sent."""
        self.sent.append(msg if isinstance(msg, dict) else msg)

    def send(self, msg) -> dict:
        """Синхронная отправка. Возвращает настроенный ответ или success."""
        self.sent.append(msg if isinstance(msg, dict) else msg)
        command = msg.get("command", "")
        if command in self._sync_responses:
            return self._sync_responses[command]
        return {"status": "success"}

    def register_message_handler(self, key, handler, **kwargs):
        """Регистрирует обработчик."""
        self.handlers[key] = handler

    def set_sync_response(self, command: str, response: dict) -> None:
        """Настроить синхронный ответ для команды (для тестов)."""
        self._sync_responses[command] = response

    def last_sent(self, command: str | None = None) -> dict | None:
        """Вернуть последнее отправленное сообщение (фильтр по command)."""
        if command is None:
            return self.sent[-1] if self.sent else None
        for msg in reversed(self.sent):
            if isinstance(msg, dict) and msg.get("command") == command:
                return msg
        return None


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------


def _make_state_changed_msg(deltas: list[Delta]) -> dict:
    """Создать IPC-сообщение state.changed из списка дельт."""
    return {
        "command": "state.changed",
        "data": {
            "deltas": [d.to_dict() for d in deltas],
        },
    }


def _make_delta(path="cameras.0.config.fps", old=MISSING, new=30, source="gui") -> Delta:
    """Создать тестовую Delta."""
    return Delta(path=path, old_value=old, new_value=new, source=source)


def _make_mock_logger(warnings_sink: list[str]):
    """Mock-logger, складывающий warning-сообщения в указанный список.

    StateProxy использует ObservableMixin, который вызывает
    `manager.warning(...)` или `manager.log_warning(...)` на переданном logger.
    Достаточно реализовать оба интерфейса.
    """

    class _Logger:
        def warning(self, msg, *args, **kwargs):
            warnings_sink.append(msg if not args else msg % args)

        def log_warning(self, msg, *args, **kwargs):
            self.warning(msg, *args, **kwargs)

        # Остальные уровни — no-op
        def info(self, *a, **kw):
            pass

        def debug(self, *a, **kw):
            pass

        def error(self, *a, **kw):
            pass

        def log_info(self, *a, **kw):
            pass

        def log_debug(self, *a, **kw):
            pass

        def log_error(self, *a, **kw):
            pass

    return _Logger()


# ===========================================================================
# Тесты StateProxy — инициализация
# ===========================================================================


class TestStateProxyInit:
    """Инициализация и базовые свойства StateProxy."""

    def test_init_default(self):
        """Создание с настройками по умолчанию."""
        proxy = StateProxy("camera_0")
        assert proxy.process_name == "camera_0"
        assert proxy.cache == {}

    def test_init_with_router(self):
        """Создание с router."""
        router = MockRouter()
        proxy = StateProxy("gui", router=router)
        assert proxy.process_name == "gui"

    def test_cache_empty_on_init(self):
        """Кэш пуст после создания."""
        proxy = StateProxy("test_process")
        assert len(proxy.cache) == 0


# ===========================================================================
# Тесты StateProxy — запись (set, merge)
# ===========================================================================


class TestStateProxyWrite:
    """Тесты методов set и merge."""

    def test_set_sends_ipc_message(self):
        """set() отправляет IPC-сообщение state.set через router."""
        router = MockRouter()
        proxy = StateProxy("camera_0", router=router)

        proxy.set("cameras.0.state.fps", 28.5)

        assert len(router.sent) == 1
        msg = router.sent[0]
        assert msg["command"] == "state.set"
        assert msg["data"]["path"] == "cameras.0.state.fps"
        assert msg["data"]["value"] == 28.5
        assert msg["data"]["source"] == "camera_0"

    def test_set_message_format(self):
        """set() формирует корректный IPC-формат сообщения."""
        router = MockRouter()
        proxy = StateProxy("camera_0", router=router)

        proxy.set("cameras.0.config.fps", 30)

        msg = router.sent[0]
        assert msg["type"] == "command"
        assert msg["sender"] == "camera_0"
        assert msg["targets"] == ["ProcessManager"]

    def test_set_no_router_no_error(self):
        """set() без router не бросает исключений."""
        proxy = StateProxy("camera_0", router=None)
        proxy.set("cameras.0.config.fps", 30)  # должно молча игнорироваться

    def test_merge_sends_ipc_message(self):
        """merge() отправляет IPC-сообщение state.merge через router."""
        router = MockRouter()
        proxy = StateProxy("recipe_engine", router=router)

        proxy.merge("cameras.0.config", {"fps": 30, "type": "usb"})

        assert len(router.sent) == 1
        msg = router.sent[0]
        assert msg["command"] == "state.merge"
        assert msg["data"]["path"] == "cameras.0.config"
        assert msg["data"]["data"] == {"fps": 30, "type": "usb"}
        assert msg["data"]["source"] == "recipe_engine"

    def test_merge_message_format(self):
        """merge() формирует корректный IPC-формат."""
        router = MockRouter()
        proxy = StateProxy("gui", router=router)

        proxy.merge("system", {"status": "ok"})

        msg = router.sent[0]
        assert msg["type"] == "command"
        assert msg["targets"] == ["ProcessManager"]


# ===========================================================================
# Тесты StateProxy — чтение (get, get_subtree)
# ===========================================================================


class TestStateProxyRead:
    """Тесты методов get и get_subtree."""

    def test_get_from_cache(self):
        """get() возвращает значение из кэша."""
        proxy = StateProxy("camera_0")
        # Наполняем кэш через on_state_changed
        delta = _make_delta(path="cameras.0.config.fps", new=30)
        proxy.on_state_changed(_make_state_changed_msg([delta]))

        result = proxy.get("cameras.0.config.fps")
        assert result == 30

    def test_get_default_when_not_in_cache_no_router(self):
        """get() с default возвращает default если нет в кэше и router=None."""
        proxy = StateProxy("camera_0", router=None)
        result = proxy.get("cameras.0.config.fps", default=25)
        assert result == 25

    def test_get_raises_keyerror_no_cache_no_router(self):
        """get() без default и без router бросает KeyError."""
        proxy = StateProxy("camera_0", router=None)
        try:
            proxy.get("cameras.0.config.fps")
            assert False, "Должна быть KeyError"
        except KeyError:
            pass

    def test_get_ipc_fallback(self):
        """get() при промахе кэша делает IPC-запрос state.get."""
        router = MockRouter()
        router.set_sync_response("state.get", {"status": "ok", "value": 42})
        proxy = StateProxy("camera_0", router=router)

        result = proxy.get("cameras.0.config.fps", default=0)

        assert result == 42
        # Проверяем что был отправлен запрос
        msg = router.last_sent("state.get")
        assert msg is not None
        assert msg["data"]["path"] == "cameras.0.config.fps"

    def test_get_ipc_fallback_uses_default_on_error(self):
        """get() использует default при ошибочном IPC-ответе."""
        router = MockRouter()
        router.set_sync_response("state.get", {"status": "error", "error": "not found"})
        proxy = StateProxy("camera_0", router=router)

        result = proxy.get("cameras.0.config.fps", default=99)
        assert result == 99

    def test_get_subtree_ipc_call(self):
        """get_subtree() отправляет IPC-запрос state.get_subtree."""
        router = MockRouter()
        router.set_sync_response(
            "state.get_subtree",
            {"status": "ok", "value": {"fps": 30, "type": "webcam"}},
        )
        proxy = StateProxy("gui", router=router)

        result = proxy.get_subtree("cameras.0.config")

        assert result == {"fps": 30, "type": "webcam"}
        msg = router.last_sent("state.get_subtree")
        assert msg is not None
        assert msg["data"]["path"] == "cameras.0.config"

    def test_get_subtree_no_router_returns_empty(self):
        """get_subtree() без router возвращает пустой dict."""
        proxy = StateProxy("camera_0", router=None)
        result = proxy.get_subtree("cameras.0")
        assert result == {}


# ===========================================================================
# Тесты StateProxy — подписки
# ===========================================================================


class TestStateProxySubscribe:
    """Тесты методов subscribe и unsubscribe."""

    def test_subscribe_sends_ipc(self):
        """subscribe() отправляет state.subscribe в IPC."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "test-sub-1"})
        proxy = StateProxy("camera_0", router=router)

        def callback(deltas):
            pass

        sub_id = proxy.subscribe("cameras.0.config.*", callback)

        assert sub_id == "test-sub-1"
        msg = router.last_sent("state.subscribe")
        assert msg is not None
        assert msg["data"]["pattern"] == "cameras.0.config.*"
        assert msg["data"]["subscriber"] == "camera_0"

    def test_subscribe_exclude_self_true(self):
        """subscribe(exclude_self=True) → exclude_sources содержит имя процесса."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "sub-1"})
        proxy = StateProxy("camera_0", router=router)

        proxy.subscribe("cameras.**", lambda d: None, exclude_self=True)

        msg = router.last_sent("state.subscribe")
        assert "camera_0" in msg["data"]["exclude_sources"]

    def test_subscribe_exclude_self_false(self):
        """subscribe(exclude_self=False) → exclude_sources пуст."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "sub-1"})
        proxy = StateProxy("camera_0", router=router)

        proxy.subscribe("cameras.**", lambda d: None, exclude_self=False)

        msg = router.last_sent("state.subscribe")
        assert msg["data"]["exclude_sources"] == []

    def test_subscribe_returns_sub_id(self):
        """subscribe() возвращает sub_id."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "my-sub-id"})
        proxy = StateProxy("gui", router=router)

        sub_id = proxy.subscribe("cameras.*", lambda d: None)
        assert sub_id == "my-sub-id"

    def test_subscribe_no_router_returns_local_id(self):
        """subscribe() без router возвращает локально сгенерированный sub_id."""
        proxy = StateProxy("camera_0", router=None)
        sub_id = proxy.subscribe("cameras.*", lambda d: None)
        assert isinstance(sub_id, str)
        assert len(sub_id) > 0

    def test_subscribe_warns_on_server_error(self):
        """Если сервер вернул error — выдаём warning, sub_id всё равно создаётся локально."""
        warnings: list[str] = []
        logger = _make_mock_logger(warnings)
        router = MockRouter()
        router.set_sync_response(
            "state.subscribe",
            {"status": "error", "error": "broken"},
        )
        proxy = StateProxy("camera_0", router=router, logger=logger)
        sub_id = proxy.subscribe("cameras.*", lambda d: None)
        assert isinstance(sub_id, str) and len(sub_id) > 0
        assert any("cameras.*" in w for w in warnings), warnings

    def test_subscribe_warns_on_missing_sub_id(self):
        """Сервер ответил ok, но без sub_id — тоже warning (контракт нарушен)."""
        warnings: list[str] = []
        logger = _make_mock_logger(warnings)
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok"})  # без sub_id
        proxy = StateProxy("camera_0", router=router, logger=logger)
        proxy.subscribe("cameras.*", lambda d: None)
        assert any("sub_id" in w for w in warnings), warnings

    def test_subscribe_warns_on_none_response(self):
        """router.send вернул None — warning «не подтверждена сервером»."""
        warnings: list[str] = []
        logger = _make_mock_logger(warnings)
        router = MockRouter()

        # Отвечаем явно None для state.subscribe
        def _send_returning_none(msg):
            router.sent.append(msg)
            return None

        router.send = _send_returning_none  # type: ignore[method-assign]
        proxy = StateProxy("camera_0", router=router, logger=logger)
        proxy.subscribe("cameras.*", lambda d: None)
        assert any("response=None" in w or "не подтверждена" in w for w in warnings), warnings

    def test_unsubscribe_sends_ipc(self):
        """unsubscribe() отправляет state.unsubscribe в IPC."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "sub-1"})
        proxy = StateProxy("camera_0", router=router)

        proxy.subscribe("cameras.*", lambda d: None)
        router.sent.clear()

        proxy.unsubscribe("sub-1")

        msg = router.last_sent("state.unsubscribe")
        assert msg is not None
        assert msg["data"]["sub_id"] == "sub-1"

    def test_unsubscribe_removes_local_callback(self):
        """unsubscribe() удаляет локальный callback."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "sub-1"})
        proxy = StateProxy("camera_0", router=router)

        called = []
        proxy.subscribe("cameras.*", lambda d: called.append(d))

        # Отписываемся
        proxy.unsubscribe("sub-1")

        # Имитируем state.changed — callback не должен вызваться
        delta = _make_delta()
        proxy.on_state_changed(_make_state_changed_msg([delta]))
        assert called == []


# ===========================================================================
# Тесты StateProxy — обработка входящих
# ===========================================================================


class TestStateProxyOnStateChanged:
    """Тесты on_state_changed: кэш + callbacks."""

    def test_on_state_changed_updates_cache(self):
        """on_state_changed() обновляет кэш из дельт."""
        proxy = StateProxy("camera_0")
        delta = _make_delta(path="cameras.0.config.fps", new=30)
        proxy.on_state_changed(_make_state_changed_msg([delta]))

        assert proxy.cache["cameras.0.config.fps"] == 30

    def test_on_state_changed_multiple_deltas(self):
        """on_state_changed() обрабатывает несколько дельт."""
        proxy = StateProxy("camera_0")
        deltas = [
            _make_delta(path="cameras.0.config.fps", new=30),
            _make_delta(path="cameras.0.config.type", new="webcam"),
        ]
        proxy.on_state_changed(_make_state_changed_msg(deltas))

        assert proxy.cache["cameras.0.config.fps"] == 30
        assert proxy.cache["cameras.0.config.type"] == "webcam"

    def test_on_state_changed_delete_removes_from_cache(self):
        """on_state_changed() с MISSING new_value удаляет из кэша."""
        proxy = StateProxy("camera_0")

        # Сначала добавляем в кэш
        create_delta = _make_delta(path="cameras.0.config.fps", new=30)
        proxy.on_state_changed(_make_state_changed_msg([create_delta]))
        assert "cameras.0.config.fps" in proxy.cache

        # Теперь удаляем
        delete_delta = Delta(
            path="cameras.0.config.fps",
            old_value=30,
            new_value=MISSING,
            source="gui",
        )
        proxy.on_state_changed(_make_state_changed_msg([delete_delta]))
        assert "cameras.0.config.fps" not in proxy.cache

    def test_on_state_changed_invokes_callback(self):
        """on_state_changed() вызывает зарегистрированные callbacks."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "sub-1"})
        proxy = StateProxy("camera_0", router=router)

        received: list[list[Delta]] = []
        proxy.subscribe("cameras.**", lambda deltas: received.append(deltas))

        delta = _make_delta()
        proxy.on_state_changed(_make_state_changed_msg([delta]))

        assert len(received) == 1
        assert received[0][0].path == "cameras.0.config.fps"

    def test_on_state_changed_empty_msg_no_error(self):
        """on_state_changed() с пустым/невалидным msg не бросает исключений."""
        proxy = StateProxy("camera_0")
        proxy.on_state_changed({})  # без data — молча игнорируется
        proxy.on_state_changed({"data": {}})  # без deltas — молча игнорируется
        proxy.on_state_changed({"data": {"deltas": []}})  # пустые deltas

    def test_on_state_changed_callback_exception_no_crash(self):
        """Исключение в callback не ломает обработку остальных."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "sub-1"})
        proxy = StateProxy("camera_0", router=router)

        called_after = []

        def bad_callback(deltas):
            raise RuntimeError("плохой callback")

        def good_callback(deltas):
            called_after.append(deltas)

        # Добавляем два callback
        proxy._callbacks["sub-1"] = [bad_callback, good_callback]
        proxy._sub_ids.append("sub-1")

        delta = _make_delta()
        # Не должно бросить исключение
        proxy.on_state_changed(_make_state_changed_msg([delta]))

        # good_callback всё равно был вызван
        assert len(called_after) == 1


# ===========================================================================
# Тесты StateProxy — фильтрация callbacks по pattern подписки
# ===========================================================================


class TestStateProxyCallbackFiltering:
    """Каждый callback получает ТОЛЬКО дельты, чьи path матчат его pattern."""

    @staticmethod
    def _make_proxy_with_subs(*patterns: str) -> tuple[StateProxy, MockRouter, dict]:
        """Создать StateProxy с подписками на указанные patterns.

        Возвращает (proxy, router, received) — received: pattern -> list[list[Delta]].
        """
        router = MockRouter()
        proxy = StateProxy("camera_0", router=router)
        received: dict[str, list[list[Delta]]] = {p: [] for p in patterns}

        for i, pattern in enumerate(patterns):
            sub_id = f"sub-{i}"
            router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": sub_id})
            proxy.subscribe(pattern, lambda d, p=pattern: received[p].append(d))

        return proxy, router, received

    def test_callback_receives_only_matching_deltas(self):
        """Callback с pattern 'cameras.0.*' не должен получать дельты renderer.*"""
        proxy, _router, received = self._make_proxy_with_subs("cameras.0.*", "renderer.*")

        deltas = [
            _make_delta(path="cameras.0.fps", new=30),
            _make_delta(path="renderer.alpha", new=0.5),
        ]
        proxy.on_state_changed(_make_state_changed_msg(deltas))

        # cameras.0.* видит только cameras.0.fps
        assert len(received["cameras.0.*"]) == 1
        assert [d.path for d in received["cameras.0.*"][0]] == ["cameras.0.fps"]

        # renderer.* видит только renderer.alpha
        assert len(received["renderer.*"]) == 1
        assert [d.path for d in received["renderer.*"][0]] == ["renderer.alpha"]

    def test_callback_not_called_when_no_match(self):
        """Callback не вызывается, если в пакете нет дельт под его pattern."""
        proxy, _router, received = self._make_proxy_with_subs("renderer.*")

        # Только cameras.* — для renderer.* совпадений нет
        proxy.on_state_changed(_make_state_changed_msg([_make_delta(path="cameras.0.fps", new=30)]))

        assert received["renderer.*"] == []

    def test_double_star_pattern_matches_all(self):
        """Pattern '**' (или 'cameras.**') совпадает со всеми вложенными путями."""
        proxy, _router, received = self._make_proxy_with_subs("cameras.**")

        deltas = [
            _make_delta(path="cameras.0.config.fps", new=30),
            _make_delta(path="cameras.1.state.actual_fps", new=29.7),
            _make_delta(path="renderer.alpha", new=0.5),
        ]
        proxy.on_state_changed(_make_state_changed_msg(deltas))

        # cameras.** ловит обе cameras-дельты, не ловит renderer
        assert len(received["cameras.**"]) == 1
        paths = [d.path for d in received["cameras.**"][0]]
        assert paths == ["cameras.0.config.fps", "cameras.1.state.actual_fps"]

    def test_legacy_callback_without_pattern_receives_all(self):
        """Если pattern для sub_id не сохранён (ручная регистрация) — без фильтрации.

        Это сохраняет совместимость с тестами и сценариями, где callbacks
        добавляются напрямую в _callbacks (см. test_on_state_changed_callback_exception).
        """
        proxy = StateProxy("camera_0")
        received: list[list[Delta]] = []
        proxy._callbacks["manual-sub"] = [lambda d: received.append(d)]
        # Намеренно НЕ заполняем _sub_patterns

        deltas = [
            _make_delta(path="cameras.0.fps", new=30),
            _make_delta(path="renderer.alpha", new=0.5),
        ]
        proxy.on_state_changed(_make_state_changed_msg(deltas))

        # Без pattern — callback получил все дельты (legacy-режим)
        assert len(received) == 1
        assert len(received[0]) == 2


# ===========================================================================
# Тесты StateProxy — lifecycle
# ===========================================================================


class TestStateProxyLifecycle:
    """Тесты shutdown."""

    def test_shutdown_sends_unsubscribe_all(self):
        """shutdown() отправляет state.unsubscribe_all в IPC."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "sub-1"})
        proxy = StateProxy("camera_0", router=router)

        proxy.subscribe("cameras.*", lambda d: None)
        router.sent.clear()

        proxy.shutdown()

        msg = router.last_sent("state.unsubscribe_all")
        assert msg is not None
        assert msg["data"]["subscriber"] == "camera_0"

    def test_shutdown_clears_callbacks(self):
        """shutdown() очищает локальный реестр callbacks."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "sub-1"})
        proxy = StateProxy("camera_0", router=router)

        proxy.subscribe("cameras.*", lambda d: None)
        assert len(proxy._callbacks) == 1

        proxy.shutdown()
        assert len(proxy._callbacks) == 0
        assert len(proxy._sub_ids) == 0

    def test_shutdown_no_router_no_error(self):
        """shutdown() без router не бросает исключений."""
        proxy = StateProxy("camera_0", router=None)
        proxy.shutdown()  # должно молча работать


# ===========================================================================
# Тесты GuiStateProxy
# ===========================================================================


class TestGuiStateProxy:
    """Тесты GuiStateProxy в fallback-режиме (без Qt)."""

    def test_gui_proxy_init(self):
        """GuiStateProxy создаётся без ошибок."""
        proxy = GuiStateProxy("gui", router=None, delta_sink=None)
        assert proxy.process_name == "gui"

    def test_gui_proxy_inherits_state_proxy(self):
        """GuiStateProxy является подклассом StateProxy."""
        proxy = GuiStateProxy("gui")
        assert isinstance(proxy, StateProxy)

    def test_gui_proxy_fallback_calls_callback(self):
        """GuiStateProxy без delta_sink вызывает локальные callbacks напрямую (fallback)."""
        proxy = GuiStateProxy("gui", router=None, delta_sink=None)

        received: list[list[Delta]] = []
        # Добавляем callback вручную (без IPC subscribe)
        proxy._callbacks["test-sub"] = [lambda d: received.append(d)]

        delta = _make_delta()
        proxy.on_state_changed(_make_state_changed_msg([delta]))

        assert len(received) == 1
        assert received[0][0].path == "cameras.0.config.fps"

    def test_gui_proxy_delta_sink_receives_deltas(self):
        """GuiStateProxy с delta_sink передаёт дельты в sink (не в локальные callbacks)."""
        sink_deltas: list[list[Delta]] = []
        local_called: list = []
        proxy = GuiStateProxy("gui", router=None, delta_sink=lambda d: sink_deltas.append(d))
        # Локальный callback не должен вызываться, когда задан delta_sink
        proxy._callbacks["test-sub"] = [lambda d: local_called.append(d)]

        delta = _make_delta(path="system.status", new="running")
        proxy.on_state_changed(_make_state_changed_msg([delta]))

        assert len(sink_deltas) == 1
        assert sink_deltas[0][0].path == "system.status"
        assert local_called == []
        # кэш обновлён независимо от пути доставки
        assert proxy.cache["system.status"] == "running"

    def test_gui_proxy_updates_cache(self):
        """GuiStateProxy обновляет кэш в on_state_changed."""
        proxy = GuiStateProxy("gui", router=None)

        delta = _make_delta(path="system.status", new="running")
        proxy.on_state_changed(_make_state_changed_msg([delta]))

        assert proxy.cache["system.status"] == "running"

    def test_gui_proxy_set_inherited(self):
        """GuiStateProxy наследует set() от StateProxy."""
        router = MockRouter()
        proxy = GuiStateProxy("gui", router=router)

        proxy.set("cameras.0.config.fps", 30)

        msg = router.last_sent("state.set")
        assert msg is not None
        assert msg["data"]["value"] == 30

    def test_gui_proxy_subscribe_inherited(self):
        """GuiStateProxy наследует subscribe() от StateProxy."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "gui-sub-1"})
        proxy = GuiStateProxy("gui", router=router)

        sub_id = proxy.subscribe("cameras.**", lambda d: None)
        assert sub_id == "gui-sub-1"

    def test_gui_proxy_shutdown_inherited(self):
        """GuiStateProxy наследует shutdown() от StateProxy."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "gui-sub-1"})
        proxy = GuiStateProxy("gui", router=router)

        proxy.subscribe("cameras.*", lambda d: None)
        router.sent.clear()

        proxy.shutdown()

        msg = router.last_sent("state.unsubscribe_all")
        assert msg is not None


# ===========================================================================
# Интеграционные тесты: StateProxy + StateStoreManager
# ===========================================================================


class TestStateProxyIntegration:
    """Интеграционные тесты: proxy <-> manager в одном процессе."""

    @pytest.fixture
    def pair(self):
        """Связка proxy + manager с общим MockRouter; shutdown() гарантирован teardown'ом."""
        router = MockRouter()
        mgr = StateStoreManager(router=router)
        mgr.initialize()
        proxy = StateProxy("camera_0", router=router)
        yield proxy, mgr, router
        mgr.shutdown()

    def test_proxy_set_reaches_manager(self, pair):
        """proxy.set() → manager.handle_state_set() → значение в TreeStore."""
        proxy, mgr, router = pair

        proxy.set("cameras.0.config.fps", 30)

        # Получаем сообщение и скармливаем менеджеру
        msg = router.last_sent("state.set")
        assert msg is not None
        result = mgr.handle_state_set(msg)
        assert result["status"] == "ok"
        assert mgr.store.get("cameras.0.config.fps") == 30

    def test_proxy_subscribe_and_receive_change(self, pair):
        """Полный цикл: subscribe → set → state.changed → on_state_changed."""
        proxy, mgr, router = pair

        received: list[list[Delta]] = []

        # Подписываемся через менеджер напрямую (симулируем IPC)
        sub_result = mgr.handle_state_subscribe(
            {
                "data": {
                    "pattern": "cameras.**",
                    "subscriber": "camera_0",
                    "exclude_sources": [],
                },
            }
        )
        assert sub_result["status"] == "ok"
        sub_id = sub_result["sub_id"]

        # Регистрируем callback локально
        proxy._callbacks[sub_id] = [lambda d: received.append(d)]
        proxy._sub_ids.append(sub_id)

        # Кто-то устанавливает значение
        mgr.handle_state_set(
            {
                "data": {"path": "cameras.0.config.fps", "value": 28, "source": "gui"},
            }
        )

        # Manager отправил state.changed — находим его и передаём proxy
        state_changed_msg = router.last_sent("state.changed")
        assert state_changed_msg is not None
        assert state_changed_msg["targets"] == ["camera_0"]

        proxy.on_state_changed(state_changed_msg)

        # Проверяем что callback вызван и кэш обновлён
        assert len(received) == 1
        assert received[0][0].path == "cameras.0.config.fps"
        assert proxy.cache["cameras.0.config.fps"] == 28

    def test_proxy_cache_updated_on_state_changed(self, pair):
        """proxy.on_state_changed() обновляет кэш корректно."""
        proxy, mgr, router = pair

        # Подписываем camera_0 через менеджер
        mgr.handle_state_subscribe(
            {
                "data": {
                    "pattern": "system.**",
                    "subscriber": "camera_0",
                    "exclude_sources": [],
                },
            }
        )

        # Изменение состояния
        mgr.handle_state_set(
            {
                "data": {"path": "system.status", "value": "running", "source": "manager"},
            }
        )

        # Находим state.changed и передаём proxy
        msg = router.last_sent("state.changed")
        proxy.on_state_changed(msg)

        assert proxy.cache["system.status"] == "running"


# ---------------------------------------------------------------------------
# ensure_subscription / release_subscription (refcount, 5.9)
# ---------------------------------------------------------------------------


def _count_sent(router: "MockRouter", command: str) -> int:
    return sum(1 for m in router.sent if isinstance(m, dict) and m.get("command") == command)


class TestEnsureSubscription:
    """Идемпотентная подписка с refcount — дедуп по паттерну."""

    def test_ensure_creates_one_server_subscription(self):
        """Два ensure на один pattern → ровно один state.subscribe.

        0.2: ensure_subscription теперь fire-and-forget (sync=False) — серверный
        sub_id из ответа НЕ адоптируется (ответа не ждём), sub_id локальный. Но
        дедуп по паттерну сохранён: второй ensure не шлёт второй subscribe.
        """
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "srv-1"})
        proxy = StateProxy("cam", router=router)

        s1 = proxy.ensure_subscription("processes.**")
        s2 = proxy.ensure_subscription("processes.**")

        assert s1 == s2  # дедуп: один и тот же (локальный) sub_id
        assert _count_sent(router, "state.subscribe") == 1
        assert proxy._pattern_refcount["processes.**"] == 2

    def test_ensure_dedup_returns_same_sub_id_no_router(self):
        """router=None: повторный ensure возвращает тот же локальный sub_id."""
        proxy = StateProxy("cam", router=None)
        s1 = proxy.ensure_subscription("a.b.*")
        s2 = proxy.ensure_subscription("a.b.*")
        assert s1 == s2
        assert proxy._pattern_refcount["a.b.*"] == 2

    def test_release_decrements_then_unsubscribes(self):
        """release снимает серверную подписку только при обнулении refcount."""
        router = MockRouter()
        router.set_sync_response("state.subscribe", {"status": "ok", "sub_id": "srv-1"})
        proxy = StateProxy("cam", router=router)

        proxy.ensure_subscription("processes.**")
        proxy.ensure_subscription("processes.**")

        assert proxy.release_subscription("processes.**") is False  # 2 → 1
        assert _count_sent(router, "state.unsubscribe") == 0

        assert proxy.release_subscription("processes.**") is True  # 1 → 0
        assert _count_sent(router, "state.unsubscribe") == 1
        assert "processes.**" not in proxy._pattern_sub_id
        assert "processes.**" not in proxy._pattern_refcount

    def test_release_unknown_pattern_is_noop(self):
        router = MockRouter()
        proxy = StateProxy("cam", router=router)
        assert proxy.release_subscription("never.subscribed") is False
        assert _count_sent(router, "state.unsubscribe") == 0

    def test_ensure_multiple_callbacks_all_invoked_once(self):
        """Оба callback'а одной ensure-подписки вызываются, дельта доставлена один раз."""
        proxy = StateProxy("cam", router=None)
        seen1: list = []
        seen2: list = []
        proxy.ensure_subscription("processes.*.state.fps", seen1.append)
        proxy.ensure_subscription("processes.*.state.fps", seen2.append)

        delta = Delta(
            path="processes.cam.state.fps",
            old_value=10,
            new_value=30,
            source="other",
        )
        proxy.on_state_changed({"data": {"deltas": [delta.to_dict()]}})

        assert len(seen1) == 1
        assert len(seen2) == 1
        assert seen1[0][0].new_value == 30

    def test_ensure_without_callback_subscribes_safely(self):
        """ensure без callback — серверная подписка есть, доставка не падает."""
        proxy = StateProxy("cam", router=None)
        sub_id = proxy.ensure_subscription("processes.**")
        assert sub_id in proxy._sub_ids
        delta = Delta(path="processes.cam.state.fps", old_value=1, new_value=2, source="x")
        proxy.on_state_changed({"data": {"deltas": [delta.to_dict()]}})  # не бросает

    def test_direct_unsubscribe_clears_refcount_registry(self):
        """Прямой unsubscribe ensure-подписки чистит pattern-реестр (нет висяка)."""
        proxy = StateProxy("cam", router=None)
        sub_id = proxy.ensure_subscription("a.**")
        proxy.unsubscribe(sub_id)
        assert "a.**" not in proxy._pattern_sub_id
        assert "a.**" not in proxy._pattern_refcount

    def test_shutdown_clears_refcount_registry(self):
        proxy = StateProxy("cam", router=None)
        proxy.ensure_subscription("a.**")
        proxy.shutdown()
        assert proxy._pattern_sub_id == {}


# ===========================================================================
# Тесты watch-from-revision + resync (Ф4.9b, ADR-SS-014/015)
# ===========================================================================


def _make_state_changed_msg_rev(deltas: list[Delta], revision: int) -> dict:
    """Как _make_state_changed_msg, но с data.revision (Ф4.9a envelope)."""
    return {
        "command": "state.changed",
        "data": {
            "deltas": [d.to_dict() for d in deltas],
            "revision": revision,
        },
    }


class TestStateProxyRevisionGapDetection:
    """_check_and_handle_revision_gap — детект разрыва без реального router."""

    def test_fail_open_when_revision_absent(self):
        """Пакет без data.revision (старый отправитель) — gap-проверка пропущена."""
        proxy = StateProxy("cam", router=None)
        delta = _make_delta(new=30)
        proxy.on_state_changed(_make_state_changed_msg([delta]))  # без revision
        assert proxy._last_revision is None
        assert proxy.get("cameras.0.config.fps") == 30  # обычная обработка прошла

    def test_first_message_sets_baseline_without_gap(self):
        """Первый пакет с revision — база отсчёта, не считается разрывом."""
        proxy = StateProxy("cam", router=None)
        delta = _make_delta(new=30)
        proxy.on_state_changed(_make_state_changed_msg_rev([delta], revision=5))
        assert proxy._last_revision == 5
        assert proxy.get("cameras.0.config.fps") == 30

    def test_sequential_revisions_no_gap(self):
        """revision N, затем N+1 — нормальная последовательность, без resync."""
        router = MockRouter()
        proxy = StateProxy("cam", router=router)
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=10)], revision=1))
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=20)], revision=2))
        assert proxy._last_revision == 2
        assert proxy.get("cameras.0.config.fps") == 20
        # Разрыва не было → resync (state.get_subtree с 'paths') не вызывался.
        assert router.last_sent("state.get_subtree") is None

    def test_gap_triggers_resync_no_router_is_safe(self):
        """Разрыв без router — _resync() no-op, не бросает исключение.

        Изменено ревью Ф4.9 (MED-4, 2026-07-11): раньше _last_revision
        обновлялась ТОЛЬКО при УСПЕШНОМ resync — при router=None (resync
        физически невозможен) revision навсегда замирала на 1, и КАЖДЫЙ
        следующий пакет считался бы новым разрывом (перманентная блокировка
        детекции). Теперь _last_revision продвигается по факту доставленного
        пакета НЕЗАВИСИМО от исхода resync (пакет уже применён — инвариант
        (б)); resync — best-effort подстраховка, а не условие прогресса.
        """
        proxy = StateProxy("cam", router=None)
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=10)], revision=1))
        # Прыжок с 1 на 5 — разрыв. Без router просто нет ресинка, но пакет применён.
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=50)], revision=5))
        assert proxy.get("cameras.0.config.fps") == 50  # пакет применён несмотря на разрыв
        assert proxy._last_revision == 5  # продвинулась — нет перманентной блокировки


class TestStateProxyResync:
    """_resync() — конвергенция кэша через существующий канал state.get_subtree."""

    def test_gap_triggers_resync_via_get_subtree_paths(self):
        """Разрыв revision → StateProxy шлёт state.get_subtree с data.paths=подписки."""
        router = MockRouter()
        router.set_sync_response(
            "state.get_subtree",
            {"status": "ok", "value": {"cameras": {"0": {"config": {"fps": 99}}}}, "revision": 5},
        )
        proxy = StateProxy("cam", router=router)
        proxy.subscribe("cameras.0.**", lambda _d: None, exclude_self=False)

        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=10)], revision=1))
        # Разрыв: пришла revision=5 при ожидаемой revision=2.
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=99)], revision=5))

        resync_req = router.last_sent("state.get_subtree")
        assert resync_req is not None
        assert resync_req["data"]["paths"] == ["cameras.0.**"]

    def test_gap_resync_converges_cache_to_server_value(self):
        """После resync кэш содержит значение ИЗ СНАПШОТА сервера (не из пропущенного пакета)."""
        router = MockRouter()
        router.set_sync_response(
            "state.get_subtree",
            {"status": "ok", "value": {"cameras": {"0": {"config": {"fps": 77}}}}, "revision": 9},
        )
        proxy = StateProxy("cam", router=router)
        proxy.subscribe("cameras.0.**", lambda _d: None, exclude_self=False)

        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=10)], revision=1))
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=999)], revision=9))

        # Кэш взял значение из resync-снапшота (77), а не из "разорванного" пакета (999).
        assert proxy.get("cameras.0.config.fps") == 77
        assert proxy._last_revision == 9

    def test_gap_resync_removes_stale_deleted_path(self):
        """Resync убирает из кэша путь, отсутствующий в свежем снапшоте (был удалён на сервере)."""
        router = MockRouter()
        router.set_sync_response(
            "state.get_subtree",
            {"status": "ok", "value": {"cameras": {"0": {}}}, "revision": 4},
        )
        proxy = StateProxy("cam", router=router)
        proxy.subscribe("cameras.0.**", lambda _d: None, exclude_self=False)

        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=10)], revision=1))
        assert proxy.get("cameras.0.config.fps") == 10

        # Разрыв → resync; в свежем снапшоте fps уже нет (удалён на сервере).
        other_delta = _make_delta(path="cameras.0.state.status", new="idle")
        proxy.on_state_changed(_make_state_changed_msg_rev([other_delta], revision=4))

        # Путь удалён именно из КЭША (а не просто недоступен из-за IPC fallback).
        assert "cameras.0.config.fps" not in proxy.cache

    def test_resync_failure_still_advances_revision_no_permanent_lockout(self):
        """MED-4 (ревью 2026-07-11, было признано багом): неудачный resync
        БОЛЬШЕ НЕ замораживает _last_revision навсегда.

        Раньше (test_resync_failure_leaves_last_revision_unchanged) —
        _last_revision оставалась на 1 при неудаче resync, из-за чего
        КАЖДЫЙ следующий пакет снова считался разрывом и порождал ещё один
        (тоже неудачный) resync — перманентная блокировка progress'а. Теперь:
        пакет применяется к кэшу и доставляется в callback НЕЗАВИСИМО от
        исхода resync (fail-open, инвариант (б)), _last_revision продвигается
        до revision пришедшего пакета — блокировки нет, а следующий пакет с
        нормальным продолжением revision не считается новым разрывом.
        """
        router = MockRouter()
        router.set_sync_response("state.get_subtree", {"status": "error", "error": "boom"})
        received: list[list[Delta]] = []
        proxy = StateProxy("cam", router=router)
        proxy.subscribe("cameras.0.**", lambda deltas: received.append(deltas), exclude_self=False)

        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=10)], revision=1))
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=999)], revision=9))

        assert proxy._last_revision == 9  # продвинулась несмотря на неудачный resync
        assert proxy.get("cameras.0.config.fps") == 999  # пакет применён (fail-open)
        assert received and received[-1][0].new_value == 999  # callback вызван, не проглочен

        # Следующий пакет — нормальное продолжение (revision=10 после 9) — НЕ разрыв,
        # доказывает отсутствие перманентной блокировки detection'а.
        received.clear()
        sent_before = len(router.sent)
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=1000)], revision=10))
        assert proxy._last_revision == 10
        assert received and received[-1][0].new_value == 1000
        assert len(router.sent) == sent_before  # никакого нового resync

    def test_resync_no_op_without_patterns(self):
        """_resync([]) — нет активных подписок, нечего ресинкать, no-op."""
        router = MockRouter()
        proxy = StateProxy("cam", router=router)
        proxy._resync([])
        assert router.last_sent("state.get_subtree") is None
        assert proxy._pattern_refcount == {}


# ===========================================================================
# Ревью Ф4.9 2026-07-11: HIGH-1 (multi-leaf merge ложный разрыв), HIGH-2 +
# инвариант (б) (дельты доставленного пакета никогда не проглатываются из-за
# resync), MED-3 (устаревший в-полёте пакет). Модель диапазона
# [first_revision, revision] — см. _advance_revision_and_maybe_resync.
# ===========================================================================


class TestStateProxyMultiLeafMergeContinuity:
    """HIGH-1: envelope с first_revision, стыкующимся с last+1, — НЕ разрыв,
    даже если max(revision) пакета > last+1 (merge на 2+ листа)."""

    def test_multi_leaf_merge_envelope_not_treated_as_gap(self):
        router = MockRouter()
        proxy = StateProxy("cam", router=router)
        proxy.subscribe("cameras.0.**", lambda _d: None, exclude_self=False)

        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=1)], revision=4))

        # Эмулируем пакет из merge() на 2 листа: first_revision=5, revision=6.
        merge_deltas = [
            Delta(
                path="cameras.0.config.fps",
                old_value=MISSING,
                new_value=5,
                source="camera_0",
                revision=5,
            ),
            Delta(
                path="cameras.0.config.type",
                old_value=MISSING,
                new_value="usb",
                source="camera_0",
                revision=6,
            ),
        ]
        msg = {
            "command": "state.changed",
            "data": {
                "deltas": [d.to_dict() for d in merge_deltas],
                "revision": 6,
                "first_revision": 5,
            },
        }
        proxy.on_state_changed(msg)

        assert router.last_sent("state.get_subtree") is None  # НЕ было resync
        assert proxy._last_revision == 6
        assert proxy.get("cameras.0.config.fps") == 5
        assert proxy.get("cameras.0.config.type") == "usb"

    def test_multi_leaf_merge_missing_first_revision_falls_back_to_old_behavior(self):
        """Обратная совместимость: пакет без first_revision (старый отправитель) —
        деградирует к сравнению только по envelope revision (как до фикса)."""
        router = MockRouter()
        router.set_sync_response("state.get_subtree", {"status": "ok", "value": {}, "revision": 6})
        proxy = StateProxy("cam", router=router)
        proxy.subscribe("cameras.0.**", lambda _d: None, exclude_self=False)

        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=1)], revision=4))
        # Без first_revision в конверте — used envelope_revision как fallback.
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=6)], revision=6))

        # first_revision по умолчанию == envelope_revision(6) > expected(5) → разрыв.
        assert router.last_sent("state.get_subtree") is not None


class TestStateProxyInvariantBDeltasAlwaysDelivered:
    """Инвариант (б), ревью 2026-07-11: дельты ДОСТАВЛЕННОГО пакета ВСЕГДА
    доходят до callbacks/delta_sink — resync ДОПОЛНЯЕТ, а не ЗАМЕНЯЕТ доставку."""

    def test_gap_packet_deltas_still_delivered_to_callbacks(self):
        router = MockRouter()
        router.set_sync_response(
            "state.get_subtree",
            {"status": "ok", "value": {"cameras": {"0": {"config": {"fps": 77}}}}, "revision": 9},
        )
        received: list[list[Delta]] = []
        proxy = StateProxy("cam", router=router)
        proxy.subscribe("cameras.0.**", lambda deltas: received.append(deltas), exclude_self=False)

        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=10)], revision=1))
        received.clear()

        # Разрыв: revision=9 при ожидаемой 2 — старое поведение проглотило бы
        # эту дельту целиком (return до _invoke_callbacks). Теперь — доставлена.
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=999)], revision=9))

        assert len(received) == 1
        assert received[0][0].new_value == 999

    # HIGH-2 сквозной сценарий (мутация вне паттерна подписчика + реальный
    # StateStoreManager/DeltaDispatcher) — см.
    # test_watch_from_revision.py::test_unrelated_mutation_outside_pattern_does_not_swallow_relevant_delivery
    # (нужен router, реально РЕЛЕЙЯЩИЙ state.changed между mgr и proxy — этот
    # файл использует упрощённый MockRouter без такого релея).


class TestStateProxyStaleEnvelope:
    """MED-3: пакет "в полёте" во время предыдущего resync (revision <= last) —
    игнорируется целиком, без resync-шторма и без регрессии кэша."""

    def test_stale_packet_after_resync_is_ignored_without_resync_storm(self):
        router = MockRouter()
        router.set_sync_response(
            "state.get_subtree",
            {"status": "ok", "value": {"cameras": {"0": {"config": {"fps": 77}}}}, "revision": 9},
        )
        received: list[list[Delta]] = []
        proxy = StateProxy("cam", router=router)
        proxy.subscribe("cameras.0.**", lambda deltas: received.append(deltas), exclude_self=False)

        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=10)], revision=1))
        # Разрыв → resync → last_revision=9, кэш=77 (см. TestStateProxyResync).
        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=999)], revision=9))
        assert proxy._last_revision == 9
        assert proxy.get("cameras.0.config.fps") == 77

        sent_before = len(router.sent)
        received.clear()

        # Пакет "в полёте", отправленный сервером ДО resync'а (revision=6 <= last=9).
        stale_delta = _make_delta(new=6666)
        proxy.on_state_changed(_make_state_changed_msg_rev([stale_delta], revision=6))

        assert proxy.get("cameras.0.config.fps") == 77  # кэш НЕ регрессировал
        assert proxy._last_revision == 9  # last_revision не откатилась назад
        assert received == []  # устаревший пакет не доставлен в callback
        assert len(router.sent) == sent_before  # НЕ вызвал новый resync (без шторма)

    def test_exact_duplicate_envelope_is_stale(self):
        """envelope_revision == last_revision (точный дубликат) — тоже устарел."""
        router = MockRouter()
        received: list[list[Delta]] = []
        proxy = StateProxy("cam", router=router)
        proxy.subscribe("cameras.0.**", lambda deltas: received.append(deltas), exclude_self=False)

        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=10)], revision=5))
        received.clear()

        proxy.on_state_changed(_make_state_changed_msg_rev([_make_delta(new=999)], revision=5))

        assert proxy.get("cameras.0.config.fps") == 10  # дубликат не применился
        assert received == []


# ===========================================================================
# ADR-SS-016 (PLAUSIBLE-6, ревью 2026-07-11): _send_sync должен звать
# router.request(), а не router.send(), когда router умеет request/response.
#
# У реального RouterManager send() — fire-and-forget поверх канала (кладёт
# в очередь и возвращает статус ДОСТАВКИ, например {"status":"success",
# "channel": "ctrl"}), НЕ ответ обработчика на другом конце. Настоящий
# синхронный request/response — router.request() (correlation_id + blocking
# wait). Все тестовые дублёры в этом файле (MockRouter/InMemoryRouter)
# реализуют send() КАК request-reply напрямую — маскируя баг в тестах.
# Ниже — дублёр, мимикрирующий РЕАЛЬНОЕ разделение send()/request().
# ===========================================================================


class _RealisticRouter:
    """Дублёр, воспроизводящий реальное разделение RouterManager.send()/request().

    send()    — чистый transport-ack (как QueueChannel.send()), НЕ ответ handler'а.
    request() — блокирующий request/response, возвращает конверт
                {"success": bool, "result": <ответ handler'а>} (как
                RouterManager.request()/reply_to_request()).
    """

    def __init__(self, request_result: dict | None = None, request_success: bool = True) -> None:
        self.send_calls: list[dict] = []
        self.request_calls: list[tuple[dict, float]] = []
        self._request_result = request_result if request_result is not None else {"status": "ok"}
        self._request_success = request_success

    def register_message_handler(self, key, handler, **kwargs) -> None:
        pass

    def send_async(self, msg, priority: str = "normal") -> None:
        pass

    def send(self, msg) -> dict:
        # РЕАЛЬНЫЙ router: чистый ack доставки в очередь, НЕ ответ обработчика.
        self.send_calls.append(msg)
        return {"status": "success", "channel": "ctrl"}

    def request(self, msg, timeout: float = 5.0) -> dict:
        self.request_calls.append((msg, timeout))
        if not self._request_success:
            return {"success": False, "error": "timeout", "correlation_id": "cid"}
        result = dict(self._request_result)
        request_id = msg.get("data", {}).get("request_id")
        if request_id is not None:
            result.setdefault("request_id", request_id)
        return {"success": True, "result": result, "correlation_id": "cid"}


class TestSendSyncPrefersRequestOverSend:
    """_send_sync должен использовать router.request(), когда он доступен."""

    def test_get_uses_request_and_unwraps_handler_result(self):
        """proxy.get() через реалистичный router читает ЗНАЧЕНИЕ ИЗ result, а не ack."""
        router = _RealisticRouter(request_result={"status": "ok", "value": 42})
        proxy = StateProxy("cam", router=router)

        value = proxy.get("some.path")

        assert value == 42
        assert len(router.request_calls) == 1
        assert router.send_calls == []  # send() не используется для получения ответа

    def test_get_subtree_uses_request(self):
        """proxy.get_subtree() тоже обязан идти через request(), не send()."""
        router = _RealisticRouter(request_result={"status": "ok", "value": {"fps": 30}})
        proxy = StateProxy("cam", router=router)

        assert proxy.get_subtree("cameras.0") == {"fps": 30}
        assert len(router.request_calls) == 1

    def test_many_one_snapshot_without_cache_or_revision_side_effects(self):
        tree = {"line": {"a": [{"rev": 11}], "b": None, "other": 1}, "hub": {"state": {"rev": 9}}}
        router = _RealisticRouter(request_result={"status": "ok", "value": tree, "revision": 42})
        proxy = StateProxy("cam", router=router)
        proxy._cache["line.a"] = "previous"
        revision = proxy._last_revision
        paths = ["line.a", "line.b", "hub.state", "line.missing"]
        result = proxy.get_many(iter([*paths, "line.a"]), timeout=0.06)
        assert result == {"line.a": [{"rev": 11}], "line.b": None, "hub.state": {"rev": 9}}
        assert proxy.get("line.a") == "previous" and proxy._last_revision == revision
        ((message, timeout),) = router.request_calls
        assert message["command"] == "state.get_subtree" and timeout == 0.06
        assert message["data"]["paths"] == paths and "path" not in message["data"]
        assert message["data"]["request_id"] and not router.send_calls

    @pytest.mark.parametrize("reply", [None, {"status": "error"}, {"status": "ok", "value": []}])
    def test_many_failed_snapshot_never_falls_back_to_cache_or_individual_reads(self, reply):
        router = _RealisticRouter(request_result=reply, request_success=reply is not None)
        proxy = StateProxy("cam", router=router)
        proxy._cache["line.a"] = "previous"
        assert proxy.get_many(("line.a", "line.b")) == {}
        assert len(router.request_calls) == 1 and not router.send_calls

    def test_many_never_requests_root_or_patterns(self):
        router = _RealisticRouter()
        proxy = StateProxy("cam", router=router)
        assert proxy.get_many([]) == {}
        for path in ("", "a..b", "a.*", "**.b", "a."):
            with pytest.raises(ValueError):
                proxy.get_many(["line.a", path])
        with pytest.raises(TypeError):
            proxy.get_many("line.a")
        assert not router.request_calls

    def test_request_timeout_is_fail_open(self):
        """Таймаут/неуспех request() — fail-open (default), не исключение."""
        router = _RealisticRouter(request_success=False)
        proxy = StateProxy("cam", router=router)

        assert proxy.get("some.path", default="fallback") == "fallback"

    def test_resync_uses_request_and_converges_cache(self):
        """_resync() (ядро watch-from-revision) обязан работать по РЕАЛЬНОМУ
        каналу — через request(), а не send(), иначе в проде получал бы
        transport-ack вместо снапшота и никогда не сходился с сервером."""
        router = _RealisticRouter(
            request_result={
                "status": "ok",
                "value": {"cameras": {"0": {"config": {"fps": 55}}}},
                "revision": 3,
            }
        )
        proxy = StateProxy("cam", router=router)
        proxy.subscribe("cameras.0.**", lambda _d: None, exclude_self=False)

        proxy._resync(["cameras.0.**"])

        assert proxy.get("cameras.0.config.fps") == 55
        assert proxy._last_revision == 3
        assert len(router.request_calls) >= 1

    def test_falls_back_to_send_when_router_has_no_request(self):
        """Обратная совместимость: тестовые роутеры без request() (InMemoryRouter,
        MockRouter, _RelayRouter) продолжают работать через send() как раньше."""
        router = MockRouter()
        router.set_sync_response("state.get", {"status": "ok", "value": 7, "request_id": "x"})
        proxy = StateProxy("cam", router=router)

        assert proxy.get("some.path") == 7


# ---------------------------------------------------------------------------
# Coverage-check + async-подписка (Ф-GUI-read-model 0.1 / 0.2)
# ---------------------------------------------------------------------------


class _SpyRouter:
    """Роутер-шпион: раздельно считает send_async / send / request.

    Реализует request() (как реальный RouterManager), поэтому _send_sync
    пошёл бы через request(). Позволяет доказать, что async-путь (0.2) НЕ
    трогает request()/send() — только send_async().
    """

    def __init__(self) -> None:
        self.async_calls: list[dict] = []
        self.send_calls: list[dict] = []
        self.request_calls: list[dict] = []
        self._sub_seq = 0

    def register_message_handler(self, key, handler, **kwargs) -> None:
        pass

    def send_async(self, msg, priority: str = "normal") -> None:
        self.async_calls.append(msg)

    def send(self, msg) -> dict:
        self.send_calls.append(msg)
        return {"status": "success", "channel": "ctrl"}

    def request(self, msg, timeout: float = 5.0) -> dict:
        self.request_calls.append(msg)
        # Уникальный sub_id на каждую подписку — как реальный сервер (иначе
        # разные подписки склеились бы по одному sub_id в _sub_patterns).
        self._sub_seq += 1
        return {
            "success": True,
            "result": {"status": "ok", "sub_id": f"srv-{self._sub_seq}"},
            "correlation_id": "cid",
        }

    def count(self, calls: list[dict], command: str) -> int:
        return sum(1 for m in calls if isinstance(m, dict) and m.get("command") == command)


class TestCoverageCheck:
    """0.1: паттерн, покрытый активной серверной подпиской, не создаёт новую."""

    def test_covered_pattern_sends_no_server_subscribe(self):
        """Характеризация: при активных wildcard'ах covered ensure → 0 state.subscribe."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        # Стартовые wildcard'ы — как в frontend/process.py: прямой subscribe().
        proxy.subscribe("processes.**", lambda _d: None, exclude_self=True)
        proxy.subscribe("system.**", lambda _d: None, exclude_self=True)
        subs_after_wildcards = (
            router.count(router.async_calls, "state.subscribe")
            + router.count(router.send_calls, "state.subscribe")
            + router.count(router.request_calls, "state.subscribe")
        )

        # Точечный covered паттерн — НЕ должен слать серверный subscribe.
        proxy.ensure_subscription("processes.X.state.fps")

        subs_total = (
            router.count(router.async_calls, "state.subscribe")
            + router.count(router.send_calls, "state.subscribe")
            + router.count(router.request_calls, "state.subscribe")
        )
        assert subs_total == subs_after_wildcards, "covered pattern не должен слать state.subscribe"

    def test_covered_pattern_still_receives_delta(self):
        """Covered callback продолжает получать дельты (через поток покрывающей).

        Реалистично: стартовый wildcard заводится sync=True с мок-router,
        возвращающим валидный sub_id (как в проде frontend/process.py ДО
        открытия вкладок), поэтому processes.** ПОДТВЕРЖДЁН и реально покрывает
        узкий паттерн (0 новых серверных subscribe). Доставка узкому — потоком
        покрывающей подписки, разводится _invoke_callbacks базового StateProxy.
        """
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)
        proxy.subscribe("processes.**", lambda _d: None, exclude_self=True)  # sync=True → confirmed
        assert "processes.**" in proxy._confirmed_patterns

        subs_before = router.count(router.async_calls, "state.subscribe")
        seen: list = []
        proxy.ensure_subscription("processes.X.state.fps", seen.append)
        # Покрыт подтверждённым wildcard'ом — своей серверной подписки нет.
        assert router.count(router.async_calls, "state.subscribe") == subs_before

        delta = Delta(path="processes.X.state.fps", old_value=1, new_value=42, source="other")
        proxy.on_state_changed({"data": {"deltas": [delta.to_dict()]}})

        assert len(seen) == 1
        assert seen[0][0].new_value == 42

    def test_async_unconfirmed_wide_does_not_cover_narrow(self):
        """Митигация: async-неподтверждённый широкий паттерн НЕ покрывает узкий.

        Латентный риск «мёртвого виджета»: широкий паттерн, заведённый async
        (sync=False), сервер не подтвердил — он мог тихо не создаться. Узкий
        паттерн не считает его покрывающим и заводит СВОЮ (async) подписку.
        """
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)
        # Широкий паттерн заведён async — сервер НЕ подтвердил.
        proxy.subscribe("processes.**", lambda _d: None, sync=False, exclude_self=True)
        assert "processes.**" not in proxy._confirmed_patterns

        before = router.count(router.async_calls, "state.subscribe")  # 1 (сам широкий)
        proxy.ensure_subscription("processes.X.state.fps")
        after = router.count(router.async_calls, "state.subscribe")
        assert after == before + 1  # узкий создал свою подписку, не покрыт

    def test_confirmed_pattern_populated_and_cleared_on_unsubscribe(self):
        """_confirmed_patterns заполняется на sync-subscribe и чистится в unsubscribe."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        sub_id = proxy.subscribe("processes.**", lambda _d: None, sync=True)
        assert "processes.**" in proxy._confirmed_patterns

        proxy.unsubscribe(sub_id)
        assert "processes.**" not in proxy._confirmed_patterns

    def test_confirmed_pattern_survives_while_other_subid_holds_it(self):
        """Снятие одного sub_id не убирает подтверждение, пока паттерн держит другой."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        sub_a = proxy.subscribe("processes.**", lambda _d: None, sync=True)
        proxy.subscribe("processes.**", lambda _d: None, sync=True)  # второй sub на тот же паттерн
        assert "processes.**" in proxy._confirmed_patterns

        proxy.unsubscribe(sub_a)
        # Второй sub_id всё ещё держит паттерн — подтверждение сохраняется.
        assert "processes.**" in proxy._confirmed_patterns

    def test_uncovered_pattern_creates_subscription(self):
        """Регресс «панель не мертва»: непокрытый паттерн создаёт серверную подписку."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)
        proxy.subscribe("processes.**", lambda _d: None, exclude_self=True)

        before = router.count(router.async_calls, "state.subscribe")
        # devices.** не покрыт processes.** — должна появиться новая подписка.
        proxy.ensure_subscription("devices.Y.z")
        after = router.count(router.async_calls, "state.subscribe")

        assert after == before + 1

    def test_release_covered_does_not_touch_covering(self):
        """release покрытого не снимает покрывающую подписку и не шлёт unsubscribe."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)
        proxy.subscribe("processes.**", lambda _d: None, exclude_self=True)

        proxy.ensure_subscription("processes.X.state.fps")
        released = proxy.release_subscription("processes.X.state.fps")

        assert released is True  # local refcount обнулился
        # Ни одного серверного unsubscribe (у covered нет серверной подписки).
        assert router.count(router.async_calls, "state.unsubscribe") == 0
        assert router.count(router.send_calls, "state.unsubscribe") == 0
        # Покрывающая подписка жива в реестре паттернов proxy.
        assert "processes.**" in proxy._sub_patterns.values()

    def test_exclude_self_false_not_covered(self):
        """Консервативность: exclude_self=False не покрывается — создаёт свою подписку."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)
        proxy.subscribe("processes.**", lambda _d: None, exclude_self=True)

        before = router.count(router.async_calls, "state.subscribe")
        proxy.ensure_subscription("processes.X.state.fps", exclude_self=False)
        after = router.count(router.async_calls, "state.subscribe")

        assert after == before + 1


class TestAsyncSubscribe:
    """0.2: непокрытый ensure подписывается без блокирующего request()."""

    def test_ensure_new_subscription_uses_only_send_async(self):
        """ensure нового (непокрытого) паттерна → только send_async, без request/send."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        proxy.ensure_subscription("devices.Y.z")

        assert router.count(router.async_calls, "state.subscribe") == 1
        assert router.request_calls == []  # блокирующего раундтрипа нет
        assert router.send_calls == []  # синхронного _send_sync нет

    def test_subscribe_sync_true_still_uses_request(self):
        """Обратная совместимость: subscribe(sync=True) по-прежнему идёт через request()."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        proxy.subscribe("a.b.c", lambda _d: None, sync=True)

        assert len(router.request_calls) == 1
        assert router.async_calls == []

    def test_subscribe_sync_false_uses_send_async(self):
        """subscribe(sync=False) — fire-and-forget через send_async, sub_id локальный."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        sub_id = proxy.subscribe("a.b.c", lambda _d: None, sync=False)

        assert router.count(router.async_calls, "state.subscribe") == 1
        assert router.request_calls == []
        assert sub_id in proxy._sub_ids  # локальный sub_id зарегистрирован


# ---------------------------------------------------------------------------
# Ре-адопция covered-подписок при снятии покрывающего паттерна (находка F,
# Task 3.3 плана telemetry-coherence-remediation)
# ---------------------------------------------------------------------------


class TestCoveredSubscriptionReadoption:
    """Covered-подписка не остаётся молча без потока при unsubscribe покрывающей."""

    def test_unsubscribe_sole_covering_sends_own_subscribe(self):
        """Единственный покрывающий снят → узкому отправлена СОБСТВЕННАЯ подписка."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        wide_sub_id = proxy.subscribe("processes.**", lambda _d: None, exclude_self=True)  # sync=True → confirmed
        assert "processes.**" in proxy._confirmed_patterns

        narrow_sub_id = proxy.ensure_subscription("processes.X.state.fps")
        assert narrow_sub_id in proxy._covered_sub_ids
        subs_before = router.count(router.async_calls, "state.subscribe")

        proxy.unsubscribe(wide_sub_id)

        # Узкому реально отправлен собственный state.subscribe (spy-router).
        assert router.count(router.async_calls, "state.subscribe") == subs_before + 1
        own_subscribe = [
            m
            for m in router.async_calls
            if m.get("command") == "state.subscribe" and m["data"]["pattern"] == "processes.X.state.fps"
        ]
        assert len(own_subscribe) == 1
        assert own_subscribe[0]["data"]["exclude_sources"] == ["gui"]
        # sub_id узкой подписки сохранился (потребитель мог держать его для release).
        assert narrow_sub_id not in proxy._covered_sub_ids
        assert proxy._sub_patterns[narrow_sub_id] == "processes.X.state.fps"
        assert proxy._re_adopt_count == 1

    def test_unsubscribe_one_of_two_covering_reuses_the_other(self):
        """Два покрывающих паттерна — снятие ОДНОГО не создаёт новой подписки."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        wide_sub_id = proxy.subscribe("processes.**", lambda _d: None, exclude_self=True)
        narrower_sub_id = proxy.subscribe("processes.X.**", lambda _d: None, exclude_self=True)
        assert {"processes.**", "processes.X.**"} <= proxy._confirmed_patterns

        narrow_sub_id = proxy.ensure_subscription("processes.X.state.fps")
        assert narrow_sub_id in proxy._covered_sub_ids
        subs_before = router.count(router.async_calls, "state.subscribe")

        # Снимаем ОДИН из двух покрывающих (processes.**) — второй (processes.X.**)
        # по-прежнему покрывает узкий паттерн.
        proxy.unsubscribe(wide_sub_id)

        assert router.count(router.async_calls, "state.subscribe") == subs_before  # новой подписки нет
        assert narrow_sub_id in proxy._covered_sub_ids  # остаётся local-only
        assert proxy._re_adopt_count == 1  # переусыновление залогировано

        # Узкий продолжает получать дельты потоком оставшегося покрывающего.
        seen: list = []
        proxy._callbacks[narrow_sub_id] = [seen.append]
        delta = Delta(path="processes.X.state.fps", old_value=1, new_value=42, source="other")
        proxy.on_state_changed({"data": {"deltas": [delta.to_dict()]}})
        assert len(seen) == 1
        assert seen[0][0].new_value == 42

        # Регресс: второй покрывающий по-прежнему валиден и снимается штатно.
        proxy.unsubscribe(narrower_sub_id)
        assert router.count(router.async_calls, "state.subscribe") == subs_before + 1  # теперь узкий осиротел
        assert narrow_sub_id not in proxy._covered_sub_ids


# ---------------------------------------------------------------------------
# Task Т.3 (plans/observation-port/plan.md) — авторские hazard-тесты механизма.
# Независимая приёмка живёт в test_t3_nonblocking_subscribe.py; здесь —
# внутренние риски, которые видит только автор реализации: публичные
# счётчики (confirmed_pattern_count/async_subscribe_count), реальный контракт
# unsubscribe для «голой» async-подписки (не через ensure_subscription) и
# сохранение доставки через delta_sink у GuiStateProxy после перевода
# стартовых подписок на sync=False.
# ---------------------------------------------------------------------------


class TestT3PublicCounters:
    """confirmed_pattern_count / async_subscribe_count — публичная витрина Т.3."""

    def test_confirmed_pattern_count_ignores_async_subscriptions(self):
        """Async-подписки не должны просачиваться в confirmed-счётчик."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        proxy.subscribe("processes.**", lambda _d: None, sync=False)
        proxy.subscribe("system.**", lambda _d: None, sync=False)

        assert proxy.confirmed_pattern_count == 0
        assert proxy.async_subscribe_count == 2

    def test_confirmed_pattern_count_tracks_sync_confirm_and_unsubscribe(self):
        """Счётчик растёт на подтверждённом sync-subscribe и падает на unsubscribe
        ПОСЛЕДНЕГО sub_id паттерна (см. unsubscribe(): _confirmed_patterns.discard
        только когда паттерн не остался ни у одного другого sub_id)."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        sub_a = proxy.subscribe("processes.**", lambda _d: None, sync=True)
        assert proxy.confirmed_pattern_count == 1

        sub_b = proxy.subscribe("processes.**", lambda _d: None, sync=True)  # второй sub на тот же pattern
        assert proxy.confirmed_pattern_count == 1  # тот же паттерн — счётчик не задваивается

        proxy.unsubscribe(sub_a)
        assert proxy.confirmed_pattern_count == 1  # держит sub_b

        proxy.unsubscribe(sub_b)
        assert proxy.confirmed_pattern_count == 0  # паттерн больше никем не держится

    def test_async_subscribe_count_is_monotonic_across_unsubscribe(self):
        """async_subscribe_count считает ОТПРАВЛЕННЫЕ запросы, а не текущие
        активные подписки — unsubscribe не должен его уменьшать (иначе счётчик
        перестал бы отвечать на вопрос «сколько async-запросов реально ушло»)."""
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        sub_id = proxy.subscribe("devices.**", lambda _d: None, sync=False)
        assert proxy.async_subscribe_count == 1

        proxy.unsubscribe(sub_id)
        assert proxy.async_subscribe_count == 1, "unsubscribe не откатывает счётчик отправленных async-запросов"


class TestT3BareAsyncSubscribeUnsubscribeContract:
    """Реальный (не предполагаемый) контракт unsubscribe для async-подписки.

    В отличие от covered-подписок (_covered_sub_ids, заводятся только через
    ensure_subscription при найденном покрытии — у них НЕТ серверной подписки,
    и unsubscribe для них намеренно не шлёт IPC), «голая» async-подписка
    (subscribe(..., sync=False), путь Task Т.3 в frontend/process.py) РЕАЛЬНО
    отправила на сервер state.subscribe (fire-and-forget, ответа не ждали, но
    запрос ушёл) — поэтому unsubscribe ОБЯЗАН отправить парный
    state.unsubscribe, иначе на сервере остаётся подписка-сирота. Проверено
    по коду unsubscribe(): ветка `if sub_id in self._covered_sub_ids` для
    голой async-подписки не срабатывает (её там нет), поэтому исполнение
    доходит до IPC-отписки внизу метода — это и есть предмет теста ниже.
    """

    def test_unsubscribe_of_bare_async_subscription_sends_server_unsubscribe(self):
        router = _SpyRouter()
        proxy = StateProxy("gui", router=router)

        sub_id = proxy.subscribe("processes.**", lambda _d: None, exclude_self=True, sync=False)
        assert sub_id not in proxy._covered_sub_ids, "голая async-подписка не должна попадать в covered"

        proxy.unsubscribe(sub_id)

        assert router.count(router.async_calls, "state.unsubscribe") == 1, (
            "async-подписка реально дошла до сервера (state.subscribe ушёл) — "
            "unsubscribe обязан отправить парный state.unsubscribe, иначе подписка "
            "останется висеть на сервере"
        )
        unsub_msgs = [m for m in router.async_calls if m.get("command") == "state.unsubscribe"]
        assert unsub_msgs[0]["data"]["sub_id"] == sub_id


class TestT3GuiStateProxyAsyncSubscribeStillDelivers:
    """GuiStateProxy: перевод стартовых подписок на sync=False (Task Т.3) не
    должен ломать реальный путь доставки — delta_sink, а не локальный callback
    (GuiStateProxy.on_state_changed вызывает delta_sink БЕЗУСЛОВНО для всех
    дельт пакета, локальный per-pattern callback у него не участвует — см.
    gui_state_proxy.py). Хазард: если бы async-ветка subscribe() по ошибке не
    регистрировала sub_id/pattern локально (например, ранний return), это
    здесь никак не проявилось бы САМО ПО СЕБЕ — но именно поэтому важно
    зафиксировать сквозной путь: подписка ушла асинхронно → сервер (гипотетически)
    прислал дельту → сборка обновила кэш и дошла до sink, как в проде."""

    def test_async_subscribe_then_delta_reaches_delta_sink(self):
        router = _SpyRouter()
        received: list = []
        proxy = GuiStateProxy("gui", router=router, delta_sink=received.extend, server_target="ProcessManager")
        proxy.initialize()

        proxy.subscribe("processes.**", lambda _d: None, exclude_self=True, sync=False)
        assert router.count(router.async_calls, "state.subscribe") == 1
        assert "processes.**" not in proxy._confirmed_patterns  # честно неподтверждён

        delta = Delta(path="processes.cam0.state.status", old_value=None, new_value="running", source="cam0")
        proxy.on_state_changed({"command": "state.changed", "data": {"deltas": [delta.to_dict()]}})

        assert len(received) == 1, "async-подписка не должна ломать доставку через delta_sink"
        assert received[0].path == "processes.cam0.state.status"
        assert proxy.cache["processes.cam0.state.status"] == "running"
