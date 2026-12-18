"""A disposable PostgreSQL 16 cluster for integration tests on the local machine."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import socket
import subprocess  # nosec B404 - local test executables selected by _binaries
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


_PREFIX = "inspector-pg16-"
_USER = "inspector_test"
_HOST = "127.0.0.1"
_WAIT_S = 30


def _binaries() -> dict[str, Path]:
    names = ("initdb", "pg_ctl", "psql")
    if os.name == "nt":
        directory = Path(os.environ.get("H12_PG_BIN", "C:/Program Files/PostgreSQL/16/bin"))
        if not directory.is_absolute():
            raise ValueError("H12_PG_BIN must be an absolute path")
        binaries = {name: directory / f"{name}.exe" for name in names}
    else:
        binaries = {}
        for name in names:
            path = shutil.which(name)
            if path is None:
                raise RuntimeError(f"PostgreSQL 16 executable {name} is missing from PATH")
            binaries[name] = Path(path).resolve()
    for binary in binaries.values():
        if not binary.is_file():
            raise RuntimeError(f"PostgreSQL 16 executable is missing: {binary}")
    return binaries


def _environment() -> dict[str, str]:
    # Ignore ambient libpq/service settings such as PGDATA, PGSERVICE and PGPASSWORD.
    return {name: value for name, value in os.environ.items() if not name.upper().startswith("PG")}


def _run(
    binary: Path, args: list[str], env: dict[str, str], *, timeout: float = _WAIT_S + 15, capture: bool = True
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # nosec B603 - resolved test binary and explicit argument list, no shell
        [str(binary), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
        env=env,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )


def _require_success(result: subprocess.CompletedProcess[bytes], operation: str, password: str | None = None) -> None:
    if result.returncode == 0:
        return
    output = ((result.stdout or b"") + (result.stderr or b"")).decode("utf-8", errors="replace")
    if password:
        output = output.replace(password, "<redacted>")
    raise RuntimeError(f"PostgreSQL {operation} failed (exit {result.returncode}): {output[-2000:]}")


def _choose_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((_HOST, 0))
        return listener.getsockname()[1]


def _check_private_root(root: Path, temp_base: Path) -> None:
    # Never recursively remove a substituted path, a junction target, or a parent directory.
    if root.parent != temp_base or not root.name.startswith(_PREFIX) or root.resolve(strict=True) != root:
        raise RuntimeError(f"Refusing to operate on an unexpected temporary cluster directory: {root}")


def _create_root() -> tuple[Path, Path]:
    if os.name == "nt":
        # Python's mkdtemp uses mkdir(0700), which applies a special Windows ACL.
        # PostgreSQL starts under a restricted token and needs the explicit user
        # permissions inherited from the current user's private Temp directory.
        temp_base = (Path(os.environ["LOCALAPPDATA"]) / "Temp").resolve(strict=True)
        root = temp_base / (_PREFIX + secrets.token_hex(16))
        root.mkdir(mode=0o755)
    else:
        temp_base = Path(tempfile.gettempdir()).resolve(strict=True)
        root = Path(tempfile.mkdtemp(prefix=_PREFIX, dir=temp_base))
    _check_private_root(root, temp_base)
    return root, temp_base


def _stop_cluster(pg_ctl: Path, data: Path, env: dict[str, str]) -> None:
    args = ["-D", str(data)]
    status = _run(pg_ctl, [*args, "status"], env)
    if status.returncode == 3:
        return  # the server is already stopped (including a failed startup)
    _require_success(status, "status before shutdown")
    # The PID file must identify our own cluster before signalling the postmaster.
    pid_file = data / "postmaster.pid"
    lines = pid_file.read_text(encoding="utf-8").splitlines()
    if len(lines) < 2 or Path(lines[1]).resolve() != data:
        raise RuntimeError(f"Unexpected PostgreSQL PID file: {pid_file}")
    for mode in ("fast", "immediate"):
        try:
            stopped = _run(pg_ctl, [*args, "-w", "-t", str(_WAIT_S), "-m", mode, "stop"], env)
        except subprocess.TimeoutExpired:
            stopped = None
        status = _run(pg_ctl, [*args, "status"], env)
        if status.returncode == 3 and not pid_file.exists():
            return
        if status.returncode != 0:
            break
        if stopped is not None and stopped.returncode == 0:
            break
    raise RuntimeError(f"Could not verify PostgreSQL shutdown. Temporary cluster retained: {data.parent}")


@contextmanager
def temporary_postgres() -> Iterator[str]:
    """Yield a libpq DSN for a fresh localhost-only cluster using SCRAM authentication.

    The server uses a new directory and an ephemeral TCP port. It is stopped
    and its directory removed on exit, including if the test body raises.
    If shutdown cannot be verified, the directory is preserved for diagnosis.
    """
    binaries = _binaries()
    env = _environment()
    for binary in binaries.values():
        version = _run(binary, ["--version"], env)
        _require_success(version, "version check")
        if not re.search(rb"\(PostgreSQL\) 16(?:\.|\s|$)", version.stdout):
            raise RuntimeError(f"Expected PostgreSQL 16: {binary}")

    root, temp_base = _create_root()
    data = root / "data"
    password = secrets.token_urlsafe(32)
    pwfile = root / "password.txt"
    attempted_start = False
    try:
        fd = os.open(pwfile, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="ascii", newline="\n") as stream:
                stream.write(password + "\n")
            result = _run(
                binaries["initdb"],
                [
                    "-D",
                    str(data),
                    f"--username={_USER}",
                    f"--pwfile={pwfile}",
                    "--auth-host=scram-sha-256",
                    "--auth-local=scram-sha-256",
                    "--encoding=UTF8",
                    "--no-locale",
                ],
                env,
                timeout=90,
            )
            _require_success(result, "initdb", password)
        finally:
            pwfile.unlink(missing_ok=True)

        # Choose the ephemeral port just before starting the server to minimize
        # the interval between releasing the temporary socket and PostgreSQL bind.
        port = _choose_port()
        with (data / "postgresql.conf").open("a", encoding="ascii") as config:
            config.write(
                f"\nlisten_addresses = '{_HOST}'\nport = {port}\n"
                "unix_socket_directories = ''\npassword_encryption = 'scram-sha-256'\n"
            )
        (data / "pg_hba.conf").write_text(f"host all all {_HOST}/32 scram-sha-256\n", encoding="ascii")
        attempted_start = True
        result = _run(
            binaries["pg_ctl"],
            ["-D", str(data), "-l", str(root / "postgres.log"), "-w", "-t", str(_WAIT_S), "start"],
            env,
            # Windows descendants may retain inherited pipe handles after pg_ctl exits.
            capture=False,
        )
        _require_success(result, "startup", password)
        _require_success(_run(binaries["pg_ctl"], ["-D", str(data), "status"], env), "startup status")

        # Only pass credentials through the child's environment, never command arguments.
        psql_env = {**env, "PGPASSWORD": password, "PGCONNECT_TIMEOUT": "5", "PGSSLMODE": "disable"}
        probe = _run(
            binaries["psql"],
            [
                "-X",
                "-w",
                "-A",
                "-t",
                "-q",
                "-h",
                _HOST,
                "-p",
                str(port),
                "-U",
                _USER,
                "-d",
                "postgres",
                "-c",
                "SELECT 1, current_setting('data_directory')",
            ],
            psql_env,
            timeout=10,
        )
        _require_success(probe, "connection check", password)
        value, _, reported_directory = probe.stdout.decode("utf-8").strip().partition("|")
        if value != "1" or not reported_directory or Path(reported_directory).resolve() != data:
            raise RuntimeError("Connection check did not identify the temporary PostgreSQL cluster")
        yield (
            f"host={_HOST} hostaddr={_HOST} port={port} dbname=postgres user={_USER} password={password} "
            "connect_timeout=5 sslmode=disable"
        )
    finally:
        _check_private_root(root, temp_base)
        if attempted_start:
            if data.resolve(strict=True) != data:
                raise RuntimeError(f"Temporary PostgreSQL data directory was replaced: {data}")
            _stop_cluster(binaries["pg_ctl"], data, env)
        shutil.rmtree(root)
