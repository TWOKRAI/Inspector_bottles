---
name: feedback-a-registry-scanner-test-needs-a-clean-singleton
description: "A ServiceRegistry/scanner test goes green on a leftover singleton entry; service.py is loaded by file path, so relative imports fail there — реестр сервисов, сканер, ложно зелёный тест регистрации"
module: [services/journal, service_module]
mechanism: [test-infra, lifecycle]
metadata:
  type: feedback
---

`ServiceRegistry` is a process-wide singleton and `discover()` loads each `service.py` by file path, outside its package.

**Why:** a test that only asks `registry.get("journal")` after the module was imported directly stays green with
`@register_service` removed (the earlier entry is still there), and a second import raises `ValueError`. A relative import
(`from .wiring import …`) works on direct import and fails under the scanner (task 1.2a, injections S02 and S03).

**How to apply:** in the test, save and `unregister` the entry, run `discover(<package dir>)`, assert `failed == []` and
`loaded == ["service.py"]`, then restore (helper `_scanned_entry` in `Services/journal/tests/test_journal_service.py`).
Use absolute imports in `service.py`; nothing else imports that module.
