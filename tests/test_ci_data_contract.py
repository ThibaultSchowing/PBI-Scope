#!/usr/bin/env python3
"""
Data-contract checks on a real build: what 0.8.0 promises about the database.

The unit tests prove these behaviours on hand-made fixtures; this module proves
them on whatever the pipeline actually produced — in CI the RefSeq + PhagesDB +
``test_private`` subset, by hand the full build. It covers what the CI smoke
tests did not:

* the build stamps itself (``database_build_provenance``, ``pbi_version``);
* host evidence is attached to associations and filterable;
* associations join their phage on ``(Phage_ID, Source_DB)``, exactly once;
* seeded negative sampling is reproducible and never emits a recorded pair;
* the pair iterator yields batches of exactly ``batch_size``.

Run after the pipeline, inside the pipeline image:
    DATA_PATH=/data/processed pytest tests/test_ci_data_contract.py -v

As in ``test_pbi_ci_smoke.py``, missing outputs skip unless ``PBI_CI_STRICT=1``.
``PBI_EXPECT_GIT_COMMIT`` (set in CI to the commit under test) is checked
against the stamp when present.
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import pbi  # noqa: E402
from pbi import get_default_paths, quick_connect  # noqa: E402
from pbi.query_utils import HOST_EVIDENCE_VALUES  # noqa: E402

STRICT = os.environ.get("PBI_CI_STRICT") == "1"


def _missing(reason: str):
    """Skip when run by hand against a partial build; fail in CI."""
    if STRICT:
        pytest.fail(f"{reason} (PBI_CI_STRICT=1: the CI subset must produce it)")
    pytest.skip(reason)


@pytest.fixture(scope="module")
def retriever():
    paths = get_default_paths()
    if not paths["database"].exists():
        _missing(f"Database not found: {paths['database']}")
    r = quick_connect()
    yield r
    r.close()


@pytest.fixture(scope="module")
def conn(retriever):
    return retriever.conn


@pytest.fixture(scope="module")
def evidence_counts(conn):
    if not _has_table(conn, "dim_host_provenance"):
        _missing("dim_host_provenance absent: host provenance was not enabled for this build")
    assert {"Source_DB", "Host_Evidence", "Host_Method"} <= _columns(conn, "phage_host_associations")
    return dict(conn.execute(
        "SELECT Host_Evidence, COUNT(*) FROM phage_host_associations GROUP BY 1"
    ).fetchall())


@pytest.fixture(scope="module")
def positives(retriever):
    if not retriever._has_host_data:
        _missing("no host genomes in this build")
    df = retriever.get_phage_host_metadata(where_clause="1=1 ORDER BY pha.Phage_ID, pha.Host_ID", limit=100)
    if df.empty:
        _missing("no phage-host associations")
    return df


def _has_table(conn, name: str) -> bool:
    return bool(conn.execute(
        "SELECT COUNT(*) FROM duckdb_tables() WHERE table_name = ?", [name]
    ).fetchone()[0])


def _columns(conn, relation: str) -> set:
    return {row[0] for row in conn.execute(f"DESCRIBE {relation}").fetchall()}


# ---------------------------------------------------------------------------
# The build says which code made it
# ---------------------------------------------------------------------------

class TestBuildProvenance:
    def test_database_build_is_stamped_once(self, conn):
        if not _has_table(conn, "database_build_provenance"):
            _missing("database_build_provenance table absent (database built before 0.8.0)")
        rows = conn.execute("SELECT pbi_version, git_commit FROM database_build_provenance").fetchall()
        assert len(rows) == 1

    def test_stamp_matches_the_code_under_test(self, conn):
        if not _has_table(conn, "database_build_provenance"):
            _missing("database_build_provenance table absent")
        version, commit = conn.execute(
            "SELECT pbi_version, git_commit FROM database_build_provenance"
        ).fetchone()
        assert version == pbi.__version__
        expected = os.environ.get("PBI_EXPECT_GIT_COMMIT")
        if expected:
            assert commit == expected, "the image was built without PBI_GIT_COMMIT, or from other code"

    def test_pipeline_run_records_a_version(self, conn):
        if not _has_table(conn, "pipeline_run_provenance"):
            _missing("pipeline_run_provenance table absent")
        versions = {r[0] for r in conn.execute("SELECT pbi_version FROM pipeline_run_provenance").fetchall()}
        assert versions and all(versions), f"empty pbi_version in pipeline_run_provenance: {versions}"


# ---------------------------------------------------------------------------
# Host evidence
# ---------------------------------------------------------------------------

class TestHostEvidence:
    def test_only_known_evidence_values(self, evidence_counts):
        unknown = {k for k in evidence_counts if k is not None and k not in HOST_EVIDENCE_VALUES}
        assert not unknown

    def test_almost_every_association_carries_evidence(self, evidence_counts):
        # The snapshot is dated; CI downloads current upstream data, so a phage
        # added upstream since the snapshot has no evidence. A few such rows are
        # expected; a large share means the reconciliation join broke.
        total = sum(evidence_counts.values())
        assert total > 0
        assert evidence_counts.get(None, 0) / total < 0.05, evidence_counts

    def test_private_associations_are_labelled_private(self, conn, evidence_counts):
        rows = conn.execute("""
            SELECT pha.Host_Evidence, COUNT(*)
            FROM phage_host_associations pha
            JOIN fact_phages p ON p.Phage_ID = pha.Phage_ID AND p.Source_DB = pha.Source_DB
            WHERE p.source_type = 'private'
            GROUP BY 1
        """).fetchall()
        if not rows:
            _missing("no private associations in this build")
        assert dict(rows).keys() == {"private_user_supplied"}

    def test_filter_returns_only_the_requested_evidence(self, retriever, evidence_counts):
        present = [k for k in evidence_counts if k is not None]
        for value in present:
            df = retriever.get_phage_host_metadata(host_evidence=[value], limit=200)
            assert len(df) > 0
            assert set(df["Host_Evidence"]) == {value}

    def test_unknown_evidence_value_raises(self, retriever, evidence_counts):
        with pytest.raises(ValueError, match="experimental"):
            retriever.get_phage_host_metadata(host_evidence=["experimental"], limit=1)


# ---------------------------------------------------------------------------
# (Phage_ID, Source_DB) is the key
# ---------------------------------------------------------------------------

class TestCompositeKey:
    def test_phage_records_are_unique_on_the_composite_key(self, conn):
        dupes = conn.execute("""
            SELECT COUNT(*) FROM (
                SELECT Phage_ID, Source_DB FROM fact_phages GROUP BY 1, 2 HAVING COUNT(*) > 1
            )
        """).fetchone()[0]
        assert dupes == 0

    def test_every_association_joins_exactly_one_phage(self, conn):
        if "Source_DB" not in _columns(conn, "phage_host_associations"):
            _missing("phage_host_associations has no Source_DB (database built before 0.8.0)")
        n_assoc, n_joined, n_orphans = conn.execute("""
            SELECT
                (SELECT COUNT(*) FROM phage_host_associations),
                (SELECT COUNT(*) FROM phage_host_associations pha
                   JOIN fact_phages p ON p.Phage_ID = pha.Phage_ID AND p.Source_DB = pha.Source_DB),
                (SELECT COUNT(*) FROM phage_host_associations pha
                   LEFT JOIN fact_phages p ON p.Phage_ID = pha.Phage_ID AND p.Source_DB = pha.Source_DB
                   WHERE p.Phage_ID IS NULL)
        """).fetchone()
        assert n_assoc > 0
        assert n_orphans == 0
        assert n_joined == n_assoc

    def test_metadata_query_returns_one_row_per_association(self, conn, retriever):
        n_assoc = conn.execute("SELECT COUNT(*) FROM phage_host_associations").fetchone()[0]
        if n_assoc > 200_000:
            pytest.skip("full-size build: counted in SQL above instead")
        df = retriever.get_phage_host_metadata(limit=n_assoc + 10)
        assert len(df) == n_assoc


# ---------------------------------------------------------------------------
# Negatives and streaming on real data
# ---------------------------------------------------------------------------

class TestNegativesAndBatches:
    def test_seeded_negatives_are_reproducible(self, retriever, positives):
        from pbi import NegativeExampleGenerator

        a = NegativeExampleGenerator(retriever, seed=7).generate_random_negatives(positives, ratio=1.0)
        b = NegativeExampleGenerator(retriever, seed=7).generate_random_negatives(positives, ratio=1.0)
        assert len(a) > 0
        key = ["Phage_ID", "Host_ID"]
        assert a[key].reset_index(drop=True).equals(b[key].reset_index(drop=True))

    def test_negatives_never_repeat_a_recorded_pair(self, retriever, conn, positives):
        from pbi import NegativeExampleGenerator

        negatives = NegativeExampleGenerator(retriever, seed=11).generate_random_negatives(positives, ratio=2.0)
        recorded = set(conn.execute(
            "SELECT DISTINCT Phage_ID, Host_ID FROM phage_host_associations"
        ).fetchall())
        emitted = set(zip(negatives["Phage_ID"], negatives["Host_ID"]))
        assert not emitted & recorded

    def test_iterator_batches_have_the_requested_size(self, retriever, positives):
        batches = []
        for batch in retriever.get_phage_host_pairs_iterator(batch_size=7):
            batches.append(len(batch))
            if len(batches) == 3:
                break
        # A batch can be short when pairs lack a sequence; it can never be
        # longer (it once asked DuckDB for batch_size * 2048 rows).
        assert sum(batches) > 0, "the iterator yielded nothing"
        assert max(batches) <= 7
