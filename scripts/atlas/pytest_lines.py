"""Опциональное измерение во время pytest call. Модуль загружается только при записи."""

from pathlib import Path

import coverage
import pytest


class CallLines:
    def __init__(self, root: Path, paths: dict[str, str]):
        self.meta = {"tool": "coverage.py", "version": coverage.__version__, "phase": "call"}
        self.paths = {root / path: path for path in paths}
        self.by_case = {}

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_load_initial_conftests(self, early_config):
        # Stop before pytest-cov can reset its data file, including options from pytest.ini.
        if getattr(early_config.known_args_namespace, "cov_source", None) or coverage.Coverage.current():
            raise pytest.UsageError("atlas --trace-lines requires a separate run without active coverage or --cov")
        return (yield)

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_runtest_call(self, item):
        if coverage.Coverage.current() is not None or item.nodeid in self.by_case:
            pytest.exit("atlas --trace-lines: conflicting collector or repeated case", returncode=4)
        # Каждому параметру свой сборщик. Соседние вызовы не делят контекст.
        measurement = coverage.Coverage(data_file=None, config_file=False)
        measurement.start()
        try:
            return (yield)
        finally:
            measurement.stop()
            data = measurement.get_data()
            self.by_case[item.nodeid] = {
                rel: sorted(data.lines(filename) or ())
                for filename in sorted(data.measured_files())
                if (rel := self.paths.get(Path(filename)))
            }
