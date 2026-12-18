"""Запуск MVS без установки библиотек на машине тестов."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import mvs_runtime as runtime


def library(folder, arch):
    folder.mkdir(parents=True, exist_ok=True)
    header = bytearray(64)
    header[:7] = b"\x7fELF\x02\x01\x01"
    header[16:18] = b"\x03\x00"
    header[18:20] = arch.to_bytes(2, "little")
    (folder / runtime.LIBRARY).write_bytes(header)
    return folder


def test_selects_target_directory_without_loading(tmp_path):
    arm = library(tmp_path / "lib" / "aarch64", 183)
    x86 = library(tmp_path / "lib" / "64", 62)
    assert runtime.find_runtime([tmp_path], "aarch64") == arm
    assert runtime.find_runtime([tmp_path], "x86_64") == x86
    assert runtime.find_runtime([arm], "aarch64") == arm
    with pytest.raises(ValueError, match="e_machine=62"):
        runtime.find_runtime([x86], "aarch64")
    with pytest.raises(ValueError, match="armv7l"):
        runtime.find_runtime([arm], "armv7l")


def test_missing_or_damaged_runtime(tmp_path):
    with pytest.raises(ValueError, match="--sdk-dir"):
        runtime.find_runtime([tmp_path], "aarch64")
    (tmp_path / runtime.LIBRARY).write_bytes(b"bad")
    with pytest.raises(ValueError, match="ELF64"):
        runtime.find_runtime([tmp_path], "aarch64")


def test_check_and_launch_are_separate(monkeypatch, tmp_path):
    arm = library(tmp_path / "vendor kit" / "lib" / "aarch64", 183)
    env = {"MVCAM_COMMON_RUNENV": str(tmp_path / "vendor kit"), "LD_LIBRARY_PATH": "/old"}
    start = Mock()
    monkeypatch.setattr(runtime, "os", SimpleNamespace(environ=env, execve=start))
    monkeypatch.setattr(runtime, "sys", SimpleNamespace(platform="linux", executable="/python", maxsize=2**63 - 1))
    monkeypatch.setattr(runtime, "platform", SimpleNamespace(machine=lambda: "aarch64"))
    assert runtime.main([]) == 0
    start.assert_not_called()
    with pytest.raises(SystemExit):
        runtime.main(["--sdk-dir", str(tmp_path / "missing"), "--run"])
    start.assert_not_called()
    runtime.main(["--sdk-dir", str(arm), "--run", "--headless", "my recipe.yaml"])
    exe, args, child_env = start.call_args.args
    assert exe == args[0] == "/python"
    assert args[1].endswith("run.py")
    assert args[2:] == ["--headless", "my recipe.yaml"]
    assert child_env["LD_LIBRARY_PATH"] == f"{arm}:/old"
    assert env["LD_LIBRARY_PATH"] == "/old"
