"""Register считывателя ID3013 на общем ядре `camera_device`."""

from __future__ import annotations

from typing import Annotated, Literal

from multiprocess_framework.modules.process_module.plugins import FieldMeta, register_schema
from Services.camera_device.registers_base import CameraDeviceRegisters


@register_schema("CodeReaderDeviceRegistersV1")
class CodeReaderDeviceRegisters(CameraDeviceRegisters):
    driver: Annotated[
        str,
        FieldMeta(description="Драйвер", info="Плагин code_reader_device всегда работает через mvcr", readonly=True),
    ] = "mvcr"

    trigger_mode: Annotated[
        Literal["Off", "On"],
        FieldMeta(
            description="Режим триггера",
            apply="restart",
            ui_group="trigger",
            enabled_if={"trigger_managed": [True]},
        ),
    ] = "Off"

    trigger_source: Annotated[
        Literal["Line0", "SelfTrigger"],
        FieldMeta(
            description="Источник триггера",
            apply="restart",
            ui_group="trigger",
            enabled_if={"trigger_managed": [True], "trigger_mode": ["On"]},
        ),
    ] = "Line0"

    trigger_period_ms: Annotated[
        int,
        FieldMeta(
            description="Период самотриггера, мс",
            apply="restart",
            ui_group="trigger",
            enabled_if={"trigger_managed": [True], "trigger_source": ["SelfTrigger"]},
            min=0,
            max=180000,
        ),
    ] = 40

    rest_trigger_mode: Annotated[
        Literal["Off", "On"],
        FieldMeta(description="Режим триггера в покое", ui_group="rest", enabled_if={"rest_managed": [True]}),
    ] = "On"

    rest_trigger_source: Annotated[
        Literal["Line0", "SelfTrigger"],
        FieldMeta(description="Источник триггера в покое", ui_group="rest", enabled_if={"rest_managed": [True]}),
    ] = "Line0"

    reader_id: Annotated[
        str,
        FieldMeta(description="ID считывателя", info="Попадает в item — различать несколько приборов"),
    ] = "id3013"

    code_preview_fps: Annotated[
        int,
        FieldMeta(
            description="Частота предпросмотра при обработке кодов, кадр/с",
            info="0 сохраняет каждый кадр. При 1–60 сохраняются все результаты чтения и выборочные изображения.",
            min=0,
            max=60,
            apply="restart",
        ),
    ] = 0

    labels: Annotated[
        list[dict],
        FieldMeta(
            description="Надписи на кадре",
            info="Шаблоны overlay для overlay_draw; цвет и размер задаёт color_table получателя",
        ),
    ] = [
        {
            "per": "frame",
            "template": "{status} | ok {ok} / no {no} / bad {bad}",
            "anchor": "frame",
            "xy": [10, 70],
            "group": "status_{state}",
        },
        {"per": "code", "template": "{code}", "anchor": "corner0", "dx": 0, "dy": 0, "group": "code_text_{state}"},
    ]

    last_code: Annotated[str, FieldMeta(description="Последний код", readonly=True)] = ""
    last_status: Annotated[str, FieldMeta(description="Статус последнего кадра", readonly=True)] = ""
    total_reads: Annotated[int, FieldMeta(description="Кадров с читаемым кодом", readonly=True)] = 0
    no_reads: Annotated[int, FieldMeta(description="Кадров без кода", readonly=True)] = 0
    bad_reads: Annotated[int, FieldMeta(description="Кадров с нечитаемым кодом", readonly=True)] = 0
