"""Run evidence must survive the next run (F.10).

Snakemake deletes a rule's outputs before re-running that rule, and several
files under ``pipeline_logs/`` are rule outputs. Backing the directory up was a
human convention, which is how part of one run's evidence was lost. These tests
cover the ``onstart`` copy that replaces the convention, and in particular the
two ways it could do harm: copying the retention directory into itself, and
pruning something a user put there by hand.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO / "workflow" / "scripts" / "retention" / "retain_logs.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("retain_logs", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


retain = _load_module()


@pytest.fixture
def logs_dir(tmp_path: Path) -> Path:
    """A directory shaped like pipeline_logs/."""
    logs = tmp_path / "pipeline_logs"
    (logs / "csv").mkdir(parents=True)
    (logs / "reports").mkdir()
    (logs / "logs" / "__pycache__").mkdir(parents=True)
    (logs / "csv" / "host_metadata.csv").write_text("Organism_Name\nEscherichia coli\n")
    (logs / "csv" / "phage_host_links.csv").write_text("Phage_ID,Source_DB\np1,RefSeq\n")
    (logs / "reports" / "database_validation.html").write_text("<html></html>")
    (logs / "logs" / "__pycache__" / "junk.pyc").write_text("x")
    return logs


def test_copies_the_whole_tree(logs_dir: Path) -> None:
    written = retain.retain_logs(logs_dir, log=lambda _: None)
    assert written is not None
    assert (written / "csv" / "host_metadata.csv").read_text().endswith("coli\n")
    assert (written / "reports" / "database_validation.html").exists()
    assert (written / retain.MANIFEST_NAME).is_file()

    manifest = json.loads((written / retain.MANIFEST_NAME).read_text())
    assert manifest["source"] == str(logs_dir.resolve())
    assert manifest["files"] == 3  # the __pycache__ file is skipped
    assert manifest["bytes"] > 0


def test_default_root_is_not_copied_into_itself(logs_dir: Path) -> None:
    """The default root sits inside the logs directory, so it must be skipped."""
    first = retain.retain_logs(logs_dir, now=datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc),
                               log=lambda _: None)
    second = retain.retain_logs(logs_dir, now=datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc),
                                log=lambda _: None)
    assert first is not None and second is not None
    assert first.parent == second.parent == (logs_dir / retain.DEFAULT_SUBDIR).resolve()
    # The second copy must not contain the first one.
    assert not (second / retain.DEFAULT_SUBDIR).exists()
    assert sorted(p.name for p in second.rglob("*") if p.is_file()) == [
        "RETENTION.json",
        "database_validation.html",
        "host_metadata.csv",
        "phage_host_links.csv",
    ]


def test_retention_root_outside_the_logs_directory(logs_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "elsewhere"
    written = retain.retain_logs(logs_dir, retention_root=root, log=lambda _: None)
    assert written is not None and written.parent == root.resolve()
    assert (written / "csv" / "host_metadata.csv").exists()
    assert not (logs_dir / retain.DEFAULT_SUBDIR).exists()


def test_prunes_to_the_last_n_runs(logs_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "retained"
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    written = [
        retain.retain_logs(logs_dir, retention_root=root, keep=3,
                           now=base + timedelta(days=day), log=lambda _: None)
        for day in range(5)
    ]
    assert all(w is not None for w in written)
    kept = sorted(p.name for p in root.iterdir() if p.is_dir())
    assert kept == [w.name for w in written[-3:]]


def test_pruning_never_removes_something_a_user_left_there(logs_dir: Path, tmp_path: Path) -> None:
    """Only directories carrying a manifest are candidates for deletion."""
    root = tmp_path / "retained"
    root.mkdir()
    keepsake = root / "20260101T000000Z-my-own-backup"
    keepsake.mkdir()
    (keepsake / "important.csv").write_text("do not delete me\n")

    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for day in range(4):
        retain.retain_logs(logs_dir, retention_root=root, keep=1,
                           now=base + timedelta(days=day), log=lambda _: None)

    assert (keepsake / "important.csv").read_text() == "do not delete me\n"
    managed = [p for p in root.iterdir() if (p / retain.MANIFEST_NAME).is_file()]
    assert len(managed) == 1


def test_refuses_when_the_root_is_the_logs_directory(logs_dir: Path) -> None:
    messages: list[str] = []
    assert retain.retain_logs(logs_dir, retention_root=logs_dir, log=messages.append) is None
    assert any("itself" in m for m in messages)


def test_missing_logs_directory_is_not_an_error(tmp_path: Path) -> None:
    assert retain.retain_logs(tmp_path / "nothing-here", log=lambda _: None) is None


def test_a_failure_does_not_raise(logs_dir: Path, tmp_path: Path, monkeypatch) -> None:
    """Losing the previous run's evidence must not fail the run producing new evidence."""
    def explode(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(retain.shutil, "copytree", explode)
    messages: list[str] = []
    assert retain.retain_logs(logs_dir, retention_root=tmp_path / "r", log=messages.append) is None
    assert any("disk full" in m for m in messages)


def test_keep_must_be_at_least_one(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        retain.prune(tmp_path, keep=0, log=lambda _: None)


def test_run_id_is_sortable_and_matches_the_benchmark_format() -> None:
    early = retain.run_id(datetime(2026, 12, 2, 13, 33, 32, tzinfo=timezone.utc))
    late = retain.run_id(datetime(2026, 12, 8, 19, 31, 45, tzinfo=timezone.utc))
    assert early == "20261202T133332Z"
    assert early < late


class TestWorkflowWiring:
    """The handler is useless if the workflow never calls it."""

    def test_both_snakefiles_include_the_module(self) -> None:
        for name in ("Snakefile", "Snakefile.ci"):
            text = (REPO / "workflow" / name).read_text(encoding="utf-8")
            assert 'include: "rules/retention.smk"' in text, name

    def test_the_module_registers_an_onstart_handler(self) -> None:
        text = (REPO / "workflow" / "rules" / "retention.smk").read_text(encoding="utf-8")
        assert "onstart:" in text
        assert "retain_logs(" in text

    def test_no_other_onstart_handler_would_override_it(self) -> None:
        """Snakemake keeps only the last onstart, so there must be exactly one."""
        handlers = [
            path
            for path in (REPO / "workflow").rglob("*.smk")
            if "onstart:" in path.read_text(encoding="utf-8")
        ]
        handlers += [
            path
            for path in (REPO / "workflow").glob("Snakefile*")
            if "onstart:" in path.read_text(encoding="utf-8")
        ]
        assert [p.name for p in handlers] == ["retention.smk"]

    def test_config_declares_the_retention_block(self) -> None:
        text = (REPO / "workflow" / "config" / "config.yaml").read_text(encoding="utf-8")
        assert "log_retention:" in text
        assert '/pipeline-logs/retained' in text
