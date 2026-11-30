"""Группа записи: разбор каталога ``groups`` и правил ``classify``, сортировщик ``Table.assign`` (1.8).

Purpose: ``build_table(groups, rules)`` разбирает секцию по элементу (чистая функция, кроме строк лога): негодный
элемент выбрасывается один, ``bad`` +1 и одна строка WARNING с кодом причины (``bad_group_id``, ``bad_title``,
``bad_title_i18n``, ``bad_when``, ``bad_field``, ``bad_value``, ``undeclared_group``); значения из конфига в лог не
идут. ``Table.assign(envelope)`` даёт пару (группа, ``rule`` | ``hint`` | ``none``): первое подошедшее правило, иначе
подсказка писателя ``envelope["group"]`` (объявлена — как есть, иначе ближайший объявленный предок), иначе ``""``.
Счётчики подсказки считает журнал (поправка 90, «Счётчики»).
Горячий путь (поправка 90): итог правил кэшируется в самом ``Table``; ключ — кортеж значений полей, названных
хотя бы в одном правиле (``operator.itemgetter``; при пустых правилах не строится), подсказка в ключ не входит;
чтение — одним ``cache.get``; значение ключевого поля длиннее 256 знаков — итог без кэша; потолок 4096 входов,
при переполнении — полная очистка. Объект не меняется после сборки, кроме кэша: журнал заменяет ссылку целиком.
Литералы — ``contract-v1.md``, поправки 86, 89, 90.

Public API:
    ``is_group_id(value) -> bool`` — годна ли форма идентификатора группы.
    ``build_table(groups, rules) -> Table`` — разбор каталога и правил секции.
    ``Table.assign(envelope) -> tuple[str, str]`` — группа записи и чем поставлена.
    ``Table.groups``, ``Table.rules``, ``Table.bad``, ``Table.unknown_keys`` — итог разбора (только чтение);
    ``Table.catalogue()``, ``Table.rule_list()`` — свежие копии для ``journals()``.
Stability: lite — новая форма 1.8; ``is_group_id``, ``build_table``, ``Table.assign`` закреплены карточкой 1.8.
"""

from __future__ import annotations

import operator
import re
from typing import Any

from multiprocess_framework.modules._fallback import FallbackLogger

from .interfaces import CLASSIFY_FIELDS

__all__ = ["Table", "build_table", "is_group_id"]

_log = FallbackLogger(__name__)

# Поправка 90, «Идентификатор»: fullmatch, а не match с $ (он пропускает "a\n").
_GROUP_ID = re.compile(r"[a-z0-9_]+(\.[a-z0-9_]+)*")
_GROUP_ID_MAX = 128
_CACHE_MAX = 4096  # входов кэша итога правил; переполнение — полная очистка
_CACHE_VALUE_MAX = 256  # значение ключевого поля длиннее — итог считается без кэша
_SUBTREE = ".*"
_RULE_KEYS = frozenset({"when", "group"})
_GROUP_KEYS = ("title", "title_i18n")
_FIELDS = frozenset(CLASSIFY_FIELDS)

BY_RULE = "rule"
BY_HINT = "hint"
BY_NONE = "none"


def is_group_id(value: Any) -> bool:
    """Годная форма идентификатора группы: сегменты ``[a-z0-9_]+`` через ``.``, вся строка не длиннее 128.

    Pre: ``value`` — любой объект.
    Post: ``True`` только для ``str`` длиной не больше 128, у которой ``fullmatch(r"[a-z0-9_]+(\\.[a-z0-9_]+)*")``;
        не бросает.
    """
    return isinstance(value, str) and str.__len__(value) <= _GROUP_ID_MAX and _GROUP_ID.fullmatch(value) is not None


class _Condition:
    """Условие одного поля: точные значения и поддеревья по границе точки (``"config.*"``)."""

    __slots__ = ("field", "exact", "prefixes")

    def __init__(self, field: str, exact: frozenset[str], prefixes: tuple[str, ...]) -> None:
        self.field = field
        self.exact = exact  # точные значения и корни поддеревьев
        self.prefixes = prefixes  # корень поддерева + "."

    def matches(self, envelope: dict) -> bool:
        value = envelope[self.field]
        return value in self.exact or value.startswith(self.prefixes)


class _Rule:
    __slots__ = ("conditions", "group")

    def __init__(self, conditions: tuple[_Condition, ...], group: str) -> None:
        self.conditions = conditions
        self.group = group


class Table:
    """Разобранные каталог и правила одного журнала процесса и кэш итога правил.

    ``groups`` — ``{идентификатор: {"title": str, "title_i18n": dict}}``; ``rules`` — годные правила в форме конфига
    по порядку; ``bad`` — выброшено элементов (``group_rule_bad``); ``unknown_keys`` — отброшено лишних ключей
    элементов каталога (``group_unknown_keys``). ``groups`` и ``rules`` наружу не отдаются: копии — ``catalogue()``
    и ``rule_list()``.
    """

    __slots__ = ("groups", "rules", "bad", "unknown_keys", "_rules", "_key", "_single", "_cache")

    def __init__(
        self, groups: dict[str, dict], rules: list[dict], compiled: list[_Rule], bad: int, unknown_keys: int
    ) -> None:
        self.groups = groups
        self.rules = rules
        self.bad = bad
        self.unknown_keys = unknown_keys
        self._rules = tuple(compiled)
        fields = sorted({condition.field for rule in compiled for condition in rule.conditions})
        self._key = operator.itemgetter(*fields) if fields else None  # при пустых правилах не строится
        self._single = len(fields) == 1  # itemgetter одного поля отдаёт значение, а не кортеж
        self._cache: dict[Any, str] = {}

    def assign(self, envelope: dict) -> tuple[str, str]:
        """Группа записи и чем поставлена: ``(группа, "rule" | "hint" | "none")``; подсказка — ``envelope["group"]``.

        Pre: ``envelope`` — конверт после разбора входа: у полей из правил и у ``group`` значения ``str``.
        Post: ``("<группа правила>", "rule")`` — первое подошедшее правило; иначе ``("<группа>", "hint")`` — подсказка
            годной формы, объявленная или укороченная до объявленного предка; иначе ``("", "none")``. Счётчиков
            не меняет, конверт не меняет; меняет только свой кэш. Зовётся из многих потоков без замка.
        """
        key_of = self._key
        if key_of is not None:
            key = key_of(envelope)
            group = self._cache.get(key)
            if group is None:
                group = self._match(envelope)
                self._remember(key, group)
            if group:
                return group, BY_RULE
        hint = envelope["group"]
        if hint:
            group = self._from_hint(hint)
            if group:
                return group, BY_HINT
        return "", BY_NONE

    def _match(self, envelope: dict) -> str:
        for rule in self._rules:
            for condition in rule.conditions:
                if not condition.matches(envelope):
                    break
            else:
                return rule.group
        return ""

    def _remember(self, key: Any, group: str) -> None:
        values = (key,) if self._single else key
        for value in values:
            if len(value) > _CACHE_VALUE_MAX:
                return  # 4096 ключей с subject по 10 000 знаков — 39 МБ (поправка 90)
        cache = self._cache
        if len(cache) >= _CACHE_MAX:
            cache.clear()
        cache[key] = group

    def _from_hint(self, hint: str) -> str:
        """Объявленная подсказка — как есть; иначе ближайший объявленный предок по границе сегмента; нет — ``""``."""
        if not is_group_id(hint):
            return ""
        groups = self.groups
        while hint not in groups:
            cut = hint.rfind(".")
            if cut < 0:
                return ""
            hint = hint[:cut]
        return hint

    def catalogue(self) -> dict[str, dict]:
        """Свежая копия каталога для ``journals()["groups"]`` (поправка 90, «Каталог»)."""
        return {
            gid: {"title": entry["title"], "title_i18n": dict(entry["title_i18n"])}
            for gid, entry in self.groups.items()
        }

    def rule_list(self) -> list[dict]:
        """Свежая копия правил для ``journals()["classify"]``: списки в ``when`` — тоже копии."""
        return [
            {
                "when": {
                    field: list(value) if isinstance(value, list) else value for field, value in rule["when"].items()
                },
                "group": rule["group"],
            }
            for rule in self.rules
        ]


def build_table(groups: Any, rules: Any) -> Table:
    """Разобрать каталог и правила по элементу (чистая функция, кроме строк лога).

    Pre: любые ``groups`` и ``rules``; входы не меняются.
    Post: ``Table`` с годными элементами; на каждый выброшенный элемент (и негодный ``title_i18n``) ``bad`` +1 и одна
        строка WARNING с кодом причины и именами типов, без значений; не бросает на негодной форме.

    Args:
        groups: ``{идентификатор: {"title": str, "title_i18n": {язык: str}}}``; не dict — как ``{}``. Не меняется.
        rules: ``[{"when": {поле: условие}, "group": идентификатор}]``; не list — как ``[]``. Не меняется.

    Returns:
        ``Table``. Негодный элемент выбрасывается один: ``bad`` +1 и строка WARNING с кодом причины; негодный
        ``title_i18n`` выбрасывается один (элемент остаётся, ``{}``). Лишний ключ элемента каталога — не брак:
        отбрасывается, ``unknown_keys`` +1 (у выброшенного элемента не считается).
    """
    bad = 0
    unknown_keys = 0
    catalogue: dict[str, dict] = {}
    for gid, entry in list(groups.items()) if isinstance(groups, dict) else ():
        code = _group_fault(gid, entry)
        if code:
            bad += 1
            _warn_dropped("groups", code, gid, entry)
            continue
        i18n = entry.get("title_i18n", {})
        if not _good_i18n(i18n):
            bad += 1
            _warn_dropped("groups.title_i18n", "bad_title_i18n", gid, i18n)
            i18n = {}
        extra = sum(1 for key in entry if key not in _GROUP_KEYS)
        if extra:
            unknown_keys += extra
            _log.warning("конфиг журнала: в элементе groups отброшено лишних ключей: %d (unknown_keys)", extra)
        catalogue[str.__str__(gid)] = {
            "title": str.__str__(entry["title"]),
            "title_i18n": {str.__str__(lang): str.__str__(text) for lang, text in i18n.items()},
        }
    kept: list[dict] = []
    compiled: list[_Rule] = []
    for rule in list(rules) if isinstance(rules, list) else ():
        parsed = _parse_rule(rule, catalogue)
        if isinstance(parsed, str):
            bad += 1
            _warn_dropped("classify", parsed, None, rule)
            continue
        kept.append(parsed[0])
        compiled.append(parsed[1])
    return Table(catalogue, kept, compiled, bad, unknown_keys)


def _group_fault(gid: Any, entry: Any) -> str:
    """Код причины, по которой элемент каталога негоден, или ``""``."""
    if not is_group_id(gid):
        return "bad_group_id"
    if not isinstance(entry, dict) or not isinstance(entry.get("title"), str):
        return "bad_title"
    return ""


def _good_i18n(value: Any) -> bool:
    return isinstance(value, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())


def _parse_rule(rule: Any, catalogue: dict[str, dict]) -> tuple[dict, _Rule] | str:
    """Правило в форме конфига и разобранное — или код причины брака."""
    if not isinstance(rule, dict) or set(rule) != _RULE_KEYS:
        return "bad_when"
    when, group = rule["when"], rule["group"]
    if not isinstance(when, dict) or not when:
        return "bad_when"
    if not is_group_id(group):
        return "bad_group_id"
    group = str.__str__(group)
    if group not in catalogue:
        return "undeclared_group"
    shown: dict[str, Any] = {}
    conditions: list[_Condition] = []
    for field, value in list(when.items()):
        if not isinstance(field, str) or field not in _FIELDS:
            return "bad_field"
        condition = _condition(str.__str__(field), value)
        if condition is None:
            return "bad_value"
        shown[str.__str__(field)] = [str.__str__(v) for v in value] if isinstance(value, list) else str.__str__(value)
        conditions.append(condition)
    return {"when": shown, "group": group}, _Rule(tuple(conditions), group)


def _condition(field: str, value: Any) -> _Condition | None:
    """Условие поля: ``str`` или непустой список ``str``; ``"*"`` и ``".*"`` (и в списке) — ``None`` (брак)."""
    items = value if isinstance(value, list) else [value]
    if not items:
        return None
    exact: set[str] = set()
    prefixes: list[str] = []
    for item in items:
        if not isinstance(item, str):
            return None
        text = str.__str__(item)
        if text in ("*", _SUBTREE):
            return None
        if text.endswith(_SUBTREE):
            root = text[: -len(_SUBTREE)]
            exact.add(root)
            prefixes.append(root + ".")
        else:
            exact.add(text)
    return _Condition(field, frozenset(exact), tuple(prefixes))


def _warn_dropped(where: str, code: str, key: Any, value: Any) -> None:
    """``where`` — постоянная строка кода; из настройки в лог идут только имена типов и код причины."""
    _log.warning(
        "конфиг журнала: элемент %s выброшен: %s (ключ %s, значение %s)",
        where,
        code,
        type(key).__name__,
        type(value).__name__,
    )
