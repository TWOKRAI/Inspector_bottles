# -*- coding: utf-8 -*-
"""
DataValidator — валидатор данных на основе Pydantic v2.

Предоставляет удобные статические методы для валидации данных по Pydantic схемам.

Также — общий читатель одного ключа конфига по полю схемы (задача JIW, спека v4):
``read_field`` судит значение тем же вызовом ``model_validate``, что строгая дверь
схемы; ``warn_rejected`` — голос (писатель приходит параметром ``warn``, сам читатель
ничего не логирует); ``check_field`` — единственная сборка «прочитать + предупредить»;
``read_config_key`` — словарный уровень с ключом режима ``config_check``.
"""

from collections.abc import Callable
from typing import Any, Dict, List, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class DataValidator:
    """
    Валидатор данных на основе Pydantic v2.

    Все методы статические — не требует создания экземпляра.
    """

    @staticmethod
    def validate(
        data: Dict[str, Any],
        model_class: Type[T],
        strict: bool = False,
    ) -> tuple[bool, Optional[T], Optional[str]]:
        """
        Валидировать данные по модели.

        Returns:
            (успех, экземпляр модели или None, сообщение об ошибке или None)

        Example:
            class Config(BaseModel):
                log_level: str = "INFO"

            success, instance, error = DataValidator.validate({"log_level": "DEBUG"}, Config)
            if success:
                print(instance.log_level)
        """
        try:
            instance = model_class.model_validate(data, strict=strict)
            return True, instance, None
        except ValidationError as e:
            error_msg = "; ".join([f"{err['loc']}: {err['msg']}" for err in e.errors()])
            return False, None, error_msg

    @staticmethod
    def validate_json(
        json_str: str,
        model_class: Type[T],
        strict: bool = False,
    ) -> tuple[bool, Optional[T], Optional[str]]:
        """
        Валидировать JSON строку по модели.

        Returns:
            (успех, экземпляр модели или None, сообщение об ошибке или None)
        """
        try:
            instance = model_class.model_validate_json(json_str, strict=strict)
            return True, instance, None
        except ValidationError as e:
            error_msg = "; ".join([f"{err['loc']}: {err['msg']}" for err in e.errors()])
            return False, None, error_msg
        except Exception as e:
            return False, None, f"Ошибка парсинга JSON: {str(e)}"

    @staticmethod
    def validate_partial(
        data: Dict[str, Any],
        model_class: Type[T],
        strict: bool = False,
    ) -> tuple[bool, Optional[T], Optional[str]]:
        """
        Частичная валидация данных.

        Валидирует только переданные поля, остальные игнорируются.
        Полезно для обновления части данных модели.

        Returns:
            (успех, экземпляр модели или None, сообщение об ошибке или None)
        """
        try:
            instance = model_class()
            for key, value in data.items():
                if hasattr(instance, key):
                    setattr(instance, key, value)
            validated = model_class.model_validate(instance.model_dump(), strict=strict)
            return True, validated, None
        except ValidationError as e:
            error_msg = "; ".join([f"{err['loc']}: {err['msg']}" for err in e.errors()])
            return False, None, error_msg
        except Exception as e:
            return False, None, f"Ошибка валидации: {str(e)}"

    @staticmethod
    def get_validation_errors(
        data: Dict[str, Any],
        model_class: Type[T],
        strict: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Получить список ошибок валидации без создания экземпляра.

        Returns:
            Список словарей с ошибками валидации (пустой если данные валидны).
        """
        try:
            model_class.model_validate(data, strict=strict)
            return []
        except ValidationError as e:
            return e.errors()

    @staticmethod
    def is_valid(
        data: Dict[str, Any],
        model_class: Type[T],
        strict: bool = False,
    ) -> bool:
        """
        Проверить валидность данных без создания экземпляра.

        Returns:
            True если данные валидны, False иначе.
        """
        try:
            model_class.model_validate(data, strict=strict)
            return True
        except ValidationError:
            return False

    @staticmethod
    def validate_nested(
        data: Dict[str, Any],
        model_class: Type[T],
        nested_path: str,
        strict: bool = False,
    ) -> tuple[bool, Optional[T], Optional[str]]:
        """
        Валидировать вложенную структуру данных.

        Args:
            nested_path: Путь к вложенной структуре (точечная нотация)

        Returns:
            (успех, экземпляр модели или None, сообщение об ошибке или None)

        Example:
            data = {"config": {"log_level": "DEBUG"}}
            success, instance, error = DataValidator.validate_nested(data, LoggerConfig, "config")
        """
        from .helpers import get_nested_value

        nested_data = get_nested_value(data, nested_path)
        if nested_data is None:
            return False, None, f"Путь {nested_path} не найден в данных"

        if not isinstance(nested_data, dict):
            return False, None, f"Значение по пути {nested_path} не является словарем"

        return DataValidator.validate(nested_data, model_class, strict)


# ---------------------------------------------------------------------------
# Общий читатель одного ключа конфига по полю схемы (задача JIW, спека v4)
# ---------------------------------------------------------------------------

#: Имя ключа режима проверки в словаре-конфиге.
_MODE_KEY = "config_check"

_MODE_OFF = "off"
_MODE_WARN = "warn"

#: Запасная причина для типа ошибки вне таблицы (защита от смены версии Pydantic).
_FALLBACK_REASON = "значение не подходит"


def _bound_reason(prefix: str, bound: Any) -> str:
    """Граница в тексте причины: ``.15g`` (``:g`` дал бы 6 цифр: ``5184000.0`` -> ``5.184e+06``).

    Нечисловая граница (``date`` и т.п.) форматируется с ошибкой — тогда запасной текст:
    читатель не бросает на негодном значении, какой бы ни была граница поля.
    ``OverflowError`` — целочисленная граница за пределами ``float`` (``le=10**400``).
    """
    try:
        return f"{prefix} {format(bound, '.15g')}"
    except (TypeError, ValueError, OverflowError):
        return _FALLBACK_REASON


def _reject_reason(raw: Any, error: ValidationError) -> str:
    """Причина брака по типу ошибки и классу входа; значение входа в текст не попадает.

    ``msg`` и ``input`` ошибки не читаются. Границы из ``ctx`` числовых полей приходят как
    ``float``; нечисловые (``date`` и т.п.) уходят в запасной текст (:func:`_bound_reason`).
    """
    err = error.errors()[0]
    etype = err["type"]
    if etype == "float_type":
        if isinstance(raw, bool):
            return "bool, нужно число"
        if isinstance(raw, str):
            return "строка, нужно число"
        if isinstance(raw, int):
            return "не конечное число"  # int за пределами float
        return f"тип {type(raw).__name__}, нужно число"
    if etype == "finite_number":
        return "не конечное число"
    ctx = err.get("ctx") or {}
    if etype == "greater_than":
        return _bound_reason("не больше", ctx.get("gt"))
    if etype == "greater_than_equal":
        return _bound_reason("меньше", ctx.get("ge"))
    if etype == "less_than_equal":
        return _bound_reason("больше", ctx.get("le"))
    return _FALLBACK_REASON


def read_field(schema_cls: type[BaseModel], key: str, raw: Any) -> tuple[Any, str | None]:
    """Значение ключа по полю схемы: ``(значение или умолчание поля, причина | None)``.

    Судья — один вызов ``schema_cls.model_validate({key: raw})``: тот же, что у строгой
    двери схемы. Причина — по таблице типов ошибок (``float_type`` — по классу входа:
    ``bool`` -> ``str`` -> ``int`` («не конечное число») -> иной тип; затем
    ``finite_number``, нижняя и верхняя границы); тип ошибки вне таблицы — запасной текст.
    ``None`` — обычное значение (``тип NoneType, нужно число``): «ключа нет» решает
    вызывающий. На негодном значении не бросает; значение входа в результат и причину
    не попадает.

    Pre: ``key`` объявлен в ``schema_cls.model_fields`` (чужой ключ — ``KeyError``, как у
    ``run_config_value``); у всех полей схемы статическое умолчание (стражится тестом
    ``test_config_key_schemas_pre.py``). У поля с ``alias`` вход подаётся по ИМЕНИ поля
    (судится с ``by_name=True``, pydantic >= 2.13): значение под самим alias читатель не ждёт.
    Исключение валидатора схемы, отличное от ``ValidationError``, читатель не ловит
    (пример: ``mode="before"`` с ``x.strip()`` на ``5`` -> ``AttributeError``).
    """
    default = schema_cls.model_fields[key].default
    try:
        model = schema_cls.model_validate({key: raw}, by_name=True)
    except ValidationError as exc:
        return default, _reject_reason(raw, exc)
    return getattr(model, key), None


def check_mode(raw: Any) -> str:
    """Режим из ключа ``config_check``: ``"off"`` -> ``"off"``; всё прочее (в том числе мусор) -> ``"warn"``."""
    return _MODE_OFF if isinstance(raw, str) and raw == _MODE_OFF else _MODE_WARN


def warn_rejected(
    reason: str | None,
    *,
    key: str,
    default: Any,
    scope: str,
    mode: str = _MODE_WARN,
    warn: Callable[[str], None] | None = None,
) -> None:
    """Голос: одна строка про отклонённое значение. ``reason is None`` — пустая операция.

    Строка ``f"{scope}: {key} негоден — {reason}; взято {default}"`` уходит одним вызовом
    ``warn``; ``mode="off"`` и ``warn=None`` — ничего; любой ``mode``, кроме ``"off"``,
    ведёт себя как ``"warn"``. Вызов ``warn`` обёрнут в ``try/except Exception``: отказ
    писателя не меняет результат вызывающего. Отдельно от ``read_field``: читатель чист,
    голос подключает вызывающий.
    """
    if reason is None or mode == _MODE_OFF or warn is None:
        return
    try:
        warn(f"{scope}: {key} негоден — {reason}; взято {default}")
    except Exception:  # nosec B110 — отказ писателя не отменяет замену на умолчание
        pass


def check_field(
    schema_cls: type[BaseModel],
    key: str,
    raw: Any,
    *,
    scope: str,
    mode: str = _MODE_WARN,
    warn: Callable[[str], None] | None = None,
) -> Any:
    """Уровень значения: ``read_field`` + одна строка в ``warn`` на браке. Копий этой сборки нет.

    Возвращает годное значение или умолчание поля; голос и режим — как у ``warn_rejected``.
    """
    value, reason = read_field(schema_cls, key, raw)
    if reason is not None:
        warn_rejected(reason, key=key, default=value, scope=scope, mode=mode, warn=warn)
    return value


def read_config_key(
    schema_cls: type[BaseModel],
    cfg: Any,
    key: str,
    *,
    scope: str,
    warn: Callable[[str], None] | None = None,
) -> Any:
    """Словарный уровень: значение ``key`` из словаря-конфига по полю схемы.

    ``cfg`` не словарь или ключа нет -> умолчание поля МОЛЧА; ключ есть (в том числе со
    значением ``None``) -> ``check_field`` с режимом из ``config_check`` того же словаря.
    ``config_check`` — не поле схемы: мусор в нём обязан давать ``warn``, а не отказ.

    Pre: ``key`` объявлен в ``schema_cls`` (иначе ``KeyError`` — проверяется до чтения
    словаря). Post: годное значение или умолчание поля; негодное -> одна строка в ``warn``
    (кроме ``mode="off"``, ``warn=None``).
    """
    default = schema_cls.model_fields[key].default
    if not isinstance(cfg, dict) or key not in cfg:
        return default
    return check_field(schema_cls, key, cfg[key], scope=scope, mode=check_mode(cfg.get(_MODE_KEY)), warn=warn)
