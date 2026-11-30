---
name: feedback-runtime-rebind-injection-needs-live-globals
description: "Поломка без правки файлов: метод переписать из исходника и подменить на классе; exec только в живые глобалы модуля, копия прячет monkeypatch тестов и даёт ложные красные / runtime break-injection by rebinding a method must exec into live module globals"
module: []
mechanism: [break-injection, test-infra]
role: [reviewer]
---

A reviewer who must not touch tracked files (read-only, or a queued pre-merge run uses the same tree) can run an
injection matrix with a pytest plugin loaded by `-p <name>` from a scratch dir: take `inspect.getsource(Cls.method)`,
apply an exact `str.replace` (assert count == 1 on the original indentation, then dedent), `exec` it and `setattr` the
function back on the class; an env var selects the injection; print a marker so a run without the patch is visible.

**Why:** the first version exec'd into `dict(vars(module))`. The rebound function got a copy of the globals, so tests
that `monkeypatch.setattr(module, "datetime", ...)` no longer reached it: 5 false reds in `test_frame_saver.py` that
looked like collateral of the injection (2026-11-30, `save_now` branch review). With
`exec(code, module.__dict__, local_ns)` each injection gave exactly the predicted single red.

**How to apply:** pass the live module dict as globals and a separate dict as locals. Collateral reds from a rebound
method are first suspected to be harness artifacts (globals, decorators, closures). Related: [[CRAFT-injection]].
