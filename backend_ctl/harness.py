# -*- coding: utf-8 -*-
"""BackendHarness — headless-запуск прототипа для тестов + гарантированный teardown.

Назначение (Ф1 Task 1.3): поднять реальную систему прототипа **без GUI**, подключить
``BackendDriver`` и — главное — гарантировать, что после теста НЕ остаётся висящих
процессов (урок Ф0.4: shutdown мог зависать 8+ минут из-за gui/LoginDialog).

Честный headless (без правок топологии на стороне harness):
    Рецепт объявляет процесс ``gui`` в headless-воплощении
    (``frontend.headless_process.HeadlessGuiProcess`` — принимает data-трафик и
    выбрасывает); Qt-класс подставляет только презентационный overlay, а harness
    его не подмешивает. Поэтому harness больше НИЧЕГО не делает с топологией:
    Qt/LoginDialog не спавнится сам по себе (источник Ф0.4-зависания устранён в
    корне), а приёмник у адреса ``gui`` есть.

    До плана D8 (2026-08-10) harness ВЫРЕЗАЛ процесс ``gui`` из топологии
    (``strip_gui``), и это стоило шторма отказов доставки: адрес оставался в
    ``chain_targets`` продюсеров, приёмника не было — 1418 отказов за 30 с на
    стенде ``webcam_sketch``, причём ни одного у самого продюсера (билет уходил
    хабу relay'ем и падал уже там). Вдобавок вырезание было НЕ-операцией в
    дефолтной конфигурации: после выноса презентации в overlay (Ф2) ни
    ``region_pipeline``, ни ``base.yaml`` процесса ``gui`` не объявляли — вырезать
    было нечего, а шторм шёл.

Гарантированный teardown:
    ``stop()`` зовёт ``launcher.shutdown()`` в watchdog-потоке с таймаутом; независимо от
    того, завершился ли штатный shutdown, добивает поддерево процессов (psutil terminate→
    kill) и логирует, что убито. Ни один сценарий не оставляет процессы висеть.

Запуск по умолчанию — рецепт ``region_pipeline`` (синтетический, без реального железа;
тот же, что использует ``smoke_proof``). С ``with_base=True`` подмешивается фундамент
(``base.yaml``) — always-on инфра (``devices``), как в проде.
"""

from __future__ import annotations

import os
import signal
import sys
import tempfile
import threading
import time
import weakref
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from backend_ctl.driver import BackendDriver, _find_payload
from backend_ctl.endpoint_config import resolve_endpoint
from backend_ctl.protocol import _leaf_result

if TYPE_CHECKING:
    from multiprocess_framework.modules.process_manager_module.launcher.system_launcher import (
        SystemLauncher,
    )

#: Имя процесса презентации в топологии (объявляет РЕЦЕПТ, см. докстринг модуля).
GUI_PROCESS_NAME = "gui"

#: ПАРА ручек PID-реестра в порядке приоритета — как их читает
#: ``pid_registry.pid_file_path`` (каноничная + легаси-алиас после де-брендинга D4).
#: Список литералом, а не импортом из фреймворка: harness обязан пережить отсутствие
#: прототипа в окружении, а разойтись список может только вместе с падением
#: ``test_pid_file_env_pair_matches_the_framework`` — он сверяет его с источником.
_PID_FILE_ENV_KEYS = ("MULTIPROCESS_PID_FILE", "INSPECTOR_PID_FILE")

#: ``start_run``: срок одного запроса status/START и пауза между опросами (сек).
_RUN_REQUEST_TIMEOUT_S = 5.0
_RUN_POLL_PERIOD_S = 0.1
#: ``start_run``: минимальный интервал между двумя START (сек).
_RUN_START_MIN_INTERVAL_S = 1.0


# ---------------------------------------------------------------------------
# Сборка headless-launcher'а
# ---------------------------------------------------------------------------


def _isolated_system_config(source: Path, folder: Path) -> Path:
    """Keep simulated commands and verdicts out of local deployment databases, including on reload."""
    import yaml

    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    stores = raw["observability"]["documents"]["config"]["storages"]
    for i, spec in enumerate(stores.values()):
        spec.clear()
        spec.update(
            factory="Services.documents.wiring:make_journal_storage",
            config={"db_path": str(folder / f"journal_{i}.db")},
        )
    target = folder / "system.yaml"
    target.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return target


def build_headless_launcher(
    *,
    recipe: Optional[Path | str] = None,
    with_base: bool = False,
    log_dir: Optional[Path | str] = None,
    run_gate: bool | None = None,
) -> "SystemLauncher":
    """Собрать ``SystemLauncher`` из топологии прототипа без презентационного overlay.

    Headless здесь — это ОТСУТСТВИЕ overlay'я, а не правка топологии: процесс
    ``gui`` объявлен рецептом в headless-воплощении и поднимается как обычно,
    просто без Qt (см. докстринг модуля).

    Args:
        recipe: путь к рецепту/топологии; None → дефолтный ``region_pipeline``
            (тот же, что у ``smoke_proof`` — синтетический, без реального железа).
        with_base: подмешать фундамент (``base.yaml``) — always-on инфра
            (``devices``), как в проде.
        log_dir: корень дерева логов вместо ``system.log_dir`` из yaml. ``None`` →
            yaml как есть (``logs/prototype_2`` относительно cwd).

            **Почему конфигом, а не env** (задача 3.3). Через env было бы короче, но
            ``launch._ENV_LOG_DIR_OVERRIDE`` снимается ОДИН раз при импорте модуля —
            и первый же harness, поднятый с env, заморозил бы снимок на своём каталоге
            до конца процесса. Характеризация сборки в том же pytest-процессе читает
            ``resolve_log_dir_root`` и держит ``"logs/prototype_2"`` в золотом
            снапшоте: золотой файл начал бы зависеть от того, какой тест шёл первым.
            Такой дефект в этом самом месте уже был (см. докстринг
            ``_ENV_LOG_DIR_OVERRIDE``), поэтому дорога выбрана детерминированная.

            Env по-прежнему СИЛЬНЕЕ (``resolve_log_dir_root``: env → yaml → дефолт),
            так что живые зонды со своим ``logs_live/`` этот параметр не задевает.
        run_gate: гейт запуска линии (Task 2.1). ``None`` → как в ``system.yaml``;
            ``True``/``False`` перебивает манифест. ``BackendHarness`` по умолчанию
            передаёт сюда ``False``: существующие стенды ждут работу сразу после старта.

    Использует только ПУБЛИЧНЫЕ помощники прототипа — прод-код не меняется.
    """
    from multiprocess_prototype.backend.config.schemas import load_system_config
    from multiprocess_prototype.backend.launch import (
        SystemBuilder,
        load_topology_dict,
        merge_topologies,
    )
    from multiprocess_prototype.main import CONFIG_PATH, DEFAULT_BLUEPRINT, HERE

    bp_path = Path(recipe) if recipe else DEFAULT_BLUEPRINT
    blueprint = load_topology_dict(bp_path)
    if with_base:
        base_path = HERE / "backend" / "topology" / "base.yaml"
        blueprint = merge_topologies(load_topology_dict(base_path), blueprint)

    # A default harness must never inherit the station's user_overrides.yaml.
    # A fixture supplying its own CONFIG_PATH already owns that deployment.
    config_path = Path(CONFIG_PATH)
    sandbox = None
    if config_path.resolve() == (HERE / "backend" / "config" / "system.yaml").resolve():
        sandbox = tempfile.TemporaryDirectory(prefix="inspector-harness-", ignore_cleanup_errors=True)
        config_path = _isolated_system_config(config_path, Path(sandbox.name))
    sys_config = load_system_config(config_path)
    if log_dir is not None:
        # Присваивание полю, а не model_copy(update=...): copy не валидирует, и опечатка
        # в имени поля прошла бы молча, оставив каталог прежним.
        sys_config.system.log_dir = str(log_dir)
    if run_gate is not None:
        # Тот же приём: присваивание полю (validate_assignment ловит не-bool и помечает поле
        # заданным, так что ключ доедет и до вложенного ``sys_config`` оркестратора).
        sys_config.run_gate = run_gate

    builder = SystemBuilder(
        sys_config=sys_config,
        blueprint=blueprint,
        topology_path=bp_path,
        system_path=config_path,
    )
    launcher = builder.build()
    if sandbox is not None:
        weakref.finalize(launcher, sandbox.cleanup)
    return launcher


# ---------------------------------------------------------------------------
# Teardown: watchdog + гарантированный kill поддерева
# ---------------------------------------------------------------------------


def _subtree(orchestrator_pid: Optional[int]) -> list:
    """Снимок поддерева ОРКЕСТРАТОРА (сам PM + рекурсивно потомки), psutil.Process.

    Скоуп строго по pid оркестратора — НЕ по всем детям тест-процесса. Это принципиально:
    в одном pytest-процессе может жить второй бэкенд (session-фикстура), и добивать надо
    только своё дерево, не чужое. Снимок кэширует create_time → terminate по идентичности
    переживает репарентинг осиротевших внуков. Best-effort: при любой ошибке — пусто.
    """
    if orchestrator_pid is None:
        return []
    try:
        import psutil

        p = psutil.Process(orchestrator_pid)
        return [p] + p.children(recursive=True)
    except Exception:  # noqa: BLE001 — снимок не критичен
        return []


def _union(first: list, second: list) -> list:
    """Объединение снимков без дублей; ранние элементы идут первыми (Task 1.4).

    Сравнение psutil.Process — по (pid, create_time): переиспользованный pid чужого
    процесса не сливается с нашим старым элементом.
    """
    out = list(first)
    for p in second:
        if p not in out:
            out.append(p)
    return out


def _kill_orchestrator_group(orchestrator_pid: Optional[int], *, log: Callable[[str], None]) -> None:
    """POSIX: SIGKILL группе оркестратора (pgid == pid PM после его ``setsid()``).

    Ловит потомков, которых нет ни в одном снимке: PM убит извне, его дети ушли к
    PID 1 (цепочка PPID порвана), но остались в его группе (Task 1.4). ``killpg``, а
    не перебор ``psutil.process_iter`` по ``getpgid``: один syscall против обхода всей
    таблицы процессов, а риск у обоих один и тот же — остаточное окно переиспользования
    pid, если группа уже пуста и pid достался лидеру чужой новой сессии. Пока группа
    не пуста, её pgid ядро новому процессу не отдаёт.
    """
    if orchestrator_pid is None or sys.platform == "win32":
        return
    try:
        # Защита: если PM не сделал setsid, его pid не pgid; но если вдруг совпал с
        # нашей группой — killpg положил бы и pytest.
        if orchestrator_pid == os.getpgrp():
            return
        os.killpg(orchestrator_pid, signal.SIGKILL)
        log(f"[harness] killpg({orchestrator_pid}, SIGKILL): добиты остатки группы PM")
    except ProcessLookupError:
        pass  # группа пуста — цель достигнута
    except Exception as exc:  # noqa: BLE001 — teardown обязан пережить любую ошибку
        log(f"[harness] killpg({orchestrator_pid}) не удался: {exc!r}")


def _force_kill_tree(
    orchestrator_pid: Optional[int],
    snapshot: list,
    *,
    log: Callable[[str], None],
) -> List[int]:
    """Добить дерево ОРКЕСТРАТОРА (terminate→kill). Вернуть PID'ы, которых пришлось убить.

    Кандидаты = снимок (снятый на старте, пока цепочка цела) ∪ живое поддерево
    оркестратора сейчас (если PM ещё жив). Скоуп строго по дереву своего PM — чужой
    бэкенд (session-фикстура на другом порту/оркестраторе) не затрагивается. Гарантия
    контракта harness: после stop() висящих процессов ЭТОГО бэкенда не остаётся.
    """
    try:
        import psutil
    except Exception:  # noqa: BLE001 — без psutil форсировать нечем
        return []

    procs: list = list(snapshot) + _subtree(orchestrator_pid)
    seen: set = set()
    unique: list = []
    for p in procs:
        pid = getattr(p, "pid", None)
        if pid is None or pid in seen or pid == os.getpid():
            continue
        seen.add(pid)
        unique.append(p)

    killed: List[int] = []
    for p in unique:
        try:
            if p.is_running():
                p.terminate()
                killed.append(p.pid)
        except Exception:  # noqa: BLE001 — процесс уже мог умереть
            pass
    if unique:
        try:
            _gone, alive = psutil.wait_procs(unique, timeout=3.0)
            for p in alive:
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
    # Последним — вся группа PM (POSIX): члены вне снимков, в т.ч. после внешнего kill PM.
    _kill_orchestrator_group(orchestrator_pid, log=log)
    if killed:
        log(f"[harness] принудительно снято процессов дерева PM: {sorted(killed)}")
    return killed


def _shutdown_with_watchdog(
    launcher: "SystemLauncher",
    timeout: float,
    orchestrator_pid: Optional[int],
    snapshot: list,
    *,
    log: Callable[[str], None],
) -> None:
    """Штатный shutdown в watchdog-потоке + гарантированный добой поддерева.

    Даже если ``launcher.shutdown()`` зависнет (урок Ф0.4), watchdog отпустит через
    ``timeout``, а ``_force_kill_tree`` доведёт teardown до конца — процессы не виснут.
    """
    done = threading.Event()

    def _run() -> None:
        try:
            launcher.shutdown()
        except Exception as exc:  # noqa: BLE001 — teardown обязан пережить любую ошибку
            log(f"[harness] launcher.shutdown() бросил {exc!r} — добиваю дерево")
        finally:
            done.set()

    t = threading.Thread(target=_run, name="harness-shutdown", daemon=True)
    t.start()
    if not done.wait(timeout):
        log(f"[harness] shutdown не завершился за {timeout}s — форсирую kill дерева")
    # Независимо от исхода shutdown — гарантируем отсутствие висящих процессов.
    _force_kill_tree(orchestrator_pid, snapshot, log=log)


def _hard_kill_pid(pid: int, *, log: Callable[[str], None], name: str = "") -> None:
    """Жёсткий kill процесса по pid, кросс-платформенно (crash-семантика, exitcode != 0).

    POSIX: ``os.kill(pid, signal.SIGKILL)`` — точный SIGKILL. Windows: ``signal.SIGKILL``
    отсутствует (``AttributeError``) → ``psutil.Process(pid).kill()`` = TerminateProcess
    (тоже exitcode != 0 → монитор ловит crash и авто-рестарт триггерится как на POSIX).
    Уже мёртвый процесс — не ошибка (считаем «убит»). Скоуп строго по ОДНОМУ pid — не
    дерево и не глобально (fault-injection бьёт конкретного ребёнка).
    """
    # ASCII-only в лог-строках: дефолтный print()/консоль Windows (cp1251) не кодирует
    # не-latin символы вроде "→" → UnicodeEncodeError уронил бы вызывающего ПОСЛЕ kill.
    tag = f"'{name}' " if name else ""
    try:
        os.kill(pid, signal.SIGKILL)  # POSIX
        log(f"[harness] hard-kill {tag}pid={pid} -> SIGKILL")
        return
    except ProcessLookupError as exc:  # already dead — считаем как «убит»
        log(f"[harness] hard-kill {tag}pid={pid} already dead ({exc})")
        return
    except AttributeError:
        pass  # Windows: нет signal.SIGKILL → psutil-путь ниже
    try:
        import psutil

        psutil.Process(pid).kill()  # Windows: TerminateProcess (exitcode != 0)
        log(f"[harness] hard-kill {tag}pid={pid} -> psutil.kill (Windows)")
    except Exception as exc:  # noqa: BLE001 — процесс мог уже умереть / нет psutil
        log(f"[harness] hard-kill {tag}pid={pid} psutil path failed: {exc!r}")


# ---------------------------------------------------------------------------
# BackendHarness — фасад start/stop + контекст-менеджер
# ---------------------------------------------------------------------------


class BackendHarness:
    """Headless-запуск прототипа (дефолт) или произвольного launcher'а + driver
    с гарантированным teardown.

    Пример::

        with BackendHarness() as drv:
            print(drv.worker_status("preprocessor"))

    Или через фикстуру ``headless_backend`` (см. ``backend_ctl/tests/conftest.py``).

    Другой потребитель framework (не прототип) передаёт ``launcher_factory`` —
    escape-hatch (Ф5.13), позволяющий harness'у поднять ЛЮБОЙ ``SystemLauncher``
    (например ``examples/minimal_app`` через ``app_module.build_app``), не таща
    прототип-специфичный ``build_headless_launcher`` (импортирует
    ``multiprocess_prototype.*``). Гарантии start/stop/kill_child/teardown при этом
    те же самые — они не завязаны на конкретную топологию.
    """

    def __init__(
        self,
        *,
        recipe: Optional[Path | str] = None,
        with_base: bool = False,
        port: Optional[int] = None,
        ready_timeout: float = 30.0,
        warmup: float = 1.0,
        teardown_timeout: float = 15.0,
        log: Optional[Callable[[str], None]] = None,
        launcher_factory: Optional[Callable[[], "SystemLauncher"]] = None,
        log_dir: Optional[Path | str] = None,
        run_gate: bool | None = False,
    ) -> None:
        if run_gate is True and launcher_factory is not None:
            # factory собирает launcher сам, build_headless_launcher не зовётся: включать гейт
            # нечем, и тихо проигнорированный True дал бы стенд «без гейта» под видом «с гейтом».
            raise ValueError(
                "run_gate=True несовместим с launcher_factory: фабрика сама отвечает за гейт "
                "(build_headless_launcher не вызывается)"
            )
        self._recipe = recipe
        self._with_base = with_base
        #: Корень дерева логов поднятой системы. ``None`` → как в yaml. Дефолт НЕ меняли
        #: намеренно: 28 из 34 живых зондов не задают каталог сами, и подмена дефолта на
        #: временный увела бы их логи туда, где оператор их не ищет (задача 3.3).
        self._log_dir = log_dir
        #: Гейт запуска линии (Task 2.1). Умолчание ``False`` ПЕРЕОПРЕДЕЛЯЕТ ``system.yaml``:
        #: harness не должен менять поведение существующих стендов, когда манифест включит
        #: гейт. ``True`` — стенд «как в бою» (потом ``start_run()``); ``None`` — как в манифесте.
        self._run_gate = run_gate
        # Резолв через единый источник: явный порт > env BACKEND_CTL_PORT > DEFAULT_PORT.
        # Harness затем сам фиксирует BACKEND_CTL_PORT для дочернего процесса (start()).
        self._port = resolve_endpoint(port=port)[1]
        self._ready_timeout = ready_timeout
        self._warmup = warmup
        self._teardown_timeout = teardown_timeout
        self._log = log or (lambda m: print(m))
        #: Escape-hatch (Ф5.13): другой потребитель framework (examples/minimal_app)
        #: собирает свой launcher сам (app_module.build_app) вместо
        #: build_headless_launcher (прототип-специфичный: импортирует
        #: multiprocess_prototype.*). None → прежнее поведение (прототип), полный
        #: back-compat для всех существующих вызовов.
        self._launcher_factory = launcher_factory

        self._launcher: Optional["SystemLauncher"] = None
        self._driver: Optional[BackendDriver] = None
        self._descendants: list = []
        self._orch_pid: Optional[int] = None
        #: Снимок env ДО мутаций start() → восстановление в stop() (Task 0.4).
        #: None-значение = «переменной не было» (в stop() удаляем, не выставляем "").
        self._saved_env: Dict[str, Optional[str]] = {}

    @property
    def driver(self) -> BackendDriver:
        if self._driver is None:
            raise RuntimeError("BackendHarness не запущен — сперва start()")
        return self._driver

    def start(self) -> BackendDriver:
        """Поднять headless-систему, дождаться готовности, подключить driver."""
        # env-restore (Task 0.4): снимок прежних значений ДО мутации → stop() вернёт.
        # Снимок ВНЕ try, чтобы восстановление всегда имело базу (ревью MAJOR #4).
        self._saved_env = {k: os.environ.get(k) for k in ("BACKEND_CTL", "BACKEND_CTL_PORT", *_PID_FILE_ENV_KEYS)}
        try:
            # Гейт сокета: env — escape-hatch (yaml тоже enabled). Порт driver'а должен
            # совпасть с endpoint'ом — фиксируем BACKEND_CTL_PORT (его читает endpoint).
            os.environ["BACKEND_CTL"] = "1"
            os.environ["BACKEND_CTL_PORT"] = str(self._port)
            # PID-реестр — свой файл на инстанс harness. Общий дефолт рассчитан на
            # «одна система на машину»: reap_and_reset при старте ВТОРОГО бэкенда
            # (test_harness при живой session-фикстуре) убил бы процессы первого как
            # «хвосты прошлого запуска». Осиротевшие хвосты harness добивает сам
            # (watchdog + kill дерева в stop()) — глобальный реап ему не нужен.
            #
            # Ставятся ОБЕ ручки пары, и это не перестраховка (Н-8, 2026-08-11).
            # `pid_file_path()` читает пару по приоритету: `MULTIPROCESS_PID_FILE`
            # СИЛЬНЕЕ `INSPECTOR_PID_FILE`, а `SystemLauncher._prepare_pid_registry`
            # после резолва пишет ОБЕ (детям через spawn). Пока harness ставил одну
            # вторую, картина была такая: первый стенд оставлял в окружении
            # `MULTIPROCESS_PID_FILE` = свой реестр (эту ручку никто не снимал), второй
            # стенд читал именно её и реапил ЧУЖОЙ живой реестр — то есть убивал
            # десять процессов первого стенда в момент своего старта. Воспроизведено
            # вне pytest: PM сессионного стенда исчезает, драйвер получает WinError
            # 10054, и все последующие тесты на сессионной фикстуре падают
            # (11 красных в полном каталоге `backend_ctl/tests`).
            pid_file = str(Path(tempfile.gettempdir()) / f"inspector_pids_harness_{os.getpid()}_{self._port}.jsonl")
            for key in _PID_FILE_ENV_KEYS:
                os.environ[key] = pid_file

            if self._launcher_factory is not None:
                self._launcher = self._launcher_factory()
            else:
                self._launcher = build_headless_launcher(
                    recipe=self._recipe,
                    with_base=self._with_base,
                    log_dir=self._log_dir,
                    run_gate=self._run_gate,
                )
            self._launcher.start()
            # pid оркестратора + снимок его поддерева СРАЗУ после старта, ДО wait_until_ready
            # (Task 5.1, находка ultra-ревью): раньше снимок снимался только ПОСЛЕ успешной
            # готовности — таймаут readiness ниже поднимал исключение раньше, чем pid успевал
            # зафиксироваться, и except-ветка звала stop()→_force_kill_tree с (None, []) —
            # добивать было нечего, осиротевшие процессы переживали teardown. pid у Process
            # доступен сразу после launcher.start() (не ждёт готовности), поэтому снимок здесь
            # безопасен и закрывает kill-net на самом раннем пути отказа.
            self._orch_pid = self._orchestrator_pid()
            self._descendants = _subtree(self._orch_pid)
            if not self._launcher.wait_until_ready(self._ready_timeout):
                self._log(f"[harness] система не готова за {self._ready_timeout}s — останавливаю")
                raise RuntimeError("headless-бэкенд не поднялся (wait_until_ready timeout)")
            # Task 1.4: ранний снимок видит только PM — дети рождаются в его initialize().
            # После готовности досняли и ОБЪЕДИНИЛИ (ранний не выбрасываем: он страхует
            # самый ранний путь отказа выше).
            self._descendants = _union(self._descendants, _subtree(self._orch_pid))

            # Readiness-проба вместо фиксированных sleep (Task 0.4): опрашиваем PM, пока не
            # ответит успехом. Дедлайн = прежний warmup + запас 3с. connect тоже ретраим —
            # SocketChannel мог не успеть забиндиться сразу после wait_until_ready.
            drv = BackendDriver(port=self._port)
            deadline = time.monotonic() + self._warmup + 3.0
            while True:
                try:
                    drv.connect()
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            ready = False
            while time.monotonic() < deadline:
                res = drv.introspect_status("ProcessManager", timeout=2.0)
                if isinstance(res, dict) and res.get("success"):
                    ready = True
                    break
                time.sleep(0.1)
            if not ready:
                # A.4: не молчим о непрогретости — иначе первый вызов теста таймаутит
                # без причины. Driver отдаём (best-effort), но с явным сигналом в лог.
                self._log(
                    f"[harness] PM не подтвердил готовность за дедлайн — driver отдан непрогретым (порт {self._port})"
                )
            self._driver = drv
            return drv
        except Exception:
            # Любой сбой на пути старта → погасить систему И восстановить env (иначе
            # мутации BACKEND_CTL*/INSPECTOR_PID_FILE утекли бы в процесс pytest, т.к.
            # __exit__ не зовётся при исключении в __enter__). stop() идемпотентен.
            self.stop()
            raise

    def start_run(self, timeout: float = 30.0) -> None:
        """Запустить линию (``system.run.start``) и дождаться ``state == "running"``.

        Алгоритм один: опрос ``system.run.status`` до ``start_allowed``, затем START. Окно
        ``not_ready`` после boot (~4 с: узлы ещё не подтвердили liveness) и гонка «status сказал
        ready, START получил ``not_ready``» закрываются тем же циклом: после любого неудачного
        START идёт новый опрос и новый START, всё в пределах ``timeout``.

        Вердикт выносит только итоговое ``state == "running"`` из следующего опроса; ответ самого
        START не судится (``success`` без смены состояния — не запуск, ``already_running`` — не
        ошибка). Без гейта работает так же: START из ``ready`` допустим.

        ВНИМАНИЕ: после ``start_run`` машина в ``running`` даже без гейта (START из ``ready`` допустим),
        а ``topology.apply`` и ``recipe.activate`` в ``running`` отказаны (``error: running``) до
        ``run_stop()``. Тест, который применяет топологию или активирует рецепт, ``start_run`` не зовёт:
        без гейта он и так стоит в ``ready``, где apply разрешён.

        START шлётся только при ``start_allowed`` и не чаще раза в ``_RUN_START_MIN_INTERVAL_S``: при
        «принят, но ``running`` нет» не заливаем PM десятью START в секунду. ``fault`` липкий (без
        ``run_ack`` ``running`` не наступит) — выход сразу, без ожидания таймаута.

        Raises:
            AssertionError: ``running`` не наступило за ``timeout`` или система в ``fault`` — в тексте
                последнее состояние, узлы-причины (``reasons``), ``last_fault``, число опросов, из них без
                ``state`` (ответ без поля — не «не готов»), и последний сырой ответ ``status``.
        """
        drv = self.driver
        deadline = time.monotonic() + timeout
        last: dict[str, Any] = {}
        raw: Any = None
        polls = without_state = 0
        last_start = float("-inf")

        def failure(why: str) -> AssertionError:
            return AssertionError(
                f"start_run: {why}; state={last.get('state')!r}, reasons={last.get('reasons')!r}, "
                f"last_fault={last.get('last_fault')!r}, опросов={polls} (без state: {without_state}), "
                f"последний ответ status: {str(raw)[:300]}"
            )

        while True:
            # Опрос, начатый после дедлайна, — последний: START в нём уже не шлём.
            expired = time.monotonic() >= deadline
            raw = drv.run_status(timeout=_RUN_REQUEST_TIMEOUT_S)
            status = _leaf_result(raw)
            last = status if isinstance(status, dict) else {}
            polls += 1
            if "state" not in last:
                without_state += 1
            if last.get("state") == "running":
                return
            if last.get("state") == "fault":
                raise failure("система в fault (нужен run_ack), running не наступит")
            if expired:
                break
            now = time.monotonic()
            if last.get("start_allowed") and now - last_start >= _RUN_START_MIN_INTERVAL_S:
                # Ответ не судим: итог читает следующий опрос (отказ not_ready, already_running и
                # «принят, но не running» различаются там по состоянию, а не по тексту ответа).
                drv.run_start(timeout=_RUN_REQUEST_TIMEOUT_S)
                last_start = now
            time.sleep(_RUN_POLL_PERIOD_S)
        raise failure(f"за {timeout}s система не вошла в running")

    def stop(self) -> None:
        """Закрыть driver и гарантированно погасить систему (watchdog + kill дерева)."""
        if self._driver is not None:
            try:
                self._driver.close()
            except Exception:  # noqa: BLE001
                pass
            self._driver = None
        if self._launcher is not None:
            # Fallback (Task 5.1): ранний снимок в start() мог не зафиксировать pid (например,
            # launcher_factory отдал launcher, у которого get_status() ещё не готов к моменту
            # снимка) — повторная попытка перед teardown, иначе _force_kill_tree останется
            # без цели.
            if self._orch_pid is None:
                self._orch_pid = self._orchestrator_pid()
            # Task 1.4: досъём перед shutdown, пока PM, возможно, ещё жив — ловит детей,
            # перезапущенных после готовности. Объединение, не замена.
            self._descendants = _union(self._descendants, _subtree(self._orch_pid))
            _shutdown_with_watchdog(
                self._launcher,
                self._teardown_timeout,
                self._orch_pid,
                self._descendants,
                log=self._log,
            )
            self._launcher = None
        self._descendants = []
        self._orch_pid = None
        # Свой PID-файл больше не нужен (дерево гарантированно добито выше).
        # ВАЖНО: удаляем ДО восстановления env (иначе потеряем путь к своему файлу).
        try:
            pid_file = os.environ.get("INSPECTOR_PID_FILE", "")
            if f"_harness_{os.getpid()}_{self._port}" in pid_file:
                Path(pid_file).unlink(missing_ok=True)
        except OSError:
            pass
        # env-restore (Task 0.4): вернуть переменные к состоянию до start().
        self._restore_env()

    def _restore_env(self) -> None:
        """Восстановить env-переменные из снимка start() (None → удалить)."""
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._saved_env = {}

    def kill_child(self, name: str) -> int:
        """Fault-injection (Ф3.7): жёстко убить дочерний процесс по имени (SIGKILL).

        PID берётся через driver ``introspect.status`` (честная наблюдаемость —
        сам процесс отдаёт ``os.getpid()``). SIGKILL, а НЕ ``process.stop``:
        graceful stop → exitcode 0 → статус "stopped" → авто-рестарт не триггерится.
        SIGKILL → crash (exitcode != 0) → монитор ловит по ``is_alive()`` за ≤ poll
        (0.5с), а не ждёт heartbeat_timeout 15с. Так тест проверяет реальную
        супервизию: смерть → авто-рестарт → поток данных возобновился.

        Args:
            name: имя дочернего процесса в топологии (source/hub).

        Returns:
            PID убитого процесса.

        Raises:
            RuntimeError: имя не найдено / нет pid в ответе / driver не поднят.
        """
        res = self.driver.introspect_status(name)
        payload = _find_payload(res, "pid", "process")
        pid = payload.get("pid") if isinstance(payload, dict) else None
        if not isinstance(pid, int) or pid <= 0:
            raise RuntimeError(f"kill_child('{name}'): pid не найден в introspect.status (ответ: {res!r})")
        _hard_kill_pid(pid, log=self._log, name=name)
        return pid

    def _orchestrator_pid(self) -> Optional[int]:
        """pid процесса-оркестратора (ProcessManager) для scoped-teardown. None если нет."""
        if self._launcher is None:
            return None
        try:
            proc = (self._launcher.get_status() or {}).get("process") or {}
            return proc.get("pid")
        except Exception:  # noqa: BLE001 — pid не критичен, есть штатный shutdown
            return None

    def __enter__(self) -> BackendDriver:
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()
