"""Admission and STOP verification for explicitly declared per-frame inspection paths."""

from __future__ import annotations

from collections import deque


def drain_routes(configs: dict) -> dict[str, tuple[str, ...]]:
    return {
        name: tuple(config["drain_sources"])
        for name, proc in list(configs.items())
        if isinstance(proc, dict) and isinstance(config := proc.get("config"), dict) and config.get("drain_sources")
    }


def drain_participants(configs: dict, routes: dict) -> set[str]:
    """Include every declared forwarding process, as well as origins and terminals."""
    forwarding = {
        name
        for name, proc in list(configs.items())
        if isinstance(proc, dict) and isinstance(cfg := proc.get("config"), dict) and cfg.get("drain_targets")
    }
    return forwarding.union(routes, *routes.values())


class InspectionAdmission:
    """One START cycle. Track the earliest observation of each outstanding prefix.

    Reports arrive independently at readiness cadence. The age we can prove here is
    a lower bound, measured from the first observed accepted prefix. Storage is
    bounded by the observation rate and the decision timeout, not the frame rate.
    """

    def __init__(self, deadline: float, decision_timeout_s: float) -> None:
        self.deadline = deadline
        self.decision_timeout_s = decision_timeout_s
        self.opened = False
        self._accepted: dict[str, tuple[str, int]] = {}
        self._completed: dict[tuple[str, str], int] = {}
        self._initial_confirmation: dict[tuple[str, str], int] = {}
        self._pending: dict[str, deque[tuple[int, float]]] = {}

    def observe(
        self,
        routes: dict,
        participants: set[str],
        leaves: dict,
        since: float,
        now: float,
        monotonic_now: float,
        stale_s: float,
        consumers_ready: bool,
        capture_since: float | None = None,
    ) -> tuple[bool, dict[str, str]]:
        reports = {}
        waiting = []
        for name in sorted(participants):
            leaf = leaves.get(name) or {}
            report = leaf.get("inspection")
            at = leaf.get("at", 0)
            if not (
                type(at) in (float, int)
                and since < at <= now
                and now - at <= stale_s
                and leaf.get("ready") is True
                and leaf.get("paused") is False
                and isinstance(report, dict)
            ):
                waiting.append(name)
                continue
            reports[name] = report
            if report.get("error"):
                return False, {name: f"не подтверждена инспекция: {report['error']}"}
            if name in routes and report.get("error") != "":
                return False, {name: "негодный отчёт о результатах инспекции"}
            if type(report.get("pressure", False)) is not bool:
                return False, {name: "негодный отчёт о запасе очереди инспекции"}
            if report.get("pressure") is True:
                return False, {name: "исчерпывается запас очереди инспекции"}

        sources = set().union(*routes.values())
        for source in sorted(sources):
            report = reports.get(source)
            if report is None:
                continue
            epoch, accepted = report.get("epoch"), report.get("accepted")
            if (
                not isinstance(epoch, str)
                or not epoch
                or type(accepted) is not int
                or accepted < 0
                or report.get("error") != ""
                or type(report.get("active")) is not bool
            ):
                return False, {source: "негодный отчёт о захвате"}
            if report.get("active") is not True or (
                capture_since is not None and leaves[source]["at"] <= capture_since
            ):
                waiting.append(source)
            previous = self._accepted.get(source)
            if previous is not None and (previous[0] != epoch or previous[1] > accepted):
                return False, {source: "нарушена последовательность захвата"}
            pending = self._pending.setdefault(source, deque())
            if (previous is None or accepted > previous[1]) and accepted > 0:
                pending.append((accepted, monotonic_now))
            self._accepted[source] = (epoch, accepted)

            completed = accepted
            for terminal, origins in routes.items():
                if source not in origins:
                    continue
                result = reports.get(terminal)
                if result is None:
                    completed = 0
                    continue
                positions = result.get("positions")
                if not isinstance(positions, dict) or source not in positions:
                    return False, {terminal: "негодный отчёт о результатах инспекции"}
                expected_epochs = result.get("expected_epochs")
                if "expected_epochs" in result and (
                    not isinstance(expected_epochs, dict) or expected_epochs.get(source) != epoch
                ):
                    return False, {terminal: f"не подтверждено поколение {source}"}
                position = positions[source]
                if position is None:
                    seq = 0
                elif (
                    not isinstance(position, (tuple, list))
                    or len(position) != 2
                    or position[0] != epoch
                    or type(position[1]) is not int
                    or position[1] <= 0
                ):
                    return False, {terminal: f"не подтверждено поколение {source}"}
                else:
                    seq = position[1]
                pair = (terminal, source)
                # Sources and terminals report on independent schedules. Establish
                # one initial common prefix, without chasing the moving terminal head.
                if not self.opened and accepted < self._initial_confirmation.setdefault(pair, seq):
                    waiting.append(source)
                if seq < self._completed.get(pair, 0):
                    return False, {terminal: f"нарушена последовательность результатов {source}"}
                self._completed[pair] = seq
                completed = min(completed, seq)
            while pending and pending[0][0] <= completed:
                pending.popleft()
            if pending and monotonic_now - pending[0][1] >= self.decision_timeout_s:
                return False, {source: "истёк срок подтверждения кадра инспекции"}

        ready = consumers_ready and not waiting
        if not self.opened and monotonic_now >= self.deadline:
            return False, {name: "истёк срок запуска инспекции" for name in waiting or sorted(participants)}
        if not ready:
            if self.opened:
                return False, {name: "отозван допуск изделий" for name in waiting or sorted(participants)}
        self.opened |= ready
        return ready, {}


def pending_results(routes: dict, leaves: dict, since: float, now: float, stale_s: float) -> dict[str, str]:
    """Compare fresh sealed producer prefixes to each terminal's completed prefixes."""

    def report(name: str) -> dict:
        leaf = leaves.get(name) or {}
        at = leaf.get("at", 0)
        if not (
            type(at) in (float, int)
            and since < at <= now
            and now - at <= stale_s
            and leaf.get("paused") is False
            and leaf.get("ready") is True
        ):
            return {}
        value = leaf.get("drain")
        return value if isinstance(value, dict) else {}

    pending: dict[str, str] = {}
    for terminal, sources in routes.items():
        result = report(terminal)
        positions = result.get("positions")
        if result.get("error") != "" or not isinstance(positions, dict):
            pending[terminal] = "нет свежего подтверждения инспекции"
            continue
        for source in sources:
            closed = report(source)
            if closed.get("error"):
                pending[source] = f"нарушена целостность захвата: {closed['error']}"
                continue
            epoch = closed.get("epoch")
            seq = closed.get("accepted")
            if not isinstance(epoch, str) or not epoch or type(seq) is not int or seq < 0 or closed.get("error") != "":
                pending[source] = "нет подтверждения завершения захвата"
                continue
            got = positions.get(source)
            expected_epochs = result.get("expected_epochs")
            if "expected_epochs" in result and (
                not isinstance(expected_epochs, dict) or expected_epochs.get(source) != epoch
            ):
                pending[terminal] = f"{source} сменилось ожидаемое поколение захвата"
                continue
            if seq == 0 and source in positions and got is None:
                continue  # no product admitted from this source in its lifetime
            if (
                not isinstance(got, (list, tuple))
                or len(got) != 2
                or got[0] != epoch
                or type(got[1]) is not int
                or got[1] <= 0
                or got[1] != seq
            ):
                detail = f"{source} принято до {seq}, нет согласованного подтверждения"
                if got is None and source in positions and seq > 0:
                    detail = f"{source} не подтверждены кадры 1..{seq}"
                elif isinstance(got, (list, tuple)) and len(got) == 2:
                    if got[0] != epoch:
                        detail = f"{source} сменилось поколение захвата"
                    elif type(got[1]) is int and 0 <= got[1] < seq:
                        detail = f"{source} не подтверждены кадры {got[1] + 1}..{seq}"
                pending[terminal] = ", ".join(filter(None, (pending.get(terminal), detail)))
    return pending
