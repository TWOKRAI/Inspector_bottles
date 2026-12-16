"""Cross the journal binding using real source files, without importing the application."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
import yaml

from scripts.atlas.__main__ import main
from scripts.atlas.journal import _resolution
from scripts.atlas.tests.test_plan_index import _MODULES

SYSTEM = "multiprocess_prototype/backend/config/system.yaml"
SQL = "Services.documents.wiring:make_journal_storage"
MEMORY = "Services.journal.memory_storage:make"
WIRING = "Services/journal/wiring.py"
CFG = """factory: Services.journal.wiring.make_journal_sink
config:
  default_storage: ram
  storages:
    ram: {factory: Services.journal.memory_storage.make}
"""


@pytest.fixture
def journal(repo, capsys):
    root = Path(__file__).resolve().parents[3]
    for path in [
        SYSTEM,
        WIRING,
        "Services/journal/policy.py",
        "Services/journal/interfaces.py",
        "Services/journal/memory_storage.py",
        "Services/documents/store.py",
        "Services/documents/wiring.py",
        "multiprocess_framework/modules/process_module/managers/observability_wiring.py",
    ]:
        repo.write(path, (root / path).read_text("utf8"))
    repo.write(".gitignore", "data/\n")
    repo.write("modules.yaml", _MODULES)
    repo.write("ram.yaml", CFG)
    repo.commit("initial")

    def query(*args, symbol="_build_storage"):
        assert main(["context", symbol, "--format", "json", "--root", str(repo.path), *args]) == 0
        data = json.loads(capsys.readouterr().out)
        return data["dynamic"], {r["storage"]: r for r in data["shown"] if r["kind"] == "storage"}, data

    return query


def test_real_dispatch_and_system_layer(journal, repo, capsys):
    info, rows, data = journal()
    assert info["status"] == "unknown" and not rows and info["dispatch_found"]
    assert {SQL, MEMORY} <= {r["factory"] for r in data["shown"] if r["kind"] == "factory?"}
    assert {"dispatch", "resolver"} <= set(data["counts"])
    info, rows, data = journal("--journal-config", SYSTEM, symbol="_prefix_test")
    assert info["default_storage"] == "main" and set(rows) == {"main", "hot"}
    assert info["observation"]["status"] == "not_observed"
    for row in rows.values():
        assert row["factory"] == SQL and row["status"] == "configured"
        assert row["implementation_candidate"] == "Services.documents.store.DocumentStore"
        assert main(["read", row["read"], "--root", str(repo.path)]) == 0
        assert SQL in capsys.readouterr().out


@pytest.mark.parametrize(
    ("cfg", "state"),
    [
        (CFG + "    ram: {factory: elsewhere:make}\n", "ambiguous"),
        (CFG.replace("storage.make", "storage.absent"), "unknown"),
        (CFG.replace("ram: {", "none: {"), "unknown"),
        (CFG.replace("make_journal_sink", "make_another_sink"), "unknown"),
        ("[", "unknown"),
        (CFG + "    extra: {}\n", "partial"),
    ],
)
def test_unresolved_layer(journal, repo, cfg, state):
    repo.write("ram.yaml", cfg)
    info, rows, _ = journal("--journal-config", "ram.yaml")
    assert info["status"] == state
    assert (state == "partial") == any(row["status"] == "configured" for row in rows.values())


def test_observation_is_separate_and_versioned(journal, repo):
    args = ["--journal-config", "ram.yaml"]
    info, rows, data = journal(*args)
    assert rows["ram"]["factory"] == MEMORY
    assert rows["ram"]["implementation_candidate"] == "Services.journal.memory_storage.MemoryStorage"
    record = dict(
        project=data["project"],
        sha=data["head"],
        python=info["python"],
        config_sha256=info["config_sha256"],
        storage="ram",
        factory=MEMORY,
        implementation=rows["ram"]["implementation_candidate"],
        instance="test",
        run_id="run1",
        protocol="fixture",
    )
    path = repo.path / "data/sample.json"
    args.extend(["--observation", str(path)])
    for changes, expected in [
        ({"run_id": ""}, "invalid_report"),
        ({"factory": SQL}, "conflict"),
        ({"instance": None}, "invalid_report"),
        ({}, "reported_match"),
    ]:
        path.write_text(json.dumps({**record, **changes}))
        assert journal(*args)[0]["observation"]["status"] == expected
    repo.write("ram.yaml", CFG + "\n")
    assert journal(*args)[0]["observation"]["status"] == "snapshot_mismatch"
    repo.write("ram.yaml", CFG)
    repo.write("Services/documents/store.py", "# changed\n")
    assert journal(*args)[0]["observation"]["status"] == "snapshot_mismatch"


def test_rebound_factory_is_not_selected(journal, repo):
    path = "Services/journal/memory_storage.py"
    repo.write(path, (repo.path / path).read_text("utf8") + "\nmake = other\n")
    assert journal("--journal-config", "ram.yaml")[0]["status"] == "unknown"


@pytest.mark.parametrize(
    "old,new",
    [
        ('spec.get("factory")', 'spec.get("other")'),
        ('config.get("storages")', 'config.get("other")'),
        ("storages[name] = _build_storage(spec)", "storages[name] = something_else(spec)"),
        ("def make_journal_sink(", "def missing_sink("),
        ("storage = resolve_factory(factory_path)", 'storage = resolve_factory("other:make")'),
        (
            "storage = resolve_factory(factory_path)",
            "factory_path = other\n    storage = resolve_factory(factory_path)",
        ),
    ],
)
def test_changed_dispatch_is_unverified(journal, repo, old, new):
    text = (repo.path / WIRING).read_text("utf8")
    assert old in text
    repo.write(WIRING, text.replace(old, new))
    result, rows, _ = journal("--journal-config", "ram.yaml")
    assert not result["dispatch_found"]
    assert rows["ram"]["status"] == "unknown"


def test_competing_factory_declarations(journal, repo):
    path = "Services/journal/memory_storage.py"
    repo.write(path, (repo.path / path).read_text("utf8") + "\ndef make(config) -> MemoryStorage: ...\n")
    result, rows, _ = journal("--journal-config", "ram.yaml")
    assert result["status"] == rows["ram"]["status"] == "ambiguous"


_L1 = CFG.replace("wiring.make_journal_sink", "wiring:make_journal_sink").encode()
_RECIPE = b"""config:
  clock_gap_max_sec: 1
  storages:
    ram: {factory: 'Services.documents.wiring:make_journal_storage'}
"""
_REJECTED = {"journal": "", "field": "clock_gap_max_sec", "layer": "recipe", "kind": "invalid"}


def _report(paths, identity):
    base = yaml.safe_load(_L1)
    config = dict(
        default_storage="ram",
        storages={"ram": {"factory": SQL}},
        rejected_overrides=[_REJECTED.copy()],
        l1_fallback=base["config"],
    )
    effective = dict(factory=base["factory"], config=config)
    paths[0].write_bytes(_RECIPE)
    return dict(
        identity,
        schema="atlas.journal-resolution.v1",
        recipe_sha256=sha256(_RECIPE).hexdigest(),
        resolved_sha256=sha256(json.dumps(effective, sort_keys=True).encode()).hexdigest(),
        resolved=effective,
    )


def test_resolution_and_observation_are_independent(journal, repo, capsys, monkeypatch):
    repo.write("app.yaml", _L1.decode())
    args = ["--journal-config", "app.yaml", "--budget", "32000"]
    info, _, data = journal(*args)
    identity = dict(
        project=data["project"], sha=data["head"], python=info["python"], config_sha256=info["config_sha256"]
    )
    paths = [repo.path / "data/recipe.yaml", repo.path / "data/resolved.json"]
    paths[1].write_text(json.dumps(_report(paths, identity)))
    args.extend(["--journal-resolution", *map(str, paths)])
    info, _, data = journal(*args)
    resolution = info["resolution"]
    assert resolution["status"] == "reported_match" and resolution["rejected_overrides"] == [_REJECTED]
    assert resolution["fallback"] == info["status"] == "configured"
    assert info["observation"]["status"] == "not_observed"
    rows = {r["branch"]: r for r in data["shown"] if r["kind"] == "storage"}
    assert rows["resolved"]["factory"] == SQL and rows["l1_fallback"]["factory"] == MEMORY
    assert "read" not in rows["resolved"] and rows["resolved"]["factory_read"]
    obs = repo.path / "data/obs.json"
    args.extend(["--observation", str(obs)])
    record = dict(
        identity,
        instance="fixture",
        run_id="offline",
        storage="ram",
        factory=MEMORY,
        protocol="fixture",
        implementation=rows["l1_fallback"]["implementation_candidate"],
        resolution_sha256=resolution["report_sha256"],
    )
    for branch, status in [("resolved", "conflict"), ("l1_fallback", "reported_match")]:
        obs.write_text(json.dumps(dict(record, branch=branch)))
        assert journal(*args)[0]["observation"]["status"] == status
    assert main(["context", "_build_storage", "--root", str(repo.path), *args]) == 0
    text = capsys.readouterr().out
    assert "offline · l1_fallback · ram" in text and "fallback_default=ram" in text
    from scripts.atlas import journal as profile

    read = profile._local

    def changing(path):
        contents = read(path)
        if Path(path) == paths[1]:
            paths[1].write_bytes(contents + b" ")
        return contents

    with monkeypatch.context() as patch:
        patch.setattr(profile, "_local", changing)
        assert main(["context", "_build_storage", "--root", str(repo.path), *args]) == 2
        assert "report inputs changed" in capsys.readouterr().err
    assert journal("--journal-config", "app.yaml", "--observation", str(obs))[0]["observation"]["status"] == (
        "snapshot_mismatch"
    )
    paths[0].write_bytes(_RECIPE + b"\n")
    info, rows, _ = journal(*args)
    assert info["resolution"]["status"] == "snapshot_mismatch" and not rows
    assert info["status"] == "unknown" and info["observation"]["status"] == "unverified"


@pytest.mark.parametrize("key", ["project", "sha", "python", "config_sha256", "recipe_sha256", "resolved_sha256"])
def test_resolution_stale_input(tmp_path, key):
    identity = dict(project="project", sha="sha", python="python", config_sha256=sha256(_L1).hexdigest())
    paths = [tmp_path / "recipe.yaml", tmp_path / "report.json"]
    report = _report(paths, identity)
    report[key] = "changed"
    paths[1].write_text(json.dumps(report))
    info = {}
    with pytest.raises(ValueError):
        _resolution(paths, _L1, identity, info)
    assert info["status"] == "snapshot_mismatch"


@pytest.mark.parametrize("layer", ["app", "recipe"])
def test_resolution_refuses_nested_duplicates_even_with_matching_digests(tmp_path, layer):
    duplicate = b"    ram: {factory: 'Services.journal.memory_storage:make'}\n"
    raw = _L1 + duplicate if layer == "app" else _L1
    identity = dict(project="project", sha="sha", python="python", config_sha256=sha256(raw).hexdigest())
    paths = [tmp_path / "recipe.yaml", tmp_path / "report.json"]
    report = _report(paths, identity)
    if layer == "recipe":
        paths[0].write_bytes(_RECIPE + duplicate)
        report["recipe_sha256"] = sha256(paths[0].read_bytes()).hexdigest()
    paths[1].write_text(json.dumps(report))
    with pytest.raises(ValueError, match="duplicate_yaml_key"):
        _resolution(paths, raw, identity, {})


@pytest.mark.parametrize("bad", ["duplicate", "fallback", "layer", "build", "payload", "surrogate", "nan"])
def test_resolution_rejects_bad_report(tmp_path, bad):
    identity = dict(project="project", sha="sha", python="python", config_sha256=sha256(_L1).hexdigest())
    paths = [tmp_path / "recipe.yaml", tmp_path / "report.json"]
    report = _report(paths, identity)
    config = report["resolved"]["config"]
    row = config["rejected_overrides"][0]
    if bad == "fallback":
        config.pop("l1_fallback")
    if bad == "layer":
        row["layer"] = "runtime"
    if bad == "build":
        row["field"] = "build"
    if bad == "payload":
        row["secret"] = "must never be printed"
    if bad == "surrogate":
        row["field"] = "\ud800"
    if bad == "nan":
        config["limit"] = float("nan")
    report["resolved_sha256"] = sha256(json.dumps(report["resolved"], sort_keys=True).encode()).hexdigest()
    text = json.dumps(report)
    paths[1].write_text('{"sha":"sha",' + text[1:] if bad == "duplicate" else text)
    with pytest.raises(ValueError):
        _resolution(paths, _L1, identity, {})
