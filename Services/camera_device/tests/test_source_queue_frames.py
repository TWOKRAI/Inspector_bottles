# -*- coding: utf-8 -*-
"""Слепые приёмочные тесты T13: очередь кадров источника камеры (`source_queue_frames`, метрика `overwritten`).

Purpose: закрепить контракт очереди перед реализацией. Вместо одного слота `CameraDevicePlugin` хранит
до K последних кадров (K = register `source_queue_frames`, умолчание 4, 1 = прежнее поведение: только
последний кадр); `produce()` забирает всё накопленное и отдаёт items в порядке `seq_id`; кадр, вытесненный
из полной очереди, считается метрикой `overwritten`, которая публикуется рядом с `frames`; `dropped`
(битые кадры) не меняется.

Написаны ДО кода по вырезке DESIGN/CONTRACT/ACCEPTANCE задачи T13, без чтения реализации. Плагин настоящий
(`PluginContext` над `MockProcessServices`, настоящий `WorkerManager`), порт — фейк (как в `test_plugin_base.py`),
кадр доставляется настоящим `_on_frame(RawFrame)`, забор — настоящим `produce()`. Метрики наблюдаются как в
`test_plugin_observability.py`: подмена `ctx.publish_metric` пишет пары `(имя, значение)`, окно публикации
сжато `_TICK_S = 0.0`. Register задаётся конфигом до `configure()`. Ожидаемые значения — литералы ACCEPTANCE.
Часть пунктов ожидаемо красная до кода (очереди ещё нет); `test_produce_drains_queue_...` — защита прежнего
поведения (зелёная и до кода).
"""

from __future__ import annotations

import threading
import time

import pytest

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.worker_module import WorkerManager
from Services.camera_device import plugin_base
from Services.camera_device.interface import RawFrame
from Services.camera_device.plugin_base import CameraDevicePlugin
from Services.camera_device.testing.fake_port import make_port

__all__: list[str] = []

PROCESS_NAME = "cam_queue"
BASE_CFG = {"auto_start": False, "camera_id": 3, "device_select": "serial", "device_serial": "FAKE-0001"}

# Паспорт прогона «25 кадр/с, опрос 25 Гц, 4 с» (секунды).
FRAME_PERIOD_S = 0.04
FRAMES_TOTAL = 100
POLL_PHASE_S = 0.015  # обычный опрос: через 15 мс после кадра j, кадр j+1 ещё не пришёл (до него 25 мс)
POLL_LATE_PHASE_S = 0.065  # запоздавший опрос: после кадра j+1 (он в +40 мс; запас на сон Windows ~16 мс)
POLL_LATE_EVERY = 5  # каждый пятый опрос запаздывает: между опросами оказывается два кадра


# ---------------------------------------------------------------------------------------------- #
# Каркас
# ---------------------------------------------------------------------------------------------- #


def _frame(number: int) -> RawFrame:
    """Кадр 4x2 mono8, все 8 байт равны `number`: по содержимому item видно, чей это кадр."""
    return RawFrame(bytearray([number % 256]) * 8, 4, 2, "mono8", number)


class _Rig:
    """Плагин над фейковым портом; опубликованные метрики копятся в `published` как `(имя, значение)`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, cfg: dict) -> None:
        self.port = make_port(frame_period_s=0.02)
        monkeypatch.setattr(plugin_base, "create_port", lambda driver: self.port)
        monkeypatch.setattr(plugin_base, "_TICK_S", 0.0)  # каждый produce() публикует метрики
        config = {**BASE_CFG, **cfg}
        self.published: list[tuple[str, object]] = []
        self.services = MockProcessServices(name=PROCESS_NAME, config=config)
        self.wm = WorkerManager("test_cam_queue")
        self.services.worker_manager = self.wm
        self.ctx = PluginContext(services=self.services, config=config, plugin_name=CameraDevicePlugin.name)
        publish = self.ctx.publish_metric
        self.ctx.publish_metric = lambda name, value: (self.published.append((name, value)), publish(name, value))[0]
        self.plugin = CameraDevicePlugin()
        self.plugin.configure(self.ctx)

    def feed(self, *numbers: int) -> None:
        for number in numbers:
            self.plugin._on_frame(_frame(number))

    def poll(self) -> list[dict]:
        """`produce()` с дедлайном: зависший забор не вешает набор."""
        return _bounded(self.plugin.produce)

    def metric(self, name: str) -> object:
        """Последнее опубликованное значение метрики; метрики нет -> AssertionError с перечнем имён."""
        values = [value for published_name, value in self.published if published_name == name]
        assert values, f"метрика {name!r} не публиковалась; опубликованы: {sorted({n for n, _ in self.published})}"
        return values[-1]

    def close(self) -> None:
        if hasattr(self.plugin, "_session"):  # configure не дошёл до конца — освобождать нечего
            self.plugin.shutdown(self.ctx)
        self.wm.stop_all_workers(2.0)


def _bounded(fn, seconds: float = 10.0):
    """Вызов в daemon-потоке с дедлайном; исключение вызова пробрасывается."""
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — пробрасываем в поток теста как есть
            box["exc"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"вызов не вернулся за {seconds} с"
    if "exc" in box:
        raise box["exc"]
    return box.get("value")


@pytest.fixture
def make(monkeypatch):
    rigs: list[_Rig] = []

    def factory(**cfg) -> _Rig:
        rig = _Rig(monkeypatch, cfg)
        rigs.append(rig)
        return rig

    yield factory
    for rig in rigs:
        rig.close()


@pytest.mark.parametrize(("depth", "overwritten"), [(4, 8), (12, 0)])
def test_reader_burst_after_200ms_at_57fps(make, depth, overwritten):
    """До 12 кадров за 200 мс. Первый кадр после опустошения доступен без ожидания."""
    rig = make(source_queue_frames=depth)
    rig.feed(*range(1, 13))
    assert _seq(rig.poll()) == list(range(overwritten + 1, 13))
    assert rig.metric("overwritten") == overwritten
    rig.feed(13)
    assert _seq(rig.poll()) == [13]
    assert rig.metric("captured_total") == 13
    assert rig.metric("source_skipped_total") == overwritten


@pytest.mark.parametrize(
    "error", ["lost_packets", "lost_frames", "trigger_lost", "overwritten", "queue_cleared", "dropped"]
)
def test_capture_integrity_is_independent_of_resettable_metrics(make, error):
    rig = make(source_queue_frames=1 if error == "overwritten" else 4)
    first = _frame(100)
    first.trigger_index = 100
    rig.plugin._on_frame(first)
    assert rig.plugin.capture_error() == ""
    second = _frame(102 if error == "lost_frames" else 101)
    second.trigger_index = 102 if error == "trigger_lost" else 101
    if error == "lost_packets":
        second.lost_packets = 1
    if error == "dropped":
        second.data.clear()
    rig.plugin._on_frame(second)
    if error == "queue_cleared":
        rig.plugin._clear_queue()
    items = rig.poll()
    if error == "lost_packets":
        assert items[1]["inspection_status"] == "not_inspected"
    rig.plugin.cmd_reset_stats({})
    assert rig.plugin.capture_error() == error


@pytest.mark.parametrize("driver", ["mvs", "mvcr"])
@pytest.mark.parametrize(("number", "reason"), [(100, "duplicate_frame_num"), (99, "inverted_frame_num")])
def test_invalid_vendor_frame_number_marks_item_and_latches_error(make, driver, number, reason):
    rig = make(driver=driver, source_queue_frames=4)
    rig.feed(100, number, 101)
    items = rig.poll()
    assert _seq(items) == [1, 2, 3]
    assert items[1]["inspection_status"] == "not_inspected"
    assert items[1]["frame_counter_error"] == reason
    assert "inspection_status" not in items[0] and "inspection_status" not in items[2]
    assert rig.metric("lost_frames") == 0
    rig.plugin.cmd_reset_stats({})
    assert rig.plugin.capture_error() == reason


@pytest.mark.parametrize("driver", ["mvs", "mvcr"])
@pytest.mark.parametrize(
    ("numbers", "lost"),
    [
        ((0xFFFFFFFE, 0xFFFFFFFF, 0, 1), 0),
        ((0xFFFFFFFE, 1), 2),  # UINT32 max and zero missing across rollover
    ],
)
def test_unsigned_vendor_frame_counter_rollover(make, driver, numbers, lost):
    rig = make(driver=driver, source_queue_frames=4)
    rig.feed(*numbers)
    assert all("frame_counter_error" not in item for item in rig.poll())
    assert rig.metric("lost_frames") == lost
    assert rig.plugin.capture_error() == ("lost_frames" if lost else "")


@pytest.mark.parametrize("boundary", ["opening", "armed", "reconnect", "regrab"])
def test_vendor_frame_counter_starts_at_new_anchor_on_acquisition_boundary(make, boundary):
    rig = make(driver="mvcr", source_queue_frames=4)
    rig.feed(1000)
    rig.poll()
    if boundary == "regrab":
        rig.plugin._on_timing("regrab", 0.01)
    elif boundary == "reconnect":
        rig.plugin._on_state("lost", "grabbing")
    else:
        rig.plugin._on_state("grabbing", boundary)
    rig.feed(1, 2)
    assert all("inspection_status" not in item for item in rig.poll())
    assert rig.plugin.capture_error() == ""


def test_reader_zero_trigger_is_unknown_and_duplicate_positive_trigger_may_be_a_burst(make):
    rig = make(driver="mvcr", source_queue_frames=12)
    for frame_number, trigger in enumerate((0, 0, 4, 4, 5, 0, 0, 999, 1000), start=1):
        raw = _frame(frame_number)
        raw.trigger_index = trigger
        rig.plugin._on_frame(raw)
    assert len(rig.poll()) == 9
    assert rig.metric("trigger_lost") == 0
    assert rig.plugin.capture_error() == ""


def test_unknown_frame_counter_keeps_existing_non_monotonic_contract(make):
    rig = make(source_queue_frames=4)
    rig.feed(10, 10, 9)
    assert all("inspection_status" not in item for item in rig.poll())
    assert rig.plugin.capture_error() == ""


def test_source_balance_includes_session_clear_and_survives_reset(make):
    rig = make(source_queue_frames=4)
    rig.feed(1, 2)
    assert _seq(rig.poll()) == [1, 2]
    assert rig.metric("source_skipped_total") == 0
    rig.feed(3, 4)
    assert rig.plugin._clear_queue() == 2
    rig.plugin.cmd_reset_stats({})
    rig.feed(5)
    assert _seq(rig.poll()) == [5]
    assert rig.metric("captured_total") == 5
    assert rig.metric("pending") == 1
    assert rig.metric("source_skipped_total") == 2
    rig.poll()
    assert rig.metric("pending") == 0
    assert rig.metric("source_skipped_total") == 2


def test_four_concurrent_sources_isolate_overflow(make):
    """Четыре одновременных потока. Медленный потребитель у камеры 0 пропускает половину."""
    rigs = [make(camera_id=i, source_queue_frames=4) for i in range(4)]
    sync = threading.Barrier(5, timeout=10)

    def send(camera, rig):
        for batch in range(32):
            sync.wait()
            for offset in range(1, 5):
                number = batch * 4 + offset
                pixels = bytearray([camera * 32 + batch]) * 8
                rig.plugin._on_frame(RawFrame(pixels, 4, 2, "mono8", number))
            sync.wait()

    threads = [threading.Thread(target=send, args=(i, rig), daemon=True) for i, rig in enumerate(rigs)]
    for thread in threads:
        thread.start()
    received = [[] for _ in rigs]
    try:
        for batch in range(32):
            sync.wait()
            sync.wait()
            for i, rig in enumerate(rigs):
                if i or batch % 2:
                    received[i].extend(rig.plugin.produce())
    finally:
        for thread in threads:
            thread.join(10)
            assert not thread.is_alive()
    for i, rig in enumerate(rigs):
        batches = [b for b in range(32) if i or b % 2]
        assert _seq(received[i]) == [b * 4 + n for b in batches for n in range(1, 5)]
        assert _fill(received[i]) == [i * 32 + b for b in batches for _ in range(4)]
        assert all(item["camera_id"] == i for item in received[i])
        assert rig.metric("overwritten") == (0 if i else 64)
        assert rig.metric("lost_frames") == rig.metric("dropped") == 0


def _seq(items: list[dict]) -> list[int]:
    return [item["seq_id"] for item in items]


def _fill(items: list[dict]) -> list[int]:
    """Содержимое кадра каждого item (первый пиксель): номер кадра, который туда лёг."""
    return [int(item["frame"][0, 0]) for item in items]


# ---------------------------------------------------------------------------------------------- #
# Доставка нескольких кадров между опросами
# ---------------------------------------------------------------------------------------------- #


def test_three_frames_between_polls_all_delivered(make):
    """3 кадра между опросами при умолчании K=4 -> 3 items с seq_id 1, 2, 3 (до правки один item с seq_id 3).

    Содержимое кадров 1, 2, 3 не склеено: очередь держит три разных буфера, а не один переписанный.
    """
    rig = make()
    rig.feed(1, 2, 3)
    items = rig.poll()
    assert _seq(items) == [1, 2, 3]
    assert [item["device_frame_num"] for item in items] == [1, 2, 3]
    assert _fill(items) == [1, 2, 3]


def test_exactly_k_frames_all_delivered_none_overwritten(make):
    """Граница очереди, нижняя сторона: ровно K=4 кадра -> 4 items, `overwritten == 0` (ничего не вытеснено)."""
    rig = make()
    rig.feed(1, 2, 3, 4)
    items = rig.poll()
    rig.poll()  # второй вызов: тик публикует метрики
    assert _seq(items) == [1, 2, 3, 4]
    assert rig.metric("overwritten") == 0


def test_produce_drains_queue_second_poll_is_empty(make):
    """`produce()` забирает всё: сразу второй вызов даёт пустой список, а новый кадр после него — один item.

    Защита прежнего поведения (зелёная и до кода): забранное не отдаётся повторно.
    """
    rig = make()
    assert not rig.plugin.output_ready_event.is_set()
    rig.feed(1, 2)
    assert rig.plugin.output_ready_event.is_set()
    assert rig.poll() != []  # что именно отдано — проверяют другие тесты; здесь важно, что забрано
    assert not rig.plugin.output_ready_event.is_set()
    assert rig.poll() == []
    rig.feed(3)
    assert rig.plugin.output_ready_event.is_set()
    assert _seq(rig.poll()) == [3]
    rig.feed(4)
    assert rig.plugin._clear_queue() == 1
    assert not rig.plugin.output_ready_event.is_set()


# ---------------------------------------------------------------------------------------------- #
# Переполнение и метрика overwritten
# ---------------------------------------------------------------------------------------------- #


def test_overflow_counts_overwritten(make):
    """K=4 и 6 кадров -> 4 items с seq_id 3, 4, 5, 6; `overwritten == 2`; `dropped == 0` (вытеснение не брак)."""
    rig = make(source_queue_frames=4)
    rig.feed(1, 2, 3, 4, 5, 6)
    items = rig.poll()
    rig.poll()  # второй вызов: тик публикует метрики
    assert _seq(items) == [3, 4, 5, 6]
    assert _fill(items) == [3, 4, 5, 6]
    assert rig.metric("pending_peak") == 4
    assert rig.metric("overwritten") == 2
    assert rig.metric("dropped") == 0


def test_overwritten_metric_published(make):
    """Метрика `overwritten` публикуется рядом с `frames` и `dropped`, значение накопительное.

    Решение: публикуется всегда (как `dropped`), в том числе 0 без вытеснений; значение — счёт с начала работы,
    не приращение за окно. Без вытеснений 2 кадра -> 0; после забора ещё 5 кадров при K=4 (очередь пуста,
    пятый кадр вытесняет первый из них) -> 1.
    """
    rig = make()
    rig.feed(1, 2)
    rig.poll()
    rig.poll()
    names = {name for name, _ in rig.published}
    assert {"frames", "dropped", "overwritten"} <= names
    assert rig.metric("overwritten") == 0
    rig.feed(3, 4, 5, 6, 7)  # очередь пуста после забора: 5 кадров на K=4 -> вытеснен один (кадр 3)
    rig.poll()
    rig.poll()
    assert rig.metric("overwritten") == 1


def test_broken_frame_counts_dropped_not_overwritten(make):
    """Битый кадр (длина буфера 3, нужно 12) -> `dropped == 1`, `overwritten == 0`: счётчики не смешаны."""
    rig = make()
    rig.plugin._on_frame(RawFrame(data=bytearray(3), width=2, height=2, pixel_format="rgb8", frame_num=1, extras={}))
    rig.poll()
    rig.poll()
    assert rig.metric("dropped") == 1
    assert rig.metric("overwritten") == 0


# ---------------------------------------------------------------------------------------------- #
# Порядок
# ---------------------------------------------------------------------------------------------- #


def test_items_in_seq_order(make):
    """Items идут по возрастанию `seq_id`: без переполнения, после переполнения и после повторного забора."""
    rig = make()
    rig.feed(1, 2, 3, 4)
    assert _seq(rig.poll()) == [1, 2, 3, 4]
    rig.feed(5, 6, 7, 8, 9, 10, 11)  # 7 кадров на K=4: остаются 8, 9, 10, 11
    assert _seq(rig.poll()) == [8, 9, 10, 11]
    rig.feed(12, 13)
    assert _seq(rig.poll()) == [12, 13]


# ---------------------------------------------------------------------------------------------- #
# K = 1: прежнее поведение
# ---------------------------------------------------------------------------------------------- #


def test_queue_of_one_keeps_latest_only(make):
    """`source_queue_frames = 1`: 3 кадра -> один item, последний (seq_id 3, содержимое кадра 3); `overwritten == 2`.

    Тот же ввод при умолчании K=4 даёт три items (`test_three_frames_between_polls_all_delivered`): значение
    register'а действительно управляет глубиной.
    """
    rig = make(source_queue_frames=1)
    rig.feed(1, 2, 3)
    items = rig.poll()
    rig.poll()
    assert _seq(items) == [3]
    assert _fill(items) == [3]
    assert rig.metric("overwritten") == 2


# ---------------------------------------------------------------------------------------------- #
# Сквозной прогон: 25 кадр/с, опрос 25 Гц, 4 с
# ---------------------------------------------------------------------------------------------- #


def _sleep_until(deadline: float) -> None:
    remaining = deadline - time.perf_counter()
    if remaining > 0:
        time.sleep(remaining)


def test_paced_25fps_source_25hz_poll_no_loss(make):
    """Источник 25 кадр/с (100 кадров за 4 с) в своём потоке, опрос `produce()` 25 Гц: потеряно 0 (до правки 19 из 100).

    Фаза опроса задана, а не случайна, чтобы тест был красным до кода при любой загрузке машины: опрос j идёт
    через 15 мс после кадра j (на очереди один кадр), а каждый пятый опрос запаздывает на 65 мс и застаёт два
    кадра (j и j+1). До правки слот хранит один кадр: на каждом запоздавшем опросе теряется кадр j (19 потерь).
    Потеря = номер кадра, не дошедший до items; ожидаемый набор — литерал 1..100 с содержимым кадров 1..100.
    """
    rig = make()
    plugin = rig.plugin
    errors: list[BaseException] = []
    start = time.perf_counter() + 0.05

    def source() -> None:
        try:
            for number in range(1, FRAMES_TOTAL + 1):
                _sleep_until(start + number * FRAME_PERIOD_S)
                plugin._on_frame(_frame(number))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    source_thread = threading.Thread(target=source, daemon=True)
    source_thread.start()
    delivered: list[dict] = []
    for poll_no in range(1, FRAMES_TOTAL + 1):
        phase = POLL_LATE_PHASE_S if poll_no % POLL_LATE_EVERY == 0 else POLL_PHASE_S
        _sleep_until(start + poll_no * FRAME_PERIOD_S + phase)
        delivered.extend(rig.poll())
    source_thread.join(10.0)
    assert not source_thread.is_alive(), "поток источника не завершился за 10 с"
    assert errors == []
    delivered.extend(rig.poll())  # остаток после последнего опроса

    assert _seq(delivered) == list(range(1, FRAMES_TOTAL + 1)), (
        f"доставлено {len(delivered)} из {FRAMES_TOTAL}, потеряно {FRAMES_TOTAL - len(delivered)}"
    )
    assert _fill(delivered) == list(range(1, FRAMES_TOTAL + 1))
    rig.poll()
    assert rig.metric("overwritten") == 0
    assert rig.metric("dropped") == 0


@pytest.mark.parametrize(("depth", "burst"), [(8, 5), (24, 17), (10, 5)])
def test_quad_source_burst_before_poll(make, depth, burst):
    """Проверка запаса очереди. Синтетическая пачка, не реконструкция таймингов SDK."""
    rig = make(source_queue_frames=depth)
    numbers = list(range(1, burst + 1))
    rig.feed(*numbers)
    assert _seq(rig.poll()) == numbers
    assert rig.poll() == []
    assert rig.metric("pending_peak") == burst
    assert rig.metric("pending") == 0
    assert rig.metric("queue_age_peak_ms") >= 0
    assert rig.metric("captured_total") == burst
    assert rig.metric("source_skipped_total") == 0
    assert rig.metric("overwritten") == 0
