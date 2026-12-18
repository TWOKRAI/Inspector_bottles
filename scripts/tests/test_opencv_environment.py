"""C-165. Конфликт поставщиков cv2 проходит обычную проверку зависимостей."""

from importlib.metadata import PackageNotFoundError, version

import cv2


def test_single_opencv_provider_matches_loaded_binary():
    """Проверяем также бинарник, оставшийся после установки поверх другого пакета."""
    installed = {}
    for package in (
        "opencv-python",
        "opencv-contrib-python",
        "opencv-python-headless",
        "opencv-contrib-python-headless",
    ):
        try:
            installed[package] = version(package)
        except PackageNotFoundError:
            continue

    assert set(installed) == {"opencv-contrib-python"}, installed
    # Последнее число в версии колеса — номер сборки Python.
    assert cv2.__version__ == installed["opencv-contrib-python"].rsplit(".", 1)[0]
    assert callable(cv2.ximgproc.thinning)
