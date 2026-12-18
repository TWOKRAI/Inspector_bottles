"""PluginRunner — единый шов вызова plugin.process()/produce() + pre/post-хуки.

Все вызовы плагинов в data-плоскости (PipelineExecutor.chain, SourceProducer.loop)
идут ЧЕРЕЗ этот раннер. Это даёт ОДНУ точку наблюдения за in/out плагина —
io-debug (Этап 5: summary входа/выхода в карточку ноды), метрики, диагностика —
вместо дублирования логики в двух воркерах.

Что раннер НЕ делает (намеренно):
- НЕ ловит исключения plugin.process/produce — error policy остаётся у вызывающего
  (circuit breaker в PipelineExecutor; обработка NotImplementedError в SourceProducer).
  Раннер прозрачен: исключение плагина пробрасывается как раньше.
- НЕ дублирует frame_trace — process/produce уже обёрнуты на бутe плагина
  (PluginOrchestrator.boot → frame_trace.install_tracing). Раннер добавляет только
  hook-семантику.

Хуки опциональны. Пустой набор → overhead = два прохода по пустым спискам (наносекунды,
требование Этапа 4: < 0.1 мс на hot path). Хук, бросивший исключение, изолируется
(try/except + log) — кривой наблюдатель не должен ронять data-плоскость.

Семантика хуков:
    pre-hook(plugin, method, inputs)           — до вызова (inputs до мутации плагином)
    post-hook(plugin, method, inputs, outputs) — после успешного вызова

``method`` — "process" | "produce". Для produce ``inputs`` = None (источник без входа).
io-debug снимает summary входа в pre-hook (плагины часто мутируют item in-place),
выхода — в post-hook.

FW_PORT_VALIDATE (Ф4.3): dev-only sanity-check items на границе плагина против его
Port-деклараций (``plugin.inputs``/``plugin.outputs``, см. ``..plugins.port``).
OFF по умолчанию (``os.environ`` не читается на hot path, если явно не запрошено) —
прод-путь бит-в-бит прежний. Включается env-флагом или явным ``validate_ports=True``
(DI для тестов). Несоответствие -> ``PortValidationError`` (та же error-policy, что и
исключение самого плагина — пробрасывается вызывающему, не глотается раннером).
"""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Callable

from ...config_module.feature_flags import resolve
from ..plugins.base import PluginState
from ..plugins.port import validate_items_against_ports
from ...router_module.middleware.not_inspected_marker import is_marker

if TYPE_CHECKING:
    from ..plugins.base import ProcessModulePlugin


# pre-hook:  (plugin, method, inputs) -> None
PreHook = Callable[["ProcessModulePlugin", str, "list[dict] | None"], None]
# post-hook: (plugin, method, inputs, outputs) -> None
PostHook = Callable[["ProcessModulePlugin", str, "list[dict] | None", "list[dict]"], None]

# Ф7 G.6 ревью 2026-07-13, F2 (HIGH, CONFIRMED, решение владельца — «универсальный
# конверт кадра»): системные поля, которые ДОЛЖНЫ пережить plugin.process(), даже
# если плагин строит СВЕЖИЙ выходной dict вместо мутации входного (stitcher,
# renderer_compositor, line_filter, center_crop и т.п.). Плагин может их
# переопределить (setdefault-семантика — плагин выигрывает), но не может потерять.
# Task 5.3: поля записи о разрыве. Плагин с ``accepts_markers``, вернувший свежий dict, иначе превратил бы запись
# count=1078 в «один кадр». Перенос — только если поле есть у донора: кадр без них ничего нового не получает.
_CARRIED_SYSTEM_FIELDS = (
    "trace_id",
    "capture_ts",
    # T8 (ADR-177): контракт времени кадра. ``capture_ns`` (int, perf_counter_ns) — ключ
    # сверки; ``group_id`` (int | None) зарезервирован, присваивает отдельный план.
    "capture_ns",
    "group_id",
    "frame_hops",
    "count",
    "trace_ids",
    "first_capture_ts",
    "last_capture_ts",
    "reasons",
    "sources",
)


def _carry_system_fields(inputs: "list[dict] | None", outputs: "list[dict]") -> None:
    """Перенести системные поля кадра из входа в каждый выход, если плагин их не поставил.

    Единое место в движке (не по одному фиксу в каждом плагине — решение
    владельца, ADR «универсальный конверт кадра», 2026-07-13): раньше плагины,
    пересобирающие item как свежий dict, молча теряли ``trace_id``/``capture_ts``/
    ``frame_hops`` — по trace_id перестаёт восстанавливаться путь кадра ровно на
    той ноде, что решила собрать новый dict.

    Соответствие вход → выход:
      - 1:1 (``len(inputs) == len(outputs)``, самый частый случай — трансформация
        батча независимых items) — донор для ``outputs[i]`` это ``inputs[i]``
        (позиционное соответствие, каждый item несёт СВОИ поля, не соседские);
      - иначе (fan-in N:1, fan-out 1:N, пустой выход) — донор для ВСЕХ выходов —
        ``inputs[0]`` («первичная»/«победившая» ветка; тот же fallback, что уже
        использует ``stitcher`` для ``capture_ts``, когда trace-трассировка
        выключена — см. ``StitcherPlugin.process``: ``next(..., items[0])``).

    ``call_produce`` (нет входа) сюда не попадает — trace_id уже назначается в
    ``SourceProducer`` явно (``frame_trace.ensure_trace_id``), донора для produce нет.

    ``paused_by`` в ``_CARRIED_SYSTEM_FIELDS`` не входит: у него другой выбор донора —
    см. ``_carry_paused_by`` (ADR-PM-066).
    """
    if not inputs or not outputs:
        return
    same_length = len(inputs) == len(outputs)
    primary = inputs[0] if isinstance(inputs[0], dict) else None
    for idx, output in enumerate(outputs):
        if not isinstance(output, dict):
            continue
        donor = inputs[idx] if same_length and isinstance(inputs[idx], dict) else primary
        if donor is None or donor is output:
            continue  # плагин вернул тот же объект (мутация на месте) — поля уже там
        # A newly assembled batch cannot inherit inspection identity by position.
        if len(inputs) == len(outputs) == 1 and "inspection_key" in donor:
            output.setdefault("inspection_key", donor["inspection_key"])
        if donor.get("inspection_status") in ("suspect", "not_inspected"):
            output["inspection_status"] = donor["inspection_status"]
        for key in _CARRIED_SYSTEM_FIELDS:
            if key not in output and key in donor:
                output[key] = donor[key]


def _paused_by_of(item: object) -> "str | None":
    """Метка ``paused_by`` item: только непустая строка, иначе ``None``."""
    value = item.get("paused_by") if isinstance(item, dict) else None
    return value if isinstance(value, str) and value else None


def _carry_paused_by(inputs: "list[dict] | None", outputs: "list[dict]") -> None:
    """Перенести метку ``paused_by`` из входа в выходы (ADR-PM-066). Стоящий ключ не трогается.

    - 1:1 — донор позиционный (``inputs[i]`` для ``outputs[i]``); выход, являющийся любым из
      входных объектов, не трогается (это сам вход, в том числе после перестановки).
    - Не 1:1 (fan-in, fan-out) — каждый выход без ключа, в том числе тот же объект, что один из
      входов, получает метку ПЕРВОГО помеченного входа: лучше скрыть кадр, чем показать сырой.

    Маркер разрыва метку не получает.
    """
    if not inputs or not outputs:
        return
    if len(inputs) == len(outputs):
        for donor, output in zip(inputs, outputs):
            value = _paused_by_of(donor)
            if value is None or not isinstance(output, dict) or is_marker(output):
                continue
            if not any(output is item for item in inputs):
                output.setdefault("paused_by", value)
        return
    value = next((v for v in map(_paused_by_of, inputs) if v is not None), None)
    if value is None:
        return
    for output in outputs:
        if isinstance(output, dict) and not is_marker(output):
            output.setdefault("paused_by", value)


class PluginRunner:
    """Единый вызыватель плагинов с pre/post-хуками наблюдения.

    Args:
        log_error: callback для изоляции ошибок хуков (хук не роняет data-плоскость).
        validate_ports: явно включить/выключить FW_PORT_VALIDATE (см. модульный
            docstring). None (default) — читать env ``FW_PORT_VALIDATE``
            (значения "1"/"true"/"True" включают). Явное значение перекрывает env
            (используется тестами/DI).
    """

    def __init__(
        self,
        log_error: Callable[[str], None] | None = None,
        validate_ports: bool | None = None,
    ) -> None:
        self._pre_hooks: list[PreHook] = []
        self._post_hooks: list[PostHook] = []
        self._log_error = log_error or (lambda msg: None)
        self._validate_ports = resolve("FW_PORT_VALIDATE", validate_ports)
        # EMA времени самого plugin.process()/produce() (мс) по имени плагина.
        # Раннер общий для потоков producer и executor (generic_process) -> под замком.
        self._ms_lock = threading.Lock()
        self._ms_ema: dict[str, float] = {}
        # Число пропусков обработки item-плагин при PAUSED за жизнь раннера.
        self.paused_bypass_items = 0

    # ------------------------------------------------------------------ #
    #  Регистрация наблюдателей (Этап 5: io-debug publisher)              #
    # ------------------------------------------------------------------ #

    def add_pre_hook(self, hook: PreHook) -> None:
        """Зарегистрировать pre-хук (вызывается до plugin.process/produce)."""
        self._pre_hooks.append(hook)

    def add_post_hook(self, hook: PostHook) -> None:
        """Зарегистрировать post-хук (вызывается после успешного вызова)."""
        self._post_hooks.append(hook)

    # ------------------------------------------------------------------ #
    #  Вызовы плагина (единственная точка в data-плоскости)              #
    # ------------------------------------------------------------------ #

    def call_process(self, plugin: "ProcessModulePlugin", items: list[dict]) -> list[dict]:
        """Вызвать plugin.process(items) с хуками. Исключение плагина пробрасывается.

        Bypass: если plugin.enabled == False — process() НЕ вызывается, кадр идёт
        насквозь (outputs = входные items). Хуки наблюдения всё равно срабатывают
        (io-debug видит ноду как pass-through). Нужно, чтобы выключить «тяжёлую»/
        зависающую ноду (напр. circle_detector) и спокойно тюнить остальную цепочку.

        Тот же bypass — если plugin.state == PluginState.PAUSED (Task 1.9 run-state): пауза
        режет поток. Это не фейл для circuit breaker; в ``plugin_ms`` такой вызов не попадает;
        тег ``inspection_status`` на bypass не ставится (как при enabled == False). Состояние
        читается через getattr — двойники без ``state`` идут как раньше. ``call_produce`` не
        меняется: источник гейтится ``run_event`` в SourceProducer.

        Метка ``paused_by`` (ADR-PM-066): плагин в ``PAUSED`` (при любом ``enabled``) пишет своё
        имя в каждый пропущенный dict-item, кроме маркера, через ``setdefault`` — остаётся имя
        первого. При ``enabled=False`` на обязательном пути ставится ``not_inspected``. Дальше метка
        переносится ``_carry_paused_by`` и работающими плагинами не снимается.

        F2 (ревью 2026-07-13): после получения outputs системные поля кадра
        (trace_id/capture_ts/frame_hops) переносятся из items в каждый output, если
        плагин их не поставил сам — см. модульную ``_carry_system_fields``. Плагины
        НЕ трогаем по одному — перенос в этом единственном месте покрывает всех.
        """
        self._run_pre(plugin, "process", items)
        # state читается ОДИН раз: pause/resume идут с другого потока, и второе чтение после resume дало бы
        # пропущенный process() без метки (сырой кадр уходит как обработанный).
        paused = getattr(plugin, "state", None) == PluginState.PAUSED
        if getattr(plugin, "enabled", True) and not paused:
            # 4.7d-2b: маркер не несёт кадра/детекций — порты на нём не проверяются. Фильтр — по ITEM, а не
            # по коллекции: маркерный вход не должен пропускать невалидный НЕмаркерный выход (и наоборот).
            if self._validate_ports:
                self._validate_non_markers(plugin, "input", items)
            t0 = time.perf_counter()
            outputs = plugin.process(items)
            self._note_ms(plugin, (time.perf_counter() - t0) * 1000.0)
            if self._validate_ports:
                self._validate_non_markers(plugin, "output", outputs)
        else:
            outputs = items  # bypass (enabled=False или PAUSED): кадр без обработки, порты не проверяем
            if paused:
                skipped = 0
                for item in items:
                    if isinstance(item, dict) and not is_marker(item):
                        item.setdefault("paused_by", plugin.name)
                        skipped += 1
                with self._ms_lock:
                    self.paused_bypass_items += skipped
            else:
                for item in items:
                    if isinstance(item, dict) and "inspection_key" in item and not is_marker(item):
                        item["inspection_status"] = "not_inspected"
        _carry_system_fields(items, outputs)
        _carry_paused_by(items, outputs)
        self._run_post(plugin, "process", items, outputs)
        return outputs

    @staticmethod
    def _validate_non_markers(plugin: "ProcessModulePlugin", direction: str, items: list[dict]) -> None:
        """Проверить порты только на НЕмаркерных items; пустой остаток — нечего проверять."""
        rest = [x for x in items if not is_marker(x)]
        if rest:
            validate_items_against_ports(plugin.name, direction, getattr(plugin, f"{direction}s", []), rest)

    def call_produce(self, plugin: "ProcessModulePlugin") -> list[dict]:
        """Вызвать plugin.produce() с хуками. Исключение плагина пробрасывается."""
        self._run_pre(plugin, "produce", None)
        t0 = time.perf_counter()
        outputs = plugin.produce()
        self._note_ms(plugin, (time.perf_counter() - t0) * 1000.0)
        if self._validate_ports:
            validate_items_against_ports(plugin.name, "output", getattr(plugin, "outputs", []), outputs)
        self._run_post(plugin, "produce", None, outputs)
        return outputs

    def plugin_ms(self) -> dict[str, float]:
        """Копия EMA (alpha 0.1) времени process()/produce() по имени плагина, мс.

        Считает ТОЛЬКО сам вызов плагина: хуки, валидация портов и bypass
        (enabled=False) в цифру не попадают; упавший плагин не пишет ничего.
        """
        with self._ms_lock:
            return dict(self._ms_ema)

    def _note_ms(self, plugin: "ProcessModulePlugin", ms: float) -> None:
        key = getattr(plugin, "name", None) or type(plugin).__name__
        with self._ms_lock:
            ema = self._ms_ema.get(key)
            # Первый сэмпл — начальное значение; дальше ema += 0.1 * (x - ema).
            self._ms_ema[key] = ms if ema is None else ema + 0.1 * (ms - ema)

    # ------------------------------------------------------------------ #
    #  Внутреннее: изоляция хуков                                         #
    # ------------------------------------------------------------------ #

    def _run_pre(self, plugin: "ProcessModulePlugin", method: str, inputs: list[dict] | None) -> None:
        for hook in self._pre_hooks:
            try:
                hook(plugin, method, inputs)
            except Exception as e:  # noqa: BLE001 — наблюдатель не должен ронять pipeline
                self._log_error(f"PluginRunner pre-hook error ({plugin.name}.{method}): {e}")

    def _run_post(
        self,
        plugin: "ProcessModulePlugin",
        method: str,
        inputs: list[dict] | None,
        outputs: list[dict],
    ) -> None:
        for hook in self._post_hooks:
            try:
                hook(plugin, method, inputs, outputs)
            except Exception as e:  # noqa: BLE001 — наблюдатель не должен ронять pipeline
                self._log_error(f"PluginRunner post-hook error ({plugin.name}.{method}): {e}")
