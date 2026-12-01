registry: defects.md
| C-NN | **`device_remove` в хабе не очищает `devices.state.<id>`** — вход: `merge("devices.state.<id>", {})`, проверено на `TreeStore`: дельт нет, поддерево осталось; выход: показания удалённого прибора живут в дереве. Нужен `delete`; `StateStoreManager` и IPC не проверялись | полоса «Ф» (inspector-bottles-24) | открыт 2026-11-30 |
