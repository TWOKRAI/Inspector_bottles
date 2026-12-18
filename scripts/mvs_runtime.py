"""Проверка установленного MVS и запуск Inspector на Linux без загрузки SDK в проверяющем процессе."""

from __future__ import annotations

import argparse
import os
import platform
import sys
from pathlib import Path

LIBRARY = "libMvCameraControl.so"
# e_machine, имена каталогов в дистрибутивах MVS.
TARGETS = {"aarch64": (183, ("aarch64", "arm64")), "x86_64": (62, ("64", "x86_64"))}


def find_runtime(roots: list[Path], machine: str) -> Path:
    """Найти 64-битный ELF для этой машины. Заголовок читаем без dlopen."""
    target = TARGETS.get(machine.lower())
    if target is None:
        raise ValueError(f"Для MVS ожидается aarch64 или x86_64, получено {machine}")
    arch, folders = target
    checked = []
    for root in roots:
        for folder in (root, root / "lib"):
            for directory in (folder, *(folder / part for part in folders)):
                library = directory / LIBRARY
                checked.append(str(library))
                if not library.is_file():
                    continue
                try:
                    with library.open("rb") as stream:
                        header = stream.read(64)
                except OSError as exc:
                    raise ValueError(f"Ошибка чтения {library}: {exc}") from exc
                if len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01" or header[16:18] != b"\x03\x00":
                    raise ValueError(f"{library}: ожидается динамическая библиотека ELF64 little-endian")
                actual = int.from_bytes(header[18:20], "little")
                if actual != arch:
                    raise ValueError(f"{library}: e_machine={actual}, для {machine} требуется {arch}")
                return directory.resolve()
    raise ValueError(f"{LIBRARY} не найдена. Укажите --sdk-dir. Проверены пути:\n" + "\n".join(checked))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-dir", type=Path, help="корень официальной установки MVS или каталог с .so")
    parser.add_argument("--run", nargs=argparse.REMAINDER, help="запустить Inspector с оставшимися аргументами")
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux") or sys.maxsize <= 2**32:
        parser.error("Нужен Linux с 64-битным Python")
    if args.sdk_dir is not None:
        roots = [args.sdk_dir.expanduser()]
    else:
        roots = [Path(p) for p in os.environ.get("LD_LIBRARY_PATH", "").split(":") if p.startswith("/")]
        runtime = os.environ.get("MVCAM_COMMON_RUNENV")
        if runtime:
            roots.append(Path(runtime))
        roots.append(Path("/opt/MVS"))
    try:
        machine = platform.machine()
        directory = find_runtime(roots, machine)
    except ValueError as exc:
        parser.error(str(exc))
    if ":" in directory.as_posix().removeprefix(directory.drive) or ";" in str(directory):
        parser.error("Недопустимый разделитель пути в имени каталога SDK")
    print(f"MVS {machine}: {directory / LIBRARY}. Заголовок проверен, SDK не загружался.", flush=True)
    if args.run is None:
        return 0
    env = os.environ.copy()
    previous = env.get("LD_LIBRARY_PATH")
    env["LD_LIBRARY_PATH"] = str(directory) + (":" + previous if previous else "")
    launcher = Path(__file__).resolve().parents[1] / "multiprocess_prototype" / "run.py"
    os.execve(sys.executable, [sys.executable, str(launcher), *args.run], env)  # nosec B606
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
