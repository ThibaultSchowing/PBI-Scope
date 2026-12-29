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


# ---------------------------------------------------------------------------
# Every recorded interaction has a re-derivable identity
# ---------------------------------------------------------------------------

class TestInteractionIdentity:
    """Checks the identity against a database the pipeline actually built.

    The unit tests build their own databases, so they verify the code. These
    verify the *product*: that a real `create_duckdb` run wrote identities, that
    they are unique, and that each one still recomputes from the row it
    addresses. Anything referring to an interaction - curated notes, derived
    features, the conditions and measurements tables - depends on that holding
    on the real build and not only in a fixture.
    """

    @pytest.fixture(scope="class")
    def interactions(self, conn):
        if "private_interactions" not in {
            row[0] for row in conn.execute("SHOW TABLES").fetchall()
        }:
            _missing("no private_interactions table in this build")
        if "Interaction_ID" not in _columns(conn, "private_interactions"):
            _missing("private_interactions has no Interaction_ID (database built before 0.10.0)")
        cursor = conn.execute("SELECT * FROM private_interactions WHERE source_type = 'private'")
        names = [description[0] for description in cursor.description]
        rows = [dict(zip(names, row)) for row in cursor.fetchall()]
        if not rows:
            _missing("no private interactions in this build")
        return rows

    def test_every_private_interaction_is_identified(self, interactions):
        unidentified = [row for row in interactions if not row["Interaction_ID"]]
        assert unidentified == [], f"{len(unidentified)} private rows carry no Interaction_ID"

    def test_identities_are_unique(self, interactions):
        ids = [row["Interaction_ID"] for row in interactions]
        assert len(set(ids)) == len(ids)

    @pytest.fixture(scope="class")
    def conditions_by_interaction(self, conn):
        """Stored conditions, grouped, so an identity can be recomputed."""
        if "private_interaction_conditions" not in {
            row[0] for row in conn.execute("SHOW TABLES").fetchall()
        }:
            return {}
        from pbi.private_data import CONDITION_COLUMNS

        cursor = conn.execute(
            "SELECT * FROM private_interaction_conditions WHERE source_type = 'private'"
        )
        names = [description[0] for description in cursor.description]
        grouped: dict = {}
        for row in cursor.fetchall():
            record = dict(zip(names, row))
            grouped.setdefault(record["Interaction_ID"], []).append(
                {field: record.get(field) for field in CONDITION_COLUMNS}
            )
        return grouped

    def test_each_identity_recomputes_from_its_stored_row(
        self, interactions, conditions_by_interaction
    ):
        """The property the whole design rests on, checked on the real build.

        An id that cannot be recomputed from the row it addresses is a number,
        not an identifier - and nothing downstream could verify that a stored
        reference still points where it did.

        A condition-bearing interaction is recomputed from its stored condition
        rows as well, with the resolved ``Compound_Key`` dropped: that value is
        derived at ingestion and deliberately outside the identity, so a reader
        re-deriving an id must drop it too. If this fails on a build where the
        unit tests pass, the resolution has leaked into the key.
        """
        from pbi.interaction_id import compute_interaction_id
        from pbi.private_data import condition_identity_view

        mismatched = []
        for row in interactions:
            stored_id = row["Interaction_ID"]
            if not stored_id:
                continue
            views = [
                condition_identity_view(condition)
                for condition in conditions_by_interaction.get(stored_id, [])
            ]
            again = compute_interaction_id(
                {key: value for key, value in row.items() if key != "Interaction_ID"},
                conditions=views or None,
            )
            if again != stored_id:
                mismatched.append(stored_id)
        assert mismatched == [], f"{len(mismatched)} identities do not match their row"

    def test_the_key_columns_are_present(self, conn, interactions):
        """A key component the build does not store makes the above impossible."""
        from pbi.interaction_id import INTERACTION_KEY_FIELDS

        columns = _columns(conn, "private_interactions")
        assert set(INTERACTION_KEY_FIELDS) <= columns

    def test_attributes_point_at_an_interaction_that_exists(self, conn, interactions):
        orphans = conn.execute("""
            SELECT COUNT(*) FROM private_entity_attributes a
            WHERE a.entity_type = 'interaction'
              AND NOT EXISTS (
                  SELECT 1 FROM private_interactions i
                  WHERE i.Interaction_ID = a.entity_id
              )
        """).fetchone()[0]
        assert orphans == 0, f"{orphans} attribute rows reference no interaction"

    def test_a_numeric_attribute_is_typed_as_one(self, conn, interactions):
        """`test_private` carries `Year_Isolated`, which is a number."""
        if "attribute_value_num" not in _columns(conn, "private_entity_attributes"):
            _missing("private_entity_attributes has no attribute_value_num (built before 0.10.0)")
        rows = conn.execute("""
            SELECT value_type, attribute_value_num
            FROM private_entity_attributes
            WHERE attribute_key = 'Year_Isolated'
        """).fetchall()
        if not rows:
            _missing("this build's private source has no Year_Isolated column")
        assert {row[0] for row in rows} == {"number"}
        assert all(row[1] is not None for row in rows)


class TestConditionsAndMeasurements:
    """The two 0.10.0 link tables, checked against a database the pipeline built.

    Every assertion here is about referential integrity and about the one rule a
    future change is most likely to break by accident: a condition-bearing
    interaction must not reach ``phage_host_associations``.
    """

    @pytest.fixture(scope="class")
    def tables(self, conn):
        present = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
        for table in ("private_interaction_conditions", "private_interaction_measurements"):
            if table not in present:
                _missing(f"no {table} in this build (database built before 0.10.0)")
        return present

    def test_both_tables_exist_even_with_no_conditions(self, tables):
        """Created unconditionally, so a query or an endpoint can join them
        without first asking whether they exist."""
        assert "private_interaction_conditions" in tables
        assert "private_interaction_measurements" in tables

    def test_every_condition_points_at_an_interaction(self, conn, tables):
        orphans = conn.execute("""
            SELECT COUNT(*) FROM private_interaction_conditions c
            WHERE NOT EXISTS (
                SELECT 1 FROM private_interactions i
                WHERE i.Interaction_ID = c.Interaction_ID
            )
        """).fetchone()[0]
        assert orphans == 0, f"{orphans} condition rows reference no interaction"

    def test_every_measurement_points_at_an_interaction(self, conn, tables):
        orphans = conn.execute("""
            SELECT COUNT(*) FROM private_interaction_measurements m
            WHERE NOT EXISTS (
                SELECT 1 FROM private_interactions i
                WHERE i.Interaction_ID = m.Interaction_ID
            )
        """).fetchone()[0]
        assert orphans == 0, f"{orphans} measurement rows reference no interaction"

    def test_has_condition_agrees_with_the_conditions_table(self, conn, tables):
        """``has_condition`` is stored rather than recomputed, so it can drift.

        It is the column every consumer filters on, and a drift would quietly
        move interactions in or out of ``phage_host_associations``.
        """
        if "has_condition" not in _columns(conn, "private_interactions"):
            _missing("private_interactions has no has_condition (built before 0.10.0)")
        disagreeing = conn.execute("""
            SELECT COUNT(*) FROM private_interactions i
            WHERE i.source_type = 'private'
              AND COALESCE(i.has_condition, FALSE) <> EXISTS (
                  SELECT 1 FROM private_interaction_conditions c
                  WHERE c.Interaction_ID = i.Interaction_ID
              )
        """).fetchone()[0]
        assert disagreeing == 0, f"{disagreeing} interactions disagree with their conditions"

    def test_no_conditioned_pair_reaches_the_association_table(self, conn, tables):
        """The rule with the furthest reach: a pair that clears infection only
        under a perturbation has not been shown to interact on its own."""
        if "has_condition" not in _columns(conn, "private_interactions"):
            _missing("private_interactions has no has_condition (built before 0.10.0)")
        leaked = conn.execute("""
            SELECT COUNT(*) FROM private_phage_host_associations a
            WHERE NOT EXISTS (
                SELECT 1 FROM private_interactions i
                WHERE i.Phage_ID = a.Phage_ID AND i.Host_ID = a.Host_ID
                  AND i.Source_DB = a.Source_DB
                  AND COALESCE(i.has_condition, FALSE) = FALSE
            )
        """).fetchone()[0]
        assert leaked == 0, f"{leaked} association rows come only from conditioned interactions"

    def test_a_resolved_compound_key_names_a_compound_that_exists(self, conn, tables):
        """A dangling key would join to nothing and read as a missing compound
        rather than as a broken reference."""
        dangling = conn.execute("""
            SELECT COUNT(*) FROM private_interaction_conditions c
            WHERE c.Compound_Key IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM dim_compound d WHERE d.Compound_Key = c.Compound_Key
              )
        """).fetchone()[0]
        assert dangling == 0, f"{dangling} conditions name a compound that is not in dim_compound"

    def test_the_shipped_compound_seed_is_loaded(self, conn, tables):
        """Without the seed a laboratory writing a common antibiotic's name gets
        a name key, and name keys do not join across laboratories."""
        seeded = conn.execute(
            "SELECT COUNT(*) FROM dim_compound WHERE Key_Type = 'inchikey'"
        ).fetchone()[0]
        if seeded == 0:
            _missing("this build shipped no compound seed")
        assert seeded >= 40, f"only {seeded} structure-keyed compounds; the seed ships 49"


class TestTheReadersAgainstARealBuild:
    """The four 0.10.0 accessors, run against a database the pipeline built.

    The unit tests cover them against sources they construct themselves. What
    only a real build can check is that they survive the shipped compound seed
    and a public catalogue beside the private rows: every one of them touches
    tables that exist on a build with no private data at all, and must answer
    rather than raise there.
    """

    @pytest.fixture(scope="class")
    def tables(self, conn):
        present = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
        if "private_interaction_conditions" not in present:
            _missing("no conditions table in this build (database built before 0.10.0)")
        return present

    def test_each_reader_answers_on_this_build(self, retriever, tables):
        """Including on a build with no private data, which is the common case.

        An accessor that raised here would break a notebook on every public-only
        build, and that is exactly where most readers will run it.
        """
        from pbi.metadata_queries import MetadataQueriesMixin

        expected = {
            "get_interaction_conditions": MetadataQueriesMixin.CONDITION_RESULT_COLUMNS,
            "get_interaction_measurements": MetadataQueriesMixin.MEASUREMENT_RESULT_COLUMNS,
            "get_interaction_attributes": MetadataQueriesMixin.ATTRIBUTE_RESULT_COLUMNS,
        }
        for method, columns in expected.items():
            frame = getattr(retriever, method)(limit=5)
            assert list(frame.columns) == columns, method
            assert len(frame) <= 5, method

    def test_the_seed_is_readable_and_structure_keyed(self, retriever, tables):
        compounds = retriever.get_compounds(key_type="inchikey", limit=100)
        if compounds.empty:
            _missing("this build shipped no compound seed")
        assert len(compounds) >= 40
        assert compounds["InChIKey"].notna().all()

    def test_a_conditioned_observation_is_only_reachable_through_the_reader(
        self, retriever, conn, tables
    ):
        """The regression this commit repairs, checked on real data.

        A conditioned interaction is absent from ``phage_host_associations`` by
        design, so ``get_private_interactions`` is the only way to it - and it
        must report ``asserts_interaction`` from the interaction itself, never
        by joining to the association table, which holds condition-free rows
        only and therefore defaults a conditioned denial to True.
        """
        conditioned = retriever.get_private_interactions(has_condition=True)
        if conditioned.empty:
            _missing("this build records no conditioned interactions")

        assert conditioned["Interaction_ID"].notna().all()
        identities = set(conditioned["Interaction_ID"])
        stored = conn.execute(
            """
            SELECT Interaction_ID, COALESCE(asserts_interaction, TRUE)
            FROM private_interactions
            WHERE COALESCE(has_condition, FALSE)
            """
        ).fetchall()
        assert {i for i, _ in stored} == identities
        reported = dict(zip(conditioned["Interaction_ID"], conditioned["asserts_interaction"]))
        for identity, flag in stored:
            assert bool(reported[identity]) is bool(flag), identity

    def test_conditions_and_measurements_resolve_to_their_interaction(
        self, retriever, tables
    ):
        """The accessors compose on ``Interaction_ID``, which is the whole point
        of giving an interaction an identity."""
        conditions = retriever.get_interaction_conditions(limit=1)
        if conditions.empty:
            _missing("this build records no conditions")

        identity = conditions["Interaction_ID"].iloc[0]
        assert not retriever.get_interaction_conditions(interaction_id=identity).empty
        assert not retriever.get_private_interactions().query(
            "Interaction_ID == @identity"
        ).empty
