#!/usr/bin/env python3

import csv
import sys
from pathlib import Path

import duckdb

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "workflow" / "scripts" / "preprocessing"))
sys.path.insert(0, str(REPO_ROOT / "workflow" / "scripts" / "database"))

import download_public_file  # noqa: E402
import create_duckdb  # noqa: E402
import build_public_data_provenance_manifest as provenance_manifest  # noqa: E402


def test_normalize_source_db_from_source_key():
    assert download_public_file._normalize_source_db("RefSeq_Phage_Metadata_URL") == "RefSeq"
    assert download_public_file._normalize_source_db("OnlyOneToken") == "OnlyOneToken"


def test_tsv_header_and_fingerprint(tmp_path):
    tsv_path = tmp_path / "sample.tsv"
    tsv_path.write_text("a\tb\tc\n1\t2\t3\n", encoding="utf-8")

    columns = download_public_file._read_tsv_header(str(tsv_path))
    assert columns == ["a", "b", "c"]
    assert download_public_file._schema_fingerprint(columns)


def test_duckdb_provenance_tables_resilient_to_missing_files():
    conn = duckdb.connect(":memory:")
    create_duckdb._create_dataset_provenance_table(conn, "")
    create_duckdb._create_pipeline_run_provenance_table(conn, "")

    assert conn.execute("SELECT COUNT(*) FROM dataset_provenance").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM pipeline_run_provenance").fetchone()[0] == 0


def test_csv_header_columns_reader(tmp_path):
    csv_path = tmp_path / "mini.csv"
    with open(csv_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["A", "B"])
        writer.writerow(["1", "2"])

    assert create_duckdb._csv_header_columns(str(csv_path)) == {"A", "B"}


# ---------------------------------------------------------------------------
# Run-level revision stamping (R1.1): pbi_version / git_commit must not be
# silently empty, since a data product with no revision cannot be reproduced.
# ---------------------------------------------------------------------------


def test_pbi_version_prefers_environment(monkeypatch):
    monkeypatch.setenv("PBI_VERSION", "9.9.9")
    assert provenance_manifest._safe_pbi_version() == "9.9.9"


def test_git_commit_prefers_environment(monkeypatch):
    monkeypatch.setenv("PBI_GIT_COMMIT", "deadbeefcafe")
    assert provenance_manifest._safe_git_commit() == "deadbeefcafe"


def test_blank_environment_is_treated_as_unset(monkeypatch):
    """An empty container ENV must not win over the other resolution paths."""
    monkeypatch.setenv("PBI_VERSION", "   ")
    assert provenance_manifest._safe_pbi_version() != "   "
    assert provenance_manifest._safe_pbi_version()


def test_version_falls_back_to_source_tree(monkeypatch):
    """The pipeline image copies src/ but never pip-installs pbi."""
    monkeypatch.delenv("PBI_VERSION", raising=False)
    monkeypatch.setattr(
        provenance_manifest,
        "version",
        lambda _name: (_ for _ in ()).throw(provenance_manifest.PackageNotFoundError("pbi")),
    )
    resolved = provenance_manifest._safe_pbi_version()
    assert resolved == provenance_manifest._version_from_source()
    assert resolved, "src/pbi/__init__.py should yield a version"


def test_version_from_source_matches_package_init():
    init_text = (REPO_ROOT / "src" / "pbi" / "__init__.py").read_text(encoding="utf-8")
    assert f'__version__ = "{provenance_manifest._version_from_source()}"' in init_text


def test_version_from_source_tolerates_missing_file(monkeypatch, tmp_path):
    monkeypatch.setattr(provenance_manifest, "_PBI_INIT", tmp_path / "absent.py")
    assert provenance_manifest._version_from_source() == ""


def test_compose_and_dockerfile_pass_the_build_args():
    """The container has no .git, so the commit can only arrive as a build arg."""
    dockerfile = (REPO_ROOT / "workflow" / "Dockerfile").read_text(encoding="utf-8")
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for name in ("PBI_VERSION", "PBI_GIT_COMMIT"):
        assert f"ARG {name}" in dockerfile
        assert name in compose


def test_compose_does_not_blank_the_provenance_stamps():
    """docker-compose.yml must not pass PBI_VERSION / PBI_GIT_COMMIT through
    `environment:`.

    Both spellings resolve to an empty string when the variable is unset on the
    host, and an empty value shadows what the image baked in at build time — so
    pipeline_run_provenance.csv silently records no code revision. Verified
    against Compose v2 / Docker 29. The stamps come from build args; a run-time
    override is passed explicitly with `-e`.
    """
    import re
    from pathlib import Path as _Path

    compose = _Path(__file__).resolve().parents[1] / "docker-compose.yml"
    text = compose.read_text()

    # the build args must still be there
    assert re.search(r"^\s+PBI_VERSION:\s", text, re.M), "build arg PBI_VERSION missing"
    assert re.search(r"^\s+PBI_GIT_COMMIT:\s", text, re.M), "build arg PBI_GIT_COMMIT missing"

    # ...but no environment passthrough, in either spelling
    for name in ("PBI_VERSION", "PBI_GIT_COMMIT"):
        assert not re.search(rf"^\s*-\s*{name}\s*$", text, re.M), (
            f"`- {name}` under environment: blanks the image ENV when the host "
            f"variable is unset")
        assert not re.search(rf"^\s*-\s*{name}=", text, re.M), (
            f"`- {name}=...` under environment: overrides the image ENV")
