"""Cold-process SDK loading contract for both camera_device vendors."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from Services.hikvision_camera.sdk import bindings


@pytest.mark.parametrize("library", [object(), None])
def test_concurrent_sdk_acquire_attempts_load_library_once(monkeypatch, library):
    loader = Mock(return_value=library)
    monkeypatch.setattr(bindings, "_MvCamCtrldll", None)
    monkeypatch.setattr(bindings, "_load_attempted", False)
    monkeypatch.setattr(bindings, "_load_sdk_library", loader)
    barrier = threading.Barrier(4, timeout=5.0)

    def available(_):
        barrier.wait()
        return bindings.sdk_available()

    with ThreadPoolExecutor(max_workers=4) as executor:
        assert list(executor.map(available, range(4))) == [library is not None] * 4
    loader.assert_called_once_with()
    assert bindings.SDK_AVAILABLE is (library is not None)


@pytest.mark.parametrize("vendor", ["mvs", "mvcr"])
def test_sdk_library_is_not_loaded_before_take_device(vendor):
    # A fresh interpreter detects import-time side effects hidden by pytest's module cache.
    script = textwrap.dedent(
        """
        import sys
        from pathlib import Path

        opens = []

        def observe_native_load(event, args):
            if event == "ctypes.dlopen" and args[0]:
                name = str(args[0]).lower()
                if "mvcameracontrol" in name or "mvcodereaderctrl" in name:
                    opens.append(name)
                    raise OSError("test prohibits actual SDK loading")

        sys.addaudithook(observe_native_load)

        if sys.argv[1] == "mvs":
            from Services.hikvision_camera.plugin.plugin import HikvisionCameraPlugin as Plugin
        else:
            from Services.code_reader.plugin.device_plugin import CodeReaderDevicePlugin as Plugin
            from Services.code_reader.sdk import loader

            # Direct the loader at a real directory even on hosts without IDMVS.
            loader.find_sdk_dir = lambda *args: Path.cwd()

        from multiprocess_framework.modules.process_module.plugins.base import PluginContext
        from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
        from multiprocess_framework.modules.registers_module import RegistersManager
        from multiprocess_framework.modules.worker_module import WorkerManager

        assert not opens, opens
        config = {
            "auto_start": False,
            "reconnect": False,
            "device_select": "ip",
            "device_ip": "10.0.0.1",
        }
        services = MockProcessServices(name="lazy_test", config=config)
        workers = WorkerManager("lazy_test")
        services.worker_manager = workers
        registers = RegistersManager(registers={Plugin.name: Plugin.register_class()})
        ctx = PluginContext(
            services=services, config=config, registers=registers, plugin_name=Plugin.name
        )
        plugin = Plugin()
        try:
            plugin.configure(ctx)
            plugin.create_port()
            plugin.start(ctx)
            assert not opens, opens

            result = plugin.cmd_take_device({})
            assert result["status"] == "error", result
            if sys.platform == "win32" or (sys.argv[1] == "mvs" and sys.platform.startswith("linux")):
                assert opens, "No SDK load attempted by take_device"
        finally:
            plugin.shutdown(ctx)
            workers.stop_all_workers(2.0)
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script, vendor],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
