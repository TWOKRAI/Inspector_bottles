"""Авторские hazard-тесты ``read_field`` за пределами таблицы спеки (check-02, круг 1).

Слепой файл ``test_read_field.py`` покрывает таблицу v4; здесь — входы, которых в ней нет
(раздел 6 задания, п. 5: каждое обещание докстринга проверяется входом вне таблицы):

- D1: нечисловая граница поля (``datetime.date`` в ``gt``/``ge``/``le``) — ``format(x, ".15g")``
  на ней бросает; читатель обязан отдать умолчание поля и запасной текст, а не исключение.
  Числовые причины (``не больше 0`` / ``меньше 0`` / ``больше 60``) при этом не меняются.
- D2: поле с ``alias`` — значение, поданное по имени поля, судится (``by_name=True``),
  а не пропускается молча с умолчанием.
- D3 (check-02b, блок А): целочисленная граница за пределами ``float`` (``le=10**400``) —
  ``format(x, ".15g")`` на ней бросает ``OverflowError``; читатель обязан отдать
  умолчание поля и запасной текст.

Ожидания — литералы; схемы объявлены на уровне модуля. Всё синхронное, потоков нет.
"""

from __future__ import annotations

import datetime
from typing import Annotated

from pydantic import BaseModel, Field


def _api(name: str):
    import multiprocess_framework.modules.data_schema_module as facade

    return getattr(facade, name)


# -- D1: нечисловые границы ---------------------------------------------------------------------


class _DateGt(BaseModel):
    """``gt`` по дате: значение ниже границы даёт ``greater_than`` с ``ctx['gt']`` типа ``date``."""

    k: datetime.date = Field(datetime.date(2021, 1, 1), gt=datetime.date(2020, 1, 1))


class _DateGe(BaseModel):
    k: datetime.date = Field(datetime.date(2021, 1, 1), ge=datetime.date(2020, 1, 1))


class _DateLe(BaseModel):
    k: datetime.date = Field(datetime.date(2020, 1, 1), le=datetime.date(2021, 1, 1))


def test_d1_non_numeric_gt_bound_gives_default_and_fallback_text():
    value, reason = _api("read_field")(_DateGt, "k", datetime.date(2019, 1, 1))
    assert (value, reason) == (datetime.date(2021, 1, 1), "значение не подходит")


def test_d1_non_numeric_ge_bound_gives_default_and_fallback_text():
    value, reason = _api("read_field")(_DateGe, "k", datetime.date(2019, 1, 1))
    assert (value, reason) == (datetime.date(2021, 1, 1), "значение не подходит")


def test_d1_non_numeric_le_bound_gives_default_and_fallback_text():
    value, reason = _api("read_field")(_DateLe, "k", datetime.date(2022, 1, 1))
    assert (value, reason) == (datetime.date(2020, 1, 1), "значение не подходит")


def test_d1_valid_date_is_returned_without_reason():
    assert _api("read_field")(_DateGt, "k", datetime.date(2021, 5, 5)) == (datetime.date(2021, 5, 5), None)


# -- D1: числовые причины не изменились ------------------------------------------------------------


class _NumGt(BaseModel):
    k: Annotated[float, Field(gt=0, strict=True, allow_inf_nan=False)] = 5.0


class _NumGeLe(BaseModel):
    k: Annotated[float, Field(ge=0, le=60, strict=True, allow_inf_nan=False)] = 5.0


def test_d1_numeric_bound_texts_are_unchanged():
    read_field = _api("read_field")
    assert read_field(_NumGt, "k", -1) == (5.0, "не больше 0")
    assert read_field(_NumGeLe, "k", -1) == (5.0, "меньше 0")
    assert read_field(_NumGeLe, "k", 61) == (5.0, "больше 60")


# -- D2: поле с alias ------------------------------------------------------------------------------


class _Aliased(BaseModel):
    k: float = Field(5.0, alias="kk", strict=True)


def test_d2_garbage_by_field_name_is_judged_not_silently_defaulted():
    assert _api("read_field")(_Aliased, "k", "garbage") == (5.0, "строка, нужно число")


def test_d2_valid_value_by_field_name_is_returned():
    assert _api("read_field")(_Aliased, "k", 7.5) == (7.5, None)


# -- D3: целочисленная граница за пределами float (check-02b, блок А) -------------------------------


class _HugeLe(BaseModel):
    k: int = Field(5, le=10**400)


class _HugeGe(BaseModel):
    k: int = Field(5, ge=10**400)


class _HugeGt(BaseModel):
    k: int = Field(5, gt=10**400)


def test_d3_huge_int_le_bound_gives_default_and_fallback_text():
    assert _api("read_field")(_HugeLe, "k", 10**401) == (5, "значение не подходит")


def test_d3_huge_int_ge_bound_gives_default_and_fallback_text():
    assert _api("read_field")(_HugeGe, "k", 5) == (5, "значение не подходит")


def test_d3_huge_int_gt_bound_gives_default_and_fallback_text():
    assert _api("read_field")(_HugeGt, "k", 5) == (5, "значение не подходит")
