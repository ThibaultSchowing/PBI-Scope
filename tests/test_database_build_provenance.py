"""Database-build stamp and source_type labels written by ``create_duckdb.py``.

``pipeline_run_provenance`` records the last *full* run. A database-only rebuild
by newer code kept that run's commit, so the database could not be tied to the
code that actually wrote it; ``database_build_provenance`` closes that gap.

``source_type`` was ``'public'`` in ``fact_phages`` but ``'phagescope'`` in the
dimension tables and ``dim_hosts``, so the same filter matched in one table and
silently matched nothing in another. Every table now uses ``public``/``private``.
"""

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "workflow" / "scripts" / "database"))

import create_duckdb  # noqa: E402


@pytest.fixture
def conn():
    c = duckdb.connect(":memory:")
    yield c
    c.close()


def _write_summary(tmp_path, **overrides):
    summary = {
        "provenance_profile": "vendored",
        "snapshot_dates": ["2026-12-02"],
        "provenance_upstream_sha256": "ab" * 32,
    }
    summary.update(overrides)
    path = tmp_path / "summary.json"
    path.write_text(json.dumps(summary), encoding="utf-8")
    return str(path)


def test_build_stamp_records_code_identity_and_parent_run(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("PBI_VERSION", "9.9.9")
    monkeypatch.setenv("PBI_GIT_COMMIT", "c0ffee" * 6 + "abcd")
    conn.execute("CREATE TABLE pipeline_run_provenance (pipeline_run_timestamp VARCHAR, git_commit VARCHAR)")
    conn.execute("INSERT INTO pipeline_run_provenance VALUES ('2026-12-02T17:12:33Z', 'ffeab84')")

    built = datetime(2026, 12, 4, 9, 30, 0, 123, tzinfo=timezone.utc)
    record = create_duckdb._create_database_build_provenance_table(conn, _write_summary(tmp_path), built_at=built)

    row = conn.execute("SELECT * FROM database_build_provenance").fetchdf()
    assert len(row) == 1
    stored = row.iloc[0].to_dict()
    assert stored == record
    assert stored["database_build_timestamp"] == "2026-12-04T09:30:00Z"
    assert stored["pbi_version"] == "9.9.9"
    assert stored["git_commit"] == "c0ffee" * 6 + "abcd"
    assert stored["pipeline_run_timestamp"] == "2026-12-02T17:12:33Z"
    assert stored["host_provenance_profile"] == "vendored"
    assert stored["host_provenance_snapshot_date"] == "2026-12-02"
    assert stored["duckdb_version"] == duckdb.__version__


def test_build_stamp_differs_from_the_full_run_after_a_partial_rebuild(conn, tmp_path, monkeypatch):
    """The case that motivated the table: same run, newer code."""
    conn.execute("CREATE TABLE pipeline_run_provenance (pipeline_run_timestamp VARCHAR, git_commit VARCHAR)")
    conn.execute("INSERT INTO pipeline_run_provenance VALUES ('2026-12-02T17:12:33Z', 'old-commit')")
    monkeypatch.setenv("PBI_GIT_COMMIT", "new-commit")
    create_duckdb._create_database_build_provenance_table(conn, "")
    run_commit = conn.execute("SELECT git_commit FROM pipeline_run_provenance").fetchone()[0]
    build_commit = conn.execute("SELECT git_commit FROM database_build_provenance").fetchone()[0]
    assert (run_commit, build_commit) == ("old-commit", "new-commit")


def test_build_stamp_without_provenance_or_run_tables(conn, monkeypatch):
    monkeypatch.setenv("PBI_GIT_COMMIT", "abc")
    record = create_duckdb._create_database_build_provenance_table(conn, "")
    assert record["host_provenance_profile"] == "off"
    assert record["host_provenance_snapshot_date"] == ""
    assert record["pipeline_run_timestamp"] == ""


def test_build_stamp_is_replaced_not_appended(conn, monkeypatch):
    monkeypatch.setenv("PBI_GIT_COMMIT", "first")
    create_duckdb._create_database_build_provenance_table(conn, "")
    monkeypatch.setenv("PBI_GIT_COMMIT", "second")
    create_duckdb._create_database_build_provenance_table(conn, "")
    assert conn.execute("SELECT git_commit FROM database_build_provenance").fetchall() == [("second",)]


def test_build_stamp_warns_when_commit_unknown(conn, monkeypatch, caplog):
    monkeypatch.setattr(create_duckdb, "_code_identity", lambda: ("0.6.0", ""))
    create_duckdb._create_database_build_provenance_table(conn, "")
    assert "git_commit is empty" in caplog.text


def test_code_identity_matches_the_run_provenance_resolver(monkeypatch):
    monkeypatch.setenv("PBI_VERSION", "1.2.3")
    monkeypatch.setenv("PBI_GIT_COMMIT", "feedface")
    assert create_duckdb._code_identity() == ("1.2.3", "feedface")


def test_build_is_stamped_after_the_associations_view():
    """The stamp must be the last thing written, after the schema is complete."""
    source = (REPO_ROOT / "workflow" / "scripts" / "database" / "create_duckdb.py").read_text(encoding="utf-8")
    body = source[source.index("def create_star_schema_duckdb"):]
    assert body.index("_create_phage_host_associations_view(conn)") < body.index(
        "_create_database_build_provenance_table("
    ) < body.index("conn.close()")


# --------------------------------------------------------------------------- source_type


def test_no_literal_source_type_other_than_public_or_private():
    source = (REPO_ROOT / "workflow" / "scripts" / "database" / "create_duckdb.py").read_text(encoding="utf-8")
    labels = set(re.findall(r"'(\w+)'\s+as\s+source_type", source, flags=re.IGNORECASE))
    assert labels and labels <= {"public", "private"}, labels


def test_normalize_source_type_labels(conn):
    conn.execute("CREATE TABLE dim_hosts (Host_ID VARCHAR, source_type VARCHAR)")
    conn.execute(
        "INSERT INTO dim_hosts VALUES ('h1', 'phagescope'), ('h2', 'private'), ('h3', NULL), ('h4', ' Private ')"
    )
    conn.execute("CREATE TABLE fact_phages (Phage_ID VARCHAR, source_type VARCHAR)")
    conn.execute("INSERT INTO fact_phages VALUES ('p1', 'public'), ('p2', 'private')")
    conn.execute("CREATE VIEW v AS SELECT * FROM dim_hosts")  # views are left alone

    changed = create_duckdb._normalize_source_type_labels(conn)

    assert changed == {"dim_hosts": 3}
    assert dict(conn.execute("SELECT Host_ID, source_type FROM dim_hosts").fetchall()) == {
        "h1": "public", "h2": "private", "h3": "public", "h4": "private",
    }
    assert conn.execute("SELECT DISTINCT source_type FROM fact_phages ORDER BY 1").fetchall() == [
        ("private",), ("public",),
    ]
