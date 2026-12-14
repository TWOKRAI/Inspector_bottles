"""Purpose: Явный стенд двух издателей. Заголовок передачи не доказывает исполнения."""

__all__ = ["complete", "execute", "publish", "start_line"]

import time
from uuid import uuid4

from multiprocess_framework.modules.state_store_module.core.event_window import EventWindow


def start_line(plugin):
    progress = plugin._progress
    sources = {role: EventWindow() for role in ("transfer", "execution")}
    plugin.pause(plugin._ctx)
    for role, window in sources.items():
        plugin.receive_outcomes(
            role, window.snapshot(time.time(), owner=progress.owner, arm="", run_token="", accepting=False, active=[])
        )
    plugin.resume(plugin._ctx)
    token = uuid4().hex
    for accepting in (False, True):
        for role, window in sources.items():
            plugin.receive_outcomes(
                role,
                window.snapshot(
                    time.time(), owner=progress.owner, arm=progress.arm, run_token=token, accepting=accepting, active=[]
                ),
            )
    assert progress.ready(time.time())
    plugin._test_sources = sources
    return sources


def publish(plugin, role, **fields):
    progress = plugin._progress
    window = plugin._test_sources[role]
    event = dict(owner=progress.owner, arm=progress.arm, run_token=progress.token, subject=progress.subject)
    event.update(fields)
    window.append(event)
    plugin.receive_outcomes(
        role,
        window.snapshot(
            time.time(), owner=progress.owner, arm=progress.arm, run_token=progress.token, accepting=True, active=[]
        ),
    )


def complete(plugin, out):
    if "robot_job" in out:
        publish(plugin, "execution", job_id=out["robot_job"]["job_id"], op="enqueue_job", stage="done", cmd_seq=1)
    for ret in out.get("robot_return_jobs", []):
        publish(plugin, "execution", job_id=ret["job_id"], op="return_job", stage="done")


def execute(plugin, items):
    """Сначала прогнать кадр, потом отдельно доставить исполнение каждой выданной команды."""
    results = plugin.process(items)
    for result in results:
        complete(plugin, result)
    return results
