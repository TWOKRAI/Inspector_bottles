# -*- coding: utf-8 -*-
"""RecipesPresenter — бизнес-логика таба рецептов (MVP).

Pure Python, без Qt-импортов. Управляет CRUD через RecipeStore Protocol:
- load() / on_select() / on_create() / on_duplicate()
- on_delete() / on_set_active() / on_open_in_pipeline()

Task F.4: перешёл с RecipeManager на RecipeStore Protocol.
Presenter больше не трогает файловую систему — вся I/O через store.

«Dict at Boundary»: apply_topology_fn принимает и возвращает dict.
Логирование: if self._logger: self._logger.log_info(...) — silent при logger=None.

Refs: plans/prototype-skeleton-2026-05/phase-5-recipes-manager-v2.md Task 5.6
      plans/2026-05-27_cross-tab-architecture/phase-f-legacy-removal.md Task F.4
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from multiprocess_framework.modules.recipe import RecipeConflict
from multiprocess_framework.modules.recipe.detect import has_top_level_blueprint, nested_blueprint_data
from multiprocess_prototype.domain.commands import ActivateRecipe
from multiprocess_prototype.domain.errors import DomainError
from multiprocess_prototype.frontend.widgets.tabs.services.devices_common.reply import unwrap_reply

if TYPE_CHECKING:
    from multiprocess_prototype.domain.protocols.command_dispatcher import CommandDispatcher
    from multiprocess_prototype.domain.protocols.recipe_store import RecipeStore

    from .view import IRecipesView

# Текст для пользователя при RecipeConflict (рецепт-файл изменён снаружи после загрузки в редактор).
_CONFLICT_MESSAGE = "Рецепт изменён снаружи — перезагрузите его"


def _slugify(name: str) -> str:
    """Преобразовать произвольное имя в безопасный slug.

    Правила:
    - Перевести в нижний регистр.
    - Заменить пробелы и специальные символы на '_'.
    - Оставить только [a-z0-9_-].
    - Убрать дублирующиеся '_' и '-'.
    - Обрезать до 80 символов.

    Args:
        name: произвольная строка имени.

    Returns:
        Безопасный slug или пустую строку если имя содержит только спецсимволы.
    """
    slug = name.lower()
    # Пробелы → '_'
    slug = slug.replace(" ", "_")
    # Убрать все символы не из [a-z0-9_-]
    slug = re.sub(r"[^a-z0-9_\-]", "_", slug)
    # Схлопнуть множественные '_' и '-'
    slug = re.sub(r"[_\-]{2,}", "_", slug)
    # Убрать ведущие/хвостовые '_' и '-'
    slug = slug.strip("_-")
    return slug[:80]


@dataclass(frozen=True)
class _Activation:
    """Запрос живого применения. Обратный вызов относится к одному экземпляру запроса."""

    slug: str
    previous: str | None
    revision: str
    has_devices: bool


def _activation_failure(reply: dict | None, result: dict, has_devices: bool) -> str | None:
    """Проверить и транспорт, и решение PM. Старые ответы без конверта допустимы."""
    if not isinstance(reply, dict):
        return "Нет ответа от ProcessManager. Проверьте состояние системы."
    if result.get("debounced"):
        return "Переключение отклонено. Предыдущая замена ещё выполняется."
    if (
        reply.get("success", True) is not True
        or reply.get("error")
        or reply.get("status") == "error"
        or ("result" in reply and result is reply)
        or result.get("success") is not True
        or result.get("rolled_back")
        or result.get("dispatched")
        or result.get("error")
        or result.get("status") == "error"
    ):
        error = result.get("message") or result.get("error") or reply.get("error")
        if error == "timeout":
            return "Время ожидания истекло. Проверьте результат переключения в ProcessManager."
        reason = str(error or "ProcessManager не подтвердил применение топологии")
        return reason + (" (выполнен откат)" if result.get("rolled_back") else "")
    sync = result.get("device_sync")
    if has_devices or "device_sync" in result:
        if (
            not isinstance(sync, dict)
            or sync.get("status") != "applied"
            or sync.get("success", True) is not True
            or sync.get("error")
        ):
            return "Применение настроек устройств не подтверждено. Требуется сверка с ProcessManager."
    return None


class RecipesPresenter:
    """Presenter для RecipesTab.

    Содержит всю бизнес-логику работы с рецептами v2 (blueprint-based CRUD).
    View получает обновления только через методы IRecipesView.
    Qt-зависимостей нет — presenter полностью тестируется без QApplication.

    Task F.4: работает через RecipeStore Protocol (не RecipeManager напрямую).

    Attributes:
        _store: RecipeStore Protocol (CRUD + raw dict + duplicate).
        _view: реализация IRecipesView (Qt-виджет или mock в тестах).
        _apply_topology_fn: async callback применения топологии:
                            (blueprint: dict, on_result: Callable[[dict], None]) -> None.
                            Реальный результат PM приходит в on_result (Qt main-thread).
                            None -> set_active работает без перезапуска процессов.
        _logger: опциональный логгер (LoggerManager или совместимый).
        _selected_slug: текущий выбранный slug в nav-списке.
        _apply_in_flight: True пока идёт async-применение (guard от двойного клика).
    """

    def __init__(
        self,
        store: "RecipeStore",
        view: "IRecipesView",
        apply_topology_fn: Callable[[dict, Callable[[dict], None]], Any] | None = None,
        logger: Any | None = None,
        commands: "CommandDispatcher | None" = None,
        topology_store: Any | None = None,
        persist_active_fn: Callable[[str], None] | None = None,
        upsert_devices_fn: Callable[[list[dict], str], None] | None = None,
        topology_session: Any | None = None,
    ) -> None:
        """Инициализировать presenter.

        Args:
            store: RecipeStore Protocol с доступом к CRUD и raw-dict I/O.
            view: реализация IRecipesView.
            apply_topology_fn: опциональный async-callback применения топологии
                при set_active: ``fn(blueprint, on_result)`` — request/response
                через proxy.apply_topology → topology.apply; реальный результат
                PM приходит в on_result в Qt main-thread (command-result-bridge).
                None -> только state обновляется без перезапуска процессов.
            logger: опциональный менеджер логирования (silent при None).
            commands: domain CommandDispatcher (G.6.5). При наличии активация
                рецепта идёт через dispatch(ActivateRecipe) — валидирует blueprint,
                загружает топологию рецепта в editor (Pipeline reload) и эмитит
                RecipeActivated (cross-tab linking, G.6.6). None → legacy-путь
                (только set_active, без загрузки в editor).
            upsert_devices_fn: оставлен для совместимости. Применением устройств управляет PM.
        """
        self._store = store
        self._view = view
        self._apply_topology_fn = apply_topology_fn
        self._logger = logger
        self._commands = commands
        # Этап 1 pipeline-live-control: источник текущей топологии (TopologyRepository
        # с .load()) для кнопки «Сохранить» (живой граф → выбранный рецепт). None → no-op.
        self._topology_store = topology_store
        # persist активного рецепта в файл состояния <stem>.state.yaml. None → no-op.
        self._persist_active_fn = persist_active_fn
        # RS-4 dirty-контур: сессия редактора топологии. None → dirty-guard выключен
        # (активация без подтверждения, как до RS-4 — характеризация чистого пути).
        self._topology_session = topology_session
        self._selected_slug: str | None = None
        self._pending_activation: _Activation | None = None

    @property
    def _apply_in_flight(self) -> bool:
        return self._pending_activation is not None

    # ------------------------------------------------------------------
    # Вспомогательные методы логирования (silent fallback)
    # ------------------------------------------------------------------

    def _log_info(self, msg: str) -> None:
        """Логировать info. Если logger=None — молча."""
        if self._logger is not None:
            self._logger.log_info(msg)

    def _log_warning(self, msg: str) -> None:
        """Логировать warning. Если logger=None — молча."""
        if self._logger is not None:
            self._logger.log_warning(msg)

    def _log_error(self, msg: str) -> None:
        """Логировать error. Если logger=None — молча."""
        if self._logger is not None:
            self._logger.log_error(msg)

    # ------------------------------------------------------------------
    # Загрузка списка
    # ------------------------------------------------------------------

    def load(self) -> None:
        """Загрузить список рецептов и обновить nav в view.

        Сбрасывает выбор (set_buttons_state -> False, False).
        """
        slugs = list(self._store.list())
        self._view.refresh_list(slugs)
        self._view.set_buttons_state(False, False)
        # Показать какой рецепт сейчас активен (загружен в систему).
        self._view.show_active_recipe(self._store.get_active())
        self._log_info(f"RecipesPresenter.load: {len(slugs)} рецептов")

    # ------------------------------------------------------------------
    # Выбор рецепта
    # ------------------------------------------------------------------

    def on_select(self, slug: str | None) -> None:
        """Обработать выбор slug'а в nav-списке.

        Args:
            slug: slug выбранного рецепта или None при снятии выбора.
        """
        if slug is None:
            self._selected_slug = None
            self._view.show_recipe(None, None)
            self._view.set_buttons_state(False, False)
            return

        self._selected_slug = slug

        # Читаем raw YAML через RecipeStore Protocol
        data = self._store.read_raw(slug)
        if data is None:
            self._view.show_recipe(slug, None)
            self._view.show_error("Рецепт не найден")
            self._log_warning(f"RecipesPresenter.on_select: '{slug}' не найден или нечитаем")
            return

        active = self._store.get_active()
        self._view.show_recipe(slug, data)
        self._view.set_buttons_state(True, slug == active)
        self._log_info(f"RecipesPresenter.on_select: выбран '{slug}', active='{active}'")

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def on_create(self, name: str, description: str) -> None:
        """Создать новый рецепт из имени и описания.

        Генерирует slug из name (slugify), создаёт raw dict с пустым blueprint,
        записывает через store.save_raw(), затем вызывает load() для обновления.

        Args:
            name: человекочитаемое имя рецепта.
            description: описание рецепта.
        """
        slug = _slugify(name)
        if not slug:
            self._view.show_error("Имя рецепта содержит только недопустимые символы")
            self._log_warning(f"RecipesPresenter.on_create: пустой slug из name='{name}'")
            return

        # Проверяем существование через read_raw
        if self._store.read_raw(slug) is not None:
            self._view.show_error(f"Рецепт '{slug}' уже существует")
            self._log_warning(f"RecipesPresenter.on_create: '{slug}' уже существует")
            return

        # Создаём пустой рецепт v2 с заглушечным blueprint
        recipe_data = {
            "version": 2,
            "name": name,
            "description": description,
            "blueprint": {
                "processes": [],
                "wires": [],
            },
            "active_services": [],
            "display_bindings": [],
        }

        try:
            self._store.save_raw(slug, recipe_data)
        except OSError as exc:
            self._view.show_error(f"Ошибка создания рецепта: {exc}")
            self._log_error(f"RecipesPresenter.on_create: ошибка записи '{slug}': {exc}")
            return

        self._log_info(f"RecipesPresenter.on_create: создан '{slug}' (name='{name}')")
        self.load()

    def on_duplicate(self, slug: str | None = None) -> None:
        """Дублировать рецепт с суффиксом _copy.

        Args:
            slug: slug для дублирования. Если None — использует _selected_slug.
        """
        target_slug = slug or self._selected_slug
        if not target_slug:
            self._view.show_error("Рецепт не выбран")
            self._log_warning("RecipesPresenter.on_duplicate: нет выбранного рецепта")
            return

        # Auto-increment: пробуем _copy, _copy_2 ... _copy_99
        new_slug: str | None = None
        base_copy = f"{target_slug}_copy"
        if self._store.read_raw(base_copy) is None:
            new_slug = base_copy
        else:
            for n in range(2, 100):
                candidate = f"{target_slug}_copy_{n}"
                if self._store.read_raw(candidate) is None:
                    new_slug = candidate
                    break

        if new_slug is None:
            self._view.show_error("Слишком много копий рецепта")
            self._log_warning(f"RecipesPresenter.on_duplicate: все суффиксы заняты для '{target_slug}'")
            return

        result = self._store.duplicate(target_slug, new_slug)

        if result:
            self._log_info(f"RecipesPresenter.on_duplicate: '{target_slug}' -> '{new_slug}'")
            self.load()
        else:
            self._view.show_error(f"Не удалось дублировать рецепт '{target_slug}'")
            self._log_warning(f"RecipesPresenter.on_duplicate: дублирование '{target_slug}' не удалось")

    def on_delete(self, slug: str | None = None) -> None:
        """Удалить рецепт после подтверждения пользователем.

        Args:
            slug: slug для удаления. Если None — использует _selected_slug.
        """
        target_slug = slug or self._selected_slug
        if not target_slug:
            self._view.show_error("Рецепт не выбран")
            self._log_warning("RecipesPresenter.on_delete: нет выбранного рецепта")
            return

        confirmed = self._view.confirm_delete(target_slug)
        if not confirmed:
            self._log_info(f"RecipesPresenter.on_delete: '{target_slug}' — удаление отменено")
            return

        self._store.delete(target_slug)

        # Сбрасываем выбор если удалили выбранный
        if self._selected_slug == target_slug:
            self._selected_slug = None

        self._log_info(f"RecipesPresenter.on_delete: удалён '{target_slug}'")
        self.load()

    def on_set_active(self, slug: str | None = None) -> None:
        """Сделать рецепт активным и применить топологию к живому backend.

        В живой системе сначала ожидаем подтверждение от PM. Только затем
        меняем указатель, редактор, привязки дисплеев и манифест.
        Автономный редактор применяет рецепт локально.

        Args:
            slug: slug для активации. Если None — использует _selected_slug.
        """
        target_slug = slug or self._selected_slug
        if not target_slug:
            self._view.show_error("Рецепт не выбран")
            self._log_warning("RecipesPresenter.on_set_active: нет выбранного рецепта")
            return

        if self._apply_in_flight:
            self._view.show_error("Переключение рецепта уже выполняется — дождитесь завершения")
            self._log_warning("RecipesPresenter.on_set_active: apply в полёте — повторный запрос отклонён")
            return

        # RS-4 (C-2): активация другого рецепта МОЛЧА выбрасывала несохранённые правки
        # графа. Теперь при dirty-редакторе спрашиваем пользователя ДО любых side-effects
        # (set_active / dispatch / apply). Guard активен только при наличии сессии —
        # без неё (старые тесты / minimal-режим) поведение прежнее (характеризация).
        if self._topology_session is not None and self._topology_session.dirty:
            choice = self._view.confirm_discard_changes()
            if choice == "cancel":
                self._log_info("RecipesPresenter.on_set_active: активация отменена (dirty-подтверждение)")
                return
            if choice == "save":
                # Сохраняем текущий граф в ПОКИДАЕМЫЙ (сейчас активный) рецепт: правки
                # относятся к нему. Явный target: on_save(None) упал бы на _selected_slug
                # (= рецепт, В который переключаемся) — сохранил бы правки не в тот файл.
                prev_active_for_save = self._store.get_active()
                if prev_active_for_save is None:
                    # Нет активного рецепта — сохранять правки некуда. НЕ теряем их молча
                    # (Fable #1): громкая ошибка + прерывание активации.
                    self._view.show_error(
                        "Нет активного рецепта для сохранения правок — активация отменена. "
                        "Сначала сохраните граф в рецепт."
                    )
                    self._log_warning("RecipesPresenter.on_set_active: «Сохранить» без активного рецепта — прервано")
                    return
                # Провал сохранения → не теряем правки молча, прерываем переключение
                # (on_save уже показал ошибку). Успех → on_save снял dirty.
                if not self.on_save(prev_active_for_save):
                    return
            # choice == "discard" (или успешный "save") → продолжаем активацию.

        from multiprocess_prototype.recipes.devices_sync import validate_operation_routes

        try:
            candidate, rev = self._store.read_raw_with_rev(target_slug)
            if isinstance(candidate, dict):
                session = self._topology_session
                resolve = session.resolve_recipe_topology if session is not None else None
                validate_operation_routes(candidate, resolve(candidate) if resolve is not None else None)
            previous = self._store.get_active()
        except (ValueError, OSError) as exc:
            self._view.show_error(str(exc))
            return

        if self._apply_topology_fn is None:
            self._activate_local(target_slug, previous)
            return
        if not isinstance(candidate, dict) or not rev:
            self._view.show_error(f"Не удалось прочитать рецепт '{target_slug}' и его ревизию")
            return

        # Секция devices принадлежит полному рецепту. При плоской топологии
        # передаём саму топологию, сохраняя процессы и параметры.
        source = candidate
        if not has_top_level_blueprint(candidate) and "processes" not in candidate:
            data = nested_blueprint_data(candidate)
            if not data or not isinstance(data["blueprint"], dict) or "devices" in candidate:
                self._view.show_error(f"Не удалось определить топологию рецепта '{target_slug}'")
                return
            source = data if "devices" in data else data["blueprint"]
        request = _Activation(target_slug, previous, rev, "devices" in source)
        self._pending_activation = request
        self._view.set_switch_busy(True)
        try:
            self._apply_topology_fn(source, lambda reply: self._on_apply_result(request, reply))
        except Exception as exc:  # noqa: BLE001 — граница асинхронного запроса
            self._log_error(f"RecipesPresenter: ошибка отправки запроса PM — {exc}")
            self._on_apply_result(request, {"success": False, "error": str(exc)})

    def _on_apply_result(self, request: _Activation, reply: dict | None) -> None:
        """Обработать ровно один ответ для текущего запроса на потоке GUI."""
        if self._pending_activation is not request:
            return
        self._pending_activation = None
        self._view.set_switch_busy(False)
        result = unwrap_reply(reply)
        error = _activation_failure(reply, result, request.has_devices)
        if error is None:
            try:
                current, revision = self._store.read_raw_with_rev(request.slug)
                if current is None or revision != request.revision or self._store.get_active() != request.previous:
                    error = "За время применения рецепт изменился. Требуется сверка с ProcessManager."
            except (ValueError, OSError) as exc:
                error = f"Не удалось сверить применённый рецепт — {exc}"
        if error is not None:
            self._log_error(f"RecipesPresenter: активация '{request.slug}' прервана — {error}")
            self._view.show_error(error)
            self.load()
            return
        if not self._activate_local(request.slug, request.previous, request.revision):
            return
        ready = result.get("ready")
        if isinstance(ready, dict):
            not_ready = sorted(name for name, ok in ready.items() if not ok)
            if not_ready:
                self._view.show_error(
                    "Рецепт применён, но процессы не запустились: "
                    + ", ".join(not_ready)
                    + " — проверьте вкладку «Процессы»"
                )

    def _activate_local(self, slug: str, previous: str | None, rev: str | None = None) -> bool:
        """RecipeActivated синхронно читает активный slug при перестройке дисплеев."""
        changed = False
        try:
            changed = self._store.set_active(slug)
            if not changed:
                raise DomainError(f"Рецепт '{slug}' не найден")
            if self._commands is not None:
                self._commands.dispatch(ActivateRecipe(slug=slug, expected_rev=rev), undoable=False)
        except Exception as exc:  # noqa: BLE001 — редактор не принял рецепт
            if changed:
                try:
                    if not self._store.set_active(previous):
                        self._log_error(f"RecipesPresenter: не удалось восстановить выбор '{previous}'")
                except Exception as rollback_exc:  # noqa: BLE001
                    self._log_error(f"RecipesPresenter: ошибка восстановления выбора — {rollback_exc}")
            prefix = "PM подтвердил применение. Требуется сверка. " if rev is not None else ""
            message = f"{prefix}Не удалось активировать рецепт '{slug}' в редакторе — {exc}"
            self._log_error(message)
            self._view.show_error(message)
            self.load()
            return False
        self._finalize_activation(slug)
        return True

    def _finalize_activation(self, slug: str) -> None:
        """Финализировать активацию ПОСЛЕ подтверждения (или без backend).

        persist активного slug'а в манифест — только здесь: незавершённый или
        откаченный switch не должен переживать рестарт приложения.
        """
        if self._persist_active_fn is not None:
            try:
                self._persist_active_fn(slug)
                self._log_info(f"RecipesPresenter: persist в манифест '{slug}'")
            except Exception as exc:  # noqa: BLE001
                self._log_warning(f"RecipesPresenter: persist не удался: {exc}")

        self.load()
        self._view.set_buttons_state(True, True)

    def on_save(self, slug: str | None = None) -> bool:
        """Сохранить текущую живую топологию в выбранный рецепт (Этап 1).

        Источник — TopologyRepository (services.topology): он SSOT текущего графа
        (Pipeline-редактор пишет в него через dispatch). ``load()`` возвращает ``Topology``
        entity (Protocol-контракт) — берём ``.to_dict()`` (Dict at Boundary), как делает и
        Pipeline-путь (``LayoutController.save_to_active_recipe``).

        Единый сборщик v3-raw (RS-1): :func:`recipes.save.build_recipe_v3_raw` собирает полный
        blueprint из raw + topology-dict, СОХРАНЯЯ авторские ``name``/``description`` и layout
        (``gui_positions``/``locked_nodes``) существующего рецепта — Recipes-Save не стирает
        позиции узлов (у презентера нет доступа к живой сцене — override не передаём).

        Args:
            slug: целевой рецепт. None → _selected_slug.

        Returns:
            True при успехе, False при ошибке / отсутствии topology_store.
        """
        target_slug = slug or self._selected_slug
        if not target_slug:
            self._view.show_error("Рецепт не выбран")
            return False
        if self._topology_store is None:
            self._view.show_error("Источник топологии недоступен")
            self._log_warning("RecipesPresenter.on_save: topology_store=None")
            return False

        try:
            # Единая последовательность Save (RS-4 #5): read→build→validate→save в одном
            # вызываемом (recipes.save.save_editor_topology_to_recipe) — общий с Pipeline-Save
            # и closeEvent-сохранением, чтобы Save-пути не расходились (класс A-3, чинил RS-1).
            # RS-5 (C-4): валидация ВНУТРИ helper — граф с циклом/дублями не пишется (RecipeValidationError
            # ловится ниже). ``.to_dict()`` до вызова: raw Topology entity не имеет .get() (RS-1).
            from multiprocess_prototype.recipes.save import save_editor_topology_to_recipe

            topo = self._topology_store.load().to_dict()
            session = self._topology_session
            # C-30 (Task 1.8): база редактора — rev рецепта, на котором строилась правка. Для другого
            # рецепта base_rev_for даёт None → стор берёт rev своего чтения.
            new_rev = save_editor_topology_to_recipe(
                self._store,
                target_slug,
                topo,
                expected_rev=session.base_rev_for(target_slug) if session is not None else None,
                foundation=session.foundation_names if session is not None else frozenset(),
                resolve_topology=session.resolve_recipe_topology if session is not None else None,
            )
            # RS-4: граф записан в рецепт-файл → снять dirty (diverged держится, если был:
            # запись в файл живую систему не тронула).
            if session is not None:
                session.rebase(target_slug, new_rev)
                session.mark_saved()
            self._log_info(f"RecipesPresenter.on_save: топология сохранена в '{target_slug}'")
            return True
        except RecipeConflict:
            # Рецепт изменён снаружи: запись не выполнена, mark_saved не зовётся.
            self._view.show_error(_CONFLICT_MESSAGE)
            self._log_warning(f"RecipesPresenter.on_save: '{target_slug}': {_CONFLICT_MESSAGE}")
            return False
        except Exception as exc:  # noqa: BLE001
            self._view.show_error(f"Ошибка сохранения: {exc}")
            self._log_error(f"RecipesPresenter.on_save: '{target_slug}': {exc}")
            return False

    def on_open_in_pipeline(self, slug: str | None = None) -> None:
        """Открыть рецепт в Pipeline (заглушка — Task 7a).

        Args:
            slug: slug для открытия. Если None — использует _selected_slug.
        """
        target_slug = slug or self._selected_slug
        # TODO: Task 7a — реализовать открытие в PipelineTab
        self._log_info(f"RecipesPresenter.on_open_in_pipeline: TBD (slug='{target_slug}')")
