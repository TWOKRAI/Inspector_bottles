# LK1 — бриф developer

TASK: Перевод показаний у владельцев соединений для [LK1](LK1.md).
ROLE: developer
CHAIN: общий словарь → таблицы сервисов → проверка на обоих источниках

DESIGN:
У хаба входом служит поле `conn` из снимка, у камеры поле `state` внутри `link`.
Вызвать общий `translate_link_state` со словарём своего сервиса. Сохранить `disconnecting`.
У камеры `idle` означает успешную пробу. Для `silent` нет подтверждения доступности.

FILES:
  1. Services/device_hub/link_state.py
  2. Services/device_hub/tests/test_link_state.py
  3. Services/device_hub/README.md
  4. Services/camera_device/link_state.py
  5. Services/camera_device/tests/test_link_state.py
  6. Services/camera_device/README.md

REDS:
  - Services/device_hub/tests/test_link_state.py::test_hub_conn_mapping
  - Services/camera_device/tests/test_link_state.py::test_camera_mapping

TESTS: `python -m pytest -q Services/device_hub/tests/test_link_state.py Services/camera_device/tests/test_link_state.py`
OUT OF SCOPE: цикл соединения, запись в журнал и изменение сообщений.
