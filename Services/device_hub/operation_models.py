"""Purpose: Входы объявленных операций. Старые ручные задания без ключа остаются у драйвера."""

__all__ = ["DeviceArgs", "LineArgs", "ReturnJob", "EnqueueJob", "SetFrequency"]

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class DeviceArgs(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    device_id: str = Field(min_length=1)


class LineArgs(DeviceArgs):
    run_token: str = Field(min_length=1, max_length=128)


class ReturnJob(LineArgs):
    job_id: str = Field(min_length=1, max_length=128)
    char: str = Field(min_length=1, pattern=r"\S")
    slot: int = Field(ge=0)
    x_mm: float
    y_mm: float
    z_mm: float = 0.0
    track_id: str | int | None = None


class EnqueueJob(ReturnJob):
    place_x: float
    place_y: float
    place_z: float = 0.0
    place_rz: float = 0.0
    e_capture: int | None = None


class SetFrequency(DeviceArgs):
    freq_hz: float = Field(validation_alias=AliasChoices("freq_hz", "hz"))
