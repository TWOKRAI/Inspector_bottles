"""CameraServicePlugin -- multi-backend камера.

Source-плагин: produce() возвращает BGR-кадры от выбранного backend'а.
SHM write и IPC send выполняет GenericProcess (SourceProducer).
"""

from __future__ import annotations

import time
import threading

import cv2

from multiprocess_framework.modules.process_module.plugins import (
    PluginContext,
    ProcessModulePlugin,
)
from multiprocess_framework.modules.process_module.plugins import Port
from multiprocess_framework.modules.process_module.plugins import register_plugin
from multiprocess_framework.modules.worker_module import ThreadConfig, ThreadPriority, WorkerType

from .backends import (
    CameraBackend,
    create_backend,
    hw_release_delay,
    CAMERA_TYPES,
    DEFAULT_CAMERA_TYPE,
)
from .registers import CameraServiceRegisters

# Модуль frame_id для wrap-around
_FRAME_ID_MODULO = 121

# Публикация actual-телеметрии — раз в N кадров (чтобы не спамить state store)
_ACTUAL_PUBLISH_EVERY = 30


@register_plugin(
    "camera_service",
    category="source",
    description="Multi-backend камера (simulator/webcam/hikvision/file)",
)
class CameraServicePlugin(ProcessModulePlugin):
    """Multi-backend камера с горячим переключением backend'ов.

    Lifecycle:
        configure() — параметры камеры, backend, команды
        start()     — auto_start если задан в конфиге
        produce()   — захват одного кадра (вызывается SourceProducer)
        shutdown()  — освобождение backend'а
    """

    name = "camera_service"
    category = "source"
    WAIT_FOR_CONSUMERS = True

    register_class = CameraServiceRegisters

    inputs = []
    outputs = [
        Port(
            name="frame",
            dtype="image/bgr",
            shape="(H, W, 3)",
            description="BGR-кадр с камеры",
        ),
    ]

    commands = {
        "start_capture": "cmd_start_capture",
        "stop_capture": "cmd_stop_capture",
        "set_camera_type": "cmd_set_camera_type",
        "set_fps": "cmd_set_fps",
        "set_resolution": "cmd_set_resolution",
        "set_device_id": "cmd_set_device_id",
        "set_camera_index": "cmd_set_camera_index",
        "enum_devices": "cmd_enum_devices",
        # Live-управление параметрами (Phase 2): register subset → set_config,
        # полный каталог (Services-фасад) → set_param. actual → get_actual.
        "set_config": "cmd_set_config",
        "set_param": "cmd_set_param",
        "set_mjpg": "cmd_set_mjpg",
        "get_actual": "cmd_get_actual",
        "hik_open": "cmd_hik_open",
        "hik_close": "cmd_hik_close",
        "hik_start_grabbing": "cmd_hik_start_grabbing",
        "hik_stop_grabbing": "cmd_hik_stop_grabbing",
        "hik_get_parameters": "cmd_hik_get_parameters",
        "hik_set_parameters": "cmd_hik_set_parameters",
    }

    # --- Lifecycle ---

    def configure(self, ctx: PluginContext) -> None:
        """Настроить параметры камеры."""
        cfg = ctx.config

        # Tunable subset — через managed register (GUI видит, live-правка).
        self._reg = self._init_register(ctx)

        self._camera_type: str = cfg.get("camera_type", DEFAULT_CAMERA_TYPE)
        self._camera_id: int = cfg.get("camera_id", 0)
        self._device_id: int = cfg.get("device_id", 0)
        self._width: int = cfg.get("resolution_width", 640)
        self._height: int = cfg.get("resolution_height", 480)
        self._auto_start: bool = cfg.get("auto_start", False)
        self._camera_index: int = cfg.get("camera_index", 0)
        self._hik_width: int = cfg.get("hikvision_resolution_width", 1920)
        self._hik_height: int = cfg.get("hikvision_resolution_height", 1080)
        self._sim_image: str | None = cfg.get("simulator_image_path")
        self._file_path: str = cfg.get("file_source_path", "")
        self._stream_url: str = cfg.get("stream_url", "")
        # Полный набор CAP_PROP-параметров из рецепта (desired, применяются при open).
        self._params: dict = dict(cfg.get("params", {}) or {})

        # StateProxy для публикации actual-телеметрии (может быть None)
        self._state_proxy = ctx.state_proxy

        # Состояние
        self._backend: CameraBackend | None = None
        self._backend_lock = threading.Lock()
        self._owner_mirror_lock = threading.Lock()
        self._owner_mirror_worker = f"{self.name}_owner_mirror"
        self._owner_mirror_started = False
        self._owner_mirror_last: dict | None = None
        self._owner_mirror_next_refresh = 0.0
        self._is_capturing = False
        self._frame_count = 0
        self._ctx = ctx

        ctx.log_info(
            f"CameraServicePlugin[{self._camera_id}]: type={self._camera_type}, "
            f"{self._width}x{self._height}, fps={self._reg.fps}, mjpg={self._reg.mjpg}"
        )

    def start(self, ctx: PluginContext) -> None:
        """Auto-start камеры если задан в конфиге."""
        if self._auto_start:
            self._do_start_capture(ctx)

    def shutdown(self, ctx: PluginContext) -> None:
        """Остановить захват и освободить backend."""
        ctx.log_info(f"CameraServicePlugin[{self._camera_id}]: shutdown")
        self._is_capturing = False
        with self._backend_lock:
            if self._backend:
                self._backend.stop()
                self._backend.close()
                self._publish_owner()
                self._backend = None
        if self._owner_mirror_started:
            ctx.worker_manager.stop_worker(self._owner_mirror_worker, timeout=3.0)
            self._owner_mirror_started = False

    def readiness(self, ctx: PluginContext) -> list[dict]:
        if self._camera_type == "hikvision" and self._is_capturing:
            state = getattr(self._backend, "state", None)
            if state == "grabbing" and ctx.config.get("run_gated") is not False and ctx.run_requested is False:
                return [{"severity": "check_function", "reason": "ожидание остановки захвата"}]
            if state not in ("armed", "grabbing"):
                return [{"severity": "check_function", "reason": "ожидание открытия камеры MVS"}]
        return []

    def _ensure_owner_mirror(self) -> None:
        if (
            self._owner_mirror_started
            or self._state_proxy is None
            or not callable(getattr(self._backend, "owner_snapshot", None))
        ):
            return
        workers = self._ctx.worker_manager
        if workers is not None:
            self._owner_mirror_started = bool(
                workers.create_worker(
                    self._owner_mirror_worker,
                    self._owner_mirror_loop,
                    ThreadConfig(priority=ThreadPriority.BACKGROUND, worker_type=WorkerType.SYSTEM),
                    auto_start=True,
                )
            )

    def _owner_mirror_loop(self, stop_event, pause_event) -> None:
        while not stop_event.is_set():
            self._publish_owner(refresh_actual=True)
            stop_event.wait(0.5)

    def _publish_owner(self, *, refresh_actual: bool = False) -> None:
        """One atomic hub row; system worker refreshes it even with source paused."""
        try:
            with self._owner_mirror_lock:
                backend = self._backend
                snapshot_fn = getattr(backend, "owner_snapshot", None)
                if self._state_proxy is None or not callable(snapshot_fn):
                    return
                snapshot = snapshot_fn(refresh_actual=refresh_actual)
                if isinstance(snapshot, dict) and self._backend is backend:
                    content = {key: value for key, value in snapshot.items() if key != "ts"}
                    now = time.monotonic()
                    if content == self._owner_mirror_last and now < self._owner_mirror_next_refresh:
                        return
                    self._state_proxy.set(
                        f"processes.{self._ctx.process_name}.state.camera_owners.{self.name}", snapshot
                    )
                    self._owner_mirror_last = content
                    self._owner_mirror_next_refresh = now + 3.0
        except Exception as exc:  # noqa: BLE001 — telemetry cannot prevent SDK cleanup
            self._ctx.health.report_error(exc, context="camera_service.owner_mirror", throttle=30.0)

    def produce(self) -> list[dict]:
        """Захватить один кадр от текущего backend'а.

        Возвращает [{"frame": ndarray, ...metadata}] или [].
        SHM write и IPC send выполняет SourceProducer.
        """
        if not self._is_capturing or self._backend is None:
            return []

        try:
            frame = self._backend.capture_frame()
        except Exception as exc:
            # contain → report → degrade (Ф2 Task 2.4): ошибку НЕ пробрасываем
            # (проброс обрушит воркер), но честно кормим health — после порога
            # подряд-ошибок breaker сам переведёт процесс в degraded.
            self._ctx.health.report_error(exc, context=f"camera_service: захват кадра (backend={self._camera_type})")
            return []

        if frame is None:
            return []

        # Resize до целевого разрешения если нужно
        h, w = frame.shape[:2]
        target_w, target_h = self._effective_resolution()
        if w != target_w or h != target_h:
            frame = cv2.resize(frame, (target_w, target_h))

        self._frame_count = (self._frame_count + 1) % _FRAME_ID_MODULO

        # Публикация actual-параметров (что камера реально применила) в state store.
        if self._frame_count % _ACTUAL_PUBLISH_EVERY == 0:
            self._publish_actual()

        return [
            {
                "frame": frame,
                "camera_id": self._camera_id,
                "seq_id": self._frame_count,
                "frame_id": self._frame_count,
                "timestamp": time.monotonic(),
                "camera_type": self._camera_type,
                "width": target_w,
                "height": target_h,
                "channels": 3,
                "dtype": "uint8",
            }
        ]

    # --- Внутренние методы ---

    def _effective_resolution(self) -> tuple[int, int]:
        """Получить целевое разрешение с учётом типа backend'а.

        Returns:
            (width, height)
        """
        if self._camera_type == "hikvision":
            return self._hik_width, self._hik_height
        return self._width, self._height

    def _backend_kwargs(self) -> dict:
        """Собрать kwargs для create_backend() с учётом текущих настроек."""
        w, h = self._effective_resolution()
        kwargs = {
            "width": w,
            "height": h,
            "device_id": self._device_id,
            "camera_index": self._camera_index,
            "image_path": self._sim_image,
            "file_path": self._file_path,
            "stream_url": self._stream_url,
            # Webcam-специфичные tunable (игнорируются другими backend'ами)
            "fps": self._reg.fps,
            "mjpg": self._reg.mjpg,
            "params": dict(self._params),
        }
        if self._camera_type == "hikvision":
            kwargs.update(
                workers=self._ctx.worker_manager,
                consumers_ready=self._ctx.consumers_ready_event,
                run_event=None if self._ctx.config.get("run_gated") is False else self._ctx.run_event,
                process_paused=lambda: self._ctx.process_paused,
            )
        return kwargs

    def _do_start_capture(self, ctx: PluginContext) -> None:
        """Создать backend (если нет) и запустить захват."""
        if self._is_capturing:
            return

        # Арбитраж: если hikvision — попросить hub освободить handle (best-effort)
        if self._camera_type == "hikvision":
            self._hik_release_best_effort(ctx)

        with self._backend_lock:
            if self._backend is None:
                self._backend = create_backend(self._camera_type, **self._backend_kwargs())
            self._backend.start()
            self._ensure_owner_mirror()

        self._is_capturing = True
        ctx.log_info(f"CameraServicePlugin[{self._camera_id}]: захват запущен (backend={self._camera_type})")

    def _hik_release_best_effort(self, ctx: PluginContext) -> None:
        """Попросить devices-hub освободить hikvision handle (fire-and-forget).

        Б-3 ревью Fable: НЕ использовать blocking request — cmd_start_capture
        вызывается из потока message_processor, который крутит router.receive;
        request() из него = дедлок до таймаута (контракт router_manager).

        Решение: send_fire_and_forget (router.send_async, non-blocking).
        Арбитраж best-effort — ответ не нужен. Деградация: hub недоступен
        → warning, НЕ блокировать старт.
        """
        try:
            from Plugins.hub.device_hub.client import DeviceHubClient

            client = DeviceHubClient(ctx, default_timeout=1.0)
        # no-health: optional-зависимость (hub-плагин может отсутствовать),
        # best-effort арбитраж уже логируется ниже.
        except Exception:  # no-health: optional-зависимость (hub-плагин может отсутствовать)
            ctx.log_info("CameraServicePlugin: DeviceHubClient недоступен, пропускаем hik_release")
            return

        device_id = getattr(self, "_device_id", None) or ""
        args = {"device_id": device_id} if device_id else {}

        ok = client.send_fire_and_forget("hik_release", args)
        if ok:
            ctx.log_info("CameraServicePlugin: hik_release отправлен (fire-and-forget)")
        else:
            ctx.log_warning("CameraServicePlugin: hik_release не удалось отправить (router недоступен)")

    def _do_stop_capture(self, ctx: PluginContext) -> None:
        """Остановить захват (backend остаётся, но stop)."""
        self._is_capturing = False
        with self._backend_lock:
            if self._backend:
                self._backend.stop()
                self._publish_owner()
        ctx.log_info(f"CameraServicePlugin[{self._camera_id}]: захват остановлен")

    def _do_switch_camera_type(self, new_type: str) -> dict:
        """Горячее переключение backend'а.

        Последовательность: stop → close → hw_delay → create → auto-restart.
        """
        if new_type not in CAMERA_TYPES:
            return {
                "status": "error",
                "error": f"Неизвестный тип камеры: {new_type!r}. Допустимые: {CAMERA_TYPES}",
            }

        was_capturing = self._is_capturing
        old_type = self._camera_type

        # Остановить текущий backend
        self._is_capturing = False
        with self._backend_lock:
            if self._backend:
                self._backend.stop()
                self._backend.close()
                self._publish_owner()
                self._backend = None

        # Аппаратная задержка после освобождения устройства
        delay = hw_release_delay(old_type)
        if delay > 0:
            time.sleep(delay)

        # Переключить тип
        self._camera_type = new_type

        # Создать новый backend
        with self._backend_lock:
            self._backend = create_backend(self._camera_type, **self._backend_kwargs())
            self._ensure_owner_mirror()

        # Если захват был активен — перезапустить
        if was_capturing:
            with self._backend_lock:
                if self._backend:
                    self._backend.start()
            self._is_capturing = True

        self._ctx.log_info(f"CameraServicePlugin[{self._camera_id}]: переключение {old_type} → {new_type}")
        return {"status": "ok", "camera_type": new_type}

    # --- Live-управление параметрами (Phase 2) ---

    def _webcam_be(self):
        """Вернуть backend, если он поддерживает live-параметры (webcam), иначе None."""
        be = self._backend
        if be is not None and hasattr(be, "set_param"):
            return be
        return None

    def _apply_field(self, name: str, value) -> bool:
        """Применить один tunable-параметр: desired (register/params) + live в backend.

        Источник правды desired: register-поля (для subset) + self._params (полный
        набор CAP_PROP). Применяется на камеру только если backend = webcam и открыт;
        иначе остаётся desired и применится при следующем open (_backend_kwargs).
        """
        if name in type(self._reg).model_fields:
            try:
                setattr(self._reg, name, value)
            except Exception as exc:
                # contain → report (Ф2 Task 2.4): невалидное значение register-поля
                # не должно ронять команду, но и молчать нельзя — GUI/оператор
                # увидит last_error в health вместо тихо проигнорированной настройки.
                self._ctx.health.report_error(exc, context=f"camera_service: запись register-поля {name}")
        if name not in ("fps", "mjpg"):
            self._params[name] = value

        with self._backend_lock:
            be = self._webcam_be()
            if be is None:
                return False
            if name == "fps":
                return bool(be.set_fps(int(value)))
            if name == "mjpg":
                return bool(be.set_mjpg(bool(value)))
            return bool(be.set_param(name, value))

    def _publish_actual(self) -> None:
        """Опубликовать actual-параметры (cap.get) в state store."""
        if self._state_proxy is None:
            return
        with self._backend_lock:
            be = self._webcam_be()
            actual = be.get_actual() if be is not None else {}
        if not actual:
            return
        path = f"processes.{self._ctx.process_name}.state.cam.actual"
        self._state_proxy.merge(path, actual)

    # --- Команды (авторегистрация через commands dict) ---

    def cmd_start_capture(self, data: dict) -> dict:
        self._do_start_capture(self._ctx)
        return {"status": "ok"}

    def cmd_stop_capture(self, data: dict) -> dict:
        self._do_stop_capture(self._ctx)
        return {"status": "ok"}

    def cmd_set_camera_type(self, data: dict) -> dict:
        new_type = data.get("camera_type", "")
        return self._do_switch_camera_type(new_type)

    def cmd_set_fps(self, data: dict) -> dict:
        fps = max(1, min(120, int(data.get("fps", self._reg.fps))))
        self._apply_field("fps", fps)
        return {"status": "ok", "fps": fps}

    def cmd_set_resolution(self, data: dict) -> dict:
        self._width = int(data.get("width", self._width))
        self._height = int(data.get("height", self._height))
        # Пересоздать backend если захват активен и тип simulator/webcam
        if self._is_capturing and self._camera_type in ("simulator", "webcam"):
            self._do_switch_camera_type(self._camera_type)
        return {
            "status": "ok",
            "width": self._width,
            "height": self._height,
        }

    def cmd_set_device_id(self, data: dict) -> dict:
        self._device_id = int(data.get("device_id", self._device_id))
        return {"status": "ok", "device_id": self._device_id}

    def cmd_set_camera_index(self, data: dict) -> dict:
        self._camera_index = int(data.get("camera_index", self._camera_index))
        return {"status": "ok", "camera_index": self._camera_index}

    def cmd_enum_devices(self, data: dict) -> dict:
        with self._backend_lock:
            if self._backend:
                result = self._backend.handle_command("enum_devices", data)
                return result or {"status": "ok", "devices": []}
        return {"status": "ok", "devices": []}

    def cmd_set_config(self, data: dict) -> dict:
        """Generic field-set (inspector subset): {field: value} → _apply_field.

        Переопределяет авто-generic из ProcessModulePlugin: помимо записи в register
        выполняет side-effect на камеру (cap.set).
        """
        applied: dict = {}
        for field_name, value in data.items():
            self._apply_field(field_name, value)
            applied[field_name] = value
        return {"status": "ok", "applied": applied}

    def cmd_set_param(self, data: dict) -> dict:
        """Применить один параметр из полного каталога (Services-фасад).

        data: {"name": <ключ WEBCAM_PARAMS>, "value": <значение>}.
        """
        name = data.get("name", "")
        if not name:
            return {"status": "error", "error": "name required"}
        ok = self._apply_field(name, data.get("value"))
        return {"status": "ok", "applied": ok, "name": name}

    def cmd_set_mjpg(self, data: dict) -> dict:
        """Переключить MJPG-кодек."""
        on = bool(data.get("on", True))
        self._apply_field("mjpg", on)
        return {"status": "ok", "mjpg": on}

    def cmd_get_actual(self, data: dict) -> dict:
        """Прочитать actual-параметры камеры (cap.get) on-demand."""
        with self._backend_lock:
            be = self._webcam_be()
            actual = be.get_actual(data.get("names")) if be is not None else {}
        return {"status": "ok", "actual": actual}

    # hik_* passthrough команды — делегирование в backend (strip hik_ prefix)

    def _hik_passthrough(self, hik_cmd: str, data: dict) -> dict:
        """Общий обработчик hik_* команд."""
        if self._camera_type != "hikvision":
            return {
                "status": "error",
                "error": f"Команда {hik_cmd} доступна только для hikvision backend",
            }
        backend_cmd = hik_cmd[4:]  # strip "hik_" prefix
        with self._backend_lock:
            if self._backend:
                result = self._backend.handle_command(backend_cmd, data)
                self._ensure_owner_mirror()
                self._publish_owner()
                return result or {"status": "ok"}
        return {"status": "error", "error": "Backend не инициализирован"}

    def cmd_hik_open(self, data: dict) -> dict:
        return self._hik_passthrough("hik_open", data)

    def cmd_hik_close(self, data: dict) -> dict:
        return self._hik_passthrough("hik_close", data)

    def cmd_hik_start_grabbing(self, data: dict) -> dict:
        return self._hik_passthrough("hik_start_grabbing", data)

    def cmd_hik_stop_grabbing(self, data: dict) -> dict:
        return self._hik_passthrough("hik_stop_grabbing", data)

    def cmd_hik_get_parameters(self, data: dict) -> dict:
        return self._hik_passthrough("hik_get_parameters", data)

    def cmd_hik_set_parameters(self, data: dict) -> dict:
        return self._hik_passthrough("hik_set_parameters", data)
