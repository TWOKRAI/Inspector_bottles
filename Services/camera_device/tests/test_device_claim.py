"""Cross-process exclusion without loading either camera adapter."""

import subprocess
import sys

from Services.camera_device.interface import DeviceInfo
from Services.camera_device.ownership import DeviceClaim


def test_owner_process_exit_releases_lock_without_cleanup(tmp_path):
    script = """
import os
import sys
from pathlib import Path
from Services.camera_device.interface import DeviceInfo, PortError
from Services.camera_device.ownership import DeviceClaim
claim = DeviceClaim(Path(sys.argv[1]))
try:
    claim.acquire(DeviceInfo('SN-1'))
except PortError as exc:
    assert exc.kind == 'busy'
    sys.exit(38)
os._exit(37)
"""

    def attempt():
        return subprocess.run([sys.executable, "-c", script, str(tmp_path)], timeout=10, check=False).returncode

    contender = DeviceClaim(tmp_path)
    contender.acquire(DeviceInfo("sn-1"))
    try:
        assert attempt() == 38
    finally:
        contender.release()
    assert attempt() == 37  # child exited with the lock held, without destructors
    contender.acquire(DeviceInfo("SN-1"))
    contender.release()
    contender.release()
