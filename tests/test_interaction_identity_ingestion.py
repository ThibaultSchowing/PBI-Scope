"""Ingestion gives every observation an identity, and keeps it re-derivable.

An interaction used to be addressed by the pair it concerned, so two tests of one
pair — two assays, two model systems, two timepoints — were indistinguishable and
one of them was silently deduplicated away. These tests pin the identity, the
columns it is computed from, the migration onto an existing database, and the
re-keying of ``private_entity_attributes``.

The load-bearing property is **re-derivability**: an id a reader cannot recompute
from the stored row is not an identifier, it is a number. Several tests below
recompute it from what the database holds rather than from the CSV.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd
import pytest

from pbi.interaction_id import compute_interaction_id
from pbi.private_data import (
    IDENTITY_COLUMNS,
    OBSERVATION_COLUMNS,
    RECOGNIZED_COLUMNS,
    ingest_private_sources_into_db,
    validate_private_source,
)

FACT_PHAGES_DDL = """
    CREATE TABLE fact_phages (
        Phage_ID VARCHAR, Source_DB VARCHAR, Length BIGINT, GC_content DOUBLE,
        Taxonomy VARCHAR, Completeness VARCHAR, Host VARCHAR, Lifestyle VARCHAR,
        Cluster VARCHAR, Subcluster VARCHAR, Phage_Source VARCHAR, source_type VARCHAR
    )
"""

# The six columns ``private_interactions`` had before 0.10.0, in their original
# order. Used to build a database that predates the identity.
LEGACY_INTERACTIONS_DDL = """
    CREATE TABLE private_interactions (
        Phage_ID VARCHAR,
        Host_ID VARCHAR,
        Host_name VARCHAR,
        interaction VARCHAR,
        Source_DB VARCHAR,
        source_type VARCHAR
    )
"""


def write_source(root: Path, source_db: str, rows: list[dict]) -> Path:
    """Write a valid private source directory from a list of CSV rows."""
    source = root / source_db
    (source / "hosts").mkdir(parents=True)
    frame = pd.DataFrame(rows)
    frame["Source_DB"] = source_db
    frame.to_csv(source / "metadata.csv", index=False)

    with open(source / "phage.fasta", "w") as handle:
        for phage_id in sorted(set(frame["Phage_ID"])):
            handle.write(f">{phage_id} test phage\nACGTACGTAC\n")
    for host_id in sorted(set(frame["Host_ID"])):
        with open(source / "hosts" / f"{host_id}.fna", "w") as handle:
            handle.write(f">{host_id} test host\nACGTACGTACGTACGT\n")
    return source


def fresh_db(tmp_path: Path, name: str = "db.duckdb") -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(str(tmp_path / name))
    conn.execute(FACT_PHAGES_DDL)
    return conn


def ingest(conn, source: Path) -> dict:
    result = ingest_private_sources_into_db(conn, [str(source)])
    assert result["skipped"] == [], result["skipped"]
    return result


def stored(conn, columns: str = "*") -> list[dict]:
    """Return ``private_interactions`` as dicts keyed on the real column names."""
    cursor = conn.execute(f"SELECT {columns} FROM private_interactions ORDER BY Phage_ID, Host_ID")
    names = [description[0] for description in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def recompute(row: dict) -> str:
    """Recompute a stored row's identity from its other columns.

    ⚠️ ``Interaction_ID`` has to be removed first. ``compute_interaction_id``
    honours a non-empty one as a user-supplied override and returns it
    unchanged, so passing a stored row straight back in asserts nothing at all -
    which is how the first version of these tests passed every mutation.
    """
    return compute_interaction_id({key: value for key, value in row.items() if key != "Interaction_ID"})


MINIMAL_ROW = {
    "Phage_ID": "P1",
    "Host_ID": "H1",
    "Host_name": "Escherichia coli",
    "interaction": "infection",
}


class TestTheFiveColumnSourceIsUnaffected:
    """The minimal source must behave exactly as it did before identities existed."""

    def test_one_row_in_one_row_out(self, tmp_path):
        source = write_source(tmp_path / "private", "LabSet", [dict(MINIMAL_ROW)])
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        rows = stored(conn)
        assert len(rows) == 1
        assert (rows[0]["Phage_ID"], rows[0]["Host_ID"]) == ("P1", "H1")
        conn.close()

    def test_the_identity_is_a_function_of_the_stored_row(self, tmp_path):
        """Recomputed from the database, not from the CSV.

        That is the property which makes the id usable by anything storing a
        reference to it. For the minimal row it holds trivially - every key
        column beyond the five is empty - so the test that earns the claim for
        a populated row is
        :meth:`TestEveryKeyColumnIsStored.test_the_identity_survives_a_round_trip`.
        """
        source = write_source(tmp_path / "private", "LabSet", [dict(MINIMAL_ROW)])
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        row = stored(conn)[0]
        assert row["Interaction_ID"] == recompute(row)
        conn.close()

    def test_the_entity_sources_default_to_the_observations_own_source(self, tmp_path):
        source = write_source(tmp_path / "private", "LabSet", [dict(MINIMAL_ROW)])
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        row = stored(conn)[0]
        assert row["Phage_Source_DB"] == "LabSet"
        assert row["Host_Source_DB"] == "LabSet"
        conn.close()

    def test_absent_observation_columns_are_null(self, tmp_path):
        source = write_source(tmp_path / "private", "LabSet", [dict(MINIMAL_ROW)])
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        row = stored(conn)[0]
        for column in OBSERVATION_COLUMNS:
            assert row[column] is None, column
        conn.close()


class TestTwoObservationsOfOnePair:
    def test_two_assays_are_two_rows(self, tmp_path):
        """MUTATION: deduplicate on the pair again and one of these is lost.

        This is the defect the identity exists to fix: both rows describe the
        same pair, and before 0.10.0 ``drop_duplicates`` on
        ``(Phage_ID, Host_ID, Source_DB)`` kept whichever came first.
        """
        source = write_source(
            tmp_path / "private",
            "LabSet",
            [
                dict(MINIMAL_ROW, assay="plaque_assay"),
                dict(MINIMAL_ROW, assay="time_kill"),
            ],
        )
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        rows = stored(conn)
        assert len(rows) == 2
        assert sorted(row["assay"] for row in rows) == ["plaque_assay", "time_kill"]
        assert len({row["Interaction_ID"] for row in rows}) == 2
        conn.close()

    def test_a_dish_and_a_rat_are_two_results(self, tmp_path):
        source = write_source(
            tmp_path / "private",
            "LabSet",
            [
                dict(MINIMAL_ROW, model_system="in_vitro"),
                dict(MINIMAL_ROW, model_system="rat"),
            ],
        )
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        rows = stored(conn)
        assert len(rows) == 2
        assert {row["model_system"] for row in rows} == {"in_vitro", "rat"}
        conn.close()

    def test_two_labels_for_one_pair_both_survive(self, tmp_path):
        """The association table's own comment assumed this and it could not happen.

        ``interaction`` was not in the old deduplication subset, so a pair
        recorded once as infecting and once as not lost one of the two rows
        before anything could read them.
        """
        source = write_source(
            tmp_path / "private",
            "LabSet",
            [
                dict(MINIMAL_ROW, interaction="infection"),
                dict(MINIMAL_ROW, interaction="no_infection"),
            ],
        )
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        rows = stored(conn)
        assert sorted(row["interaction"] for row in rows) == ["infection", "no_infection"]
        conn.close()

    def test_indistinguishable_rows_are_deduplicated_with_a_warning(self, tmp_path):
        source = write_source(
            tmp_path / "private", "LabSet", [dict(MINIMAL_ROW), dict(MINIMAL_ROW)]
        )
        validation = validate_private_source(source)
        assert validation.is_valid
        assert any("indistinguishable" in warning for warning in validation.warnings)
        assert any("replicate" in warning for warning in validation.warnings)

        conn = fresh_db(tmp_path)
        ingest(conn, source)
        assert len(stored(conn)) == 1
        conn.close()

    def test_a_replicate_value_separates_them(self, tmp_path):
        source = write_source(
            tmp_path / "private",
            "LabSet",
            [dict(MINIMAL_ROW, replicate="1"), dict(MINIMAL_ROW, replicate="2")],
        )
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        assert len(stored(conn)) == 2
        conn.close()

    def test_a_user_supplied_identity_wins(self, tmp_path):
        source = write_source(
            tmp_path / "private", "LabSet", [dict(MINIMAL_ROW, Interaction_ID="LIMS-00042")]
        )
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        assert stored(conn)[0]["Interaction_ID"] == "LIMS-00042"
        conn.close()


class TestEveryKeyColumnIsStored:
    """A key column the database does not hold makes the identity unverifiable."""

    POPULATED = dict(
        MINIMAL_ROW,
        assay="checkerboard",
        model_system="galleria",
        host_state="biofilm",
        replicate="B",
        MOI="0.1",
        Timepoint_h="24",
    )

    def test_the_identity_survives_a_round_trip(self, tmp_path):
        """MUTATION: leave any one key column out of the insert and this fails.

        Every component of the hash has to come back out of the database, or a
        reader holding the id cannot check that it addresses what they think it
        does. Note that the numeric columns come back as floats where the CSV
        held text, which is the case :func:`pbi.interaction_id._render_number`
        exists for.
        """
        source = write_source(tmp_path / "private", "LabSet", [dict(self.POPULATED)])
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        row = stored(conn)[0]
        assert row["MOI"] == 0.1 and row["Timepoint_h"] == 24.0
        assert row["Interaction_ID"] == recompute(row)
        conn.close()

    def test_every_declared_key_field_is_a_column(self, tmp_path):
        """Guards the other direction: a field added to the key but not the table.

        ``interaction_id`` and ``private_data`` declare the key in two places,
        and the one that matters for storage is this one.
        """
        from pbi.interaction_id import INTERACTION_KEY_FIELDS

        source = write_source(tmp_path / "private", "LabSet", [dict(MINIMAL_ROW)])
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(private_interactions)").fetchall()}
        assert set(INTERACTION_KEY_FIELDS) <= columns, set(INTERACTION_KEY_FIELDS) - columns
        conn.close()


class TestMigratingAnExistingDatabase:
    """A database built before 0.10.0 gains the columns without losing its rows."""

    @pytest.fixture()
    def legacy(self, tmp_path):
        conn = duckdb.connect(str(tmp_path / "legacy.duckdb"))
        conn.execute(FACT_PHAGES_DDL)
        conn.execute(LEGACY_INTERACTIONS_DDL)
        conn.execute(
            """
            INSERT INTO private_interactions
            VALUES ('Old1', 'OldH', 'Escherichia coli', 'infection', 'OldSet', 'private')
            """
        )
        yield conn
        conn.close()

    def test_the_columns_are_added(self, legacy, tmp_path):
        """MUTATION: remove the migration and the insert fails outright."""
        source = write_source(tmp_path / "private", "LabSet", [dict(MINIMAL_ROW)])
        ingest(legacy, source)
        columns = {row[1] for row in legacy.execute("PRAGMA table_info(private_interactions)").fetchall()}
        for column in IDENTITY_COLUMNS + OBSERVATION_COLUMNS:
            assert column in columns, column

    def test_the_pre_existing_row_is_kept_and_has_no_identity(self, legacy, tmp_path):
        """An un-ingested legacy row keeps its data; its identity is simply NULL.

        It is not back-filled here on purpose: the row's source directory may be
        long gone, and inventing an identity for data nobody re-validated would
        be worse than leaving it absent.
        """
        source = write_source(tmp_path / "private", "LabSet", [dict(MINIMAL_ROW)])
        ingest(legacy, source)
        row = legacy.execute(
            "SELECT Phage_ID, Host_name, Interaction_ID FROM private_interactions "
            "WHERE Source_DB = 'OldSet'"
        ).fetchone()
        assert row == ("Old1", "Escherichia coli", None)

    def test_values_land_in_the_right_columns_despite_the_appended_order(self, legacy, tmp_path):
        """MUTATION: make the insert positional again and this fails.

        ``ALTER TABLE ... ADD COLUMN`` appends, so on a migrated table
        ``Interaction_ID`` is the *last* column while on a fresh one it is the
        first. A positional insert would write the identity into ``Phage_ID``
        and shift every field along, with no error anywhere - which is exactly
        why the insert is ``BY NAME``.
        """
        columns = [row[1] for row in legacy.execute("PRAGMA table_info(private_interactions)").fetchall()]
        assert columns[0] == "Phage_ID", "the legacy table must start with Phage_ID for this test to mean anything"

        source = write_source(tmp_path / "private", "LabSet", [dict(MINIMAL_ROW)])
        ingest(legacy, source)
        row = legacy.execute(
            "SELECT Phage_ID, Host_ID, Interaction_ID FROM private_interactions "
            "WHERE Source_DB = 'LabSet'"
        ).fetchone()
        assert row[0] == "P1"
        assert row[1] == "H1"
        assert row[2] and row[2] != "P1"

    def test_the_attribute_table_gains_its_numeric_column(self, legacy, tmp_path):
        source = write_source(tmp_path / "private", "LabSet", [dict(MINIMAL_ROW)])
        ingest(legacy, source)
        columns = {
            row[1]
            for row in legacy.execute("PRAGMA table_info(private_entity_attributes)").fetchall()
        }
        assert "attribute_value_num" in columns


class TestAttributesAreKeyedOnTheInteraction:
    @pytest.fixture()
    def attributed(self, tmp_path):
        source = write_source(
            tmp_path / "private",
            "LabSet",
            [
                dict(MINIMAL_ROW, assay="plaque_assay", sequence_type="ST208", mic_mg_l="4.5"),
                dict(MINIMAL_ROW, assay="time_kill", sequence_type="ST208", mic_mg_l="0.25"),
            ],
        )
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        yield conn
        conn.close()

    def test_entity_id_is_the_interaction_id(self, attributed):
        """MUTATION: restore ``Phage_ID + "|" + Host_ID`` and this fails.

        Both rows are the same pair, so the old key gave them the same
        ``entity_id`` and their two MIC values became indistinguishable
        attributes of one thing.
        """
        ids = {
            row[0]
            for row in attributed.execute(
                "SELECT DISTINCT entity_id FROM private_entity_attributes"
            ).fetchall()
        }
        interactions = {
            row[0]
            for row in attributed.execute(
                "SELECT Interaction_ID FROM private_interactions"
            ).fetchall()
        }
        assert len(ids) == 2
        assert ids == interactions

    def test_each_observation_keeps_its_own_value(self, attributed):
        values = {
            row[0]
            for row in attributed.execute(
                "SELECT attribute_value FROM private_entity_attributes WHERE attribute_key = 'mic_mg_l'"
            ).fetchall()
        }
        assert values == {"4.5", "0.25"}

    def test_a_numeric_attribute_is_typed_and_stored_as_a_number(self, attributed):
        """MUTATION: hard-code ``value_type = 'string'`` again and this fails."""
        rows = attributed.execute(
            "SELECT value_type, attribute_value_num FROM private_entity_attributes "
            "WHERE attribute_key = 'mic_mg_l' ORDER BY attribute_value_num"
        ).fetchall()
        assert rows == [("number", 0.25), ("number", 4.5)]

    def test_a_text_attribute_stays_text_with_no_number(self, attributed):
        rows = attributed.execute(
            "SELECT DISTINCT value_type, attribute_value, attribute_value_num "
            "FROM private_entity_attributes WHERE attribute_key = 'sequence_type'"
        ).fetchall()
        assert rows == [("string", "ST208", None)]

    def test_identity_and_observation_columns_are_not_attributes(self, attributed):
        """They are columns now; sweeping them in as well would store them twice."""
        keys = {
            row[0]
            for row in attributed.execute(
                "SELECT DISTINCT attribute_key FROM private_entity_attributes"
            ).fetchall()
        }
        assert keys == {"sequence_type", "mic_mg_l"}
        assert not keys & set(RECOGNIZED_COLUMNS)


class TestReadingInteractionsBack:
    """``get_private_interactions`` must not re-collapse what the identity separates."""

    @staticmethod
    def _retriever(conn):
        from pbi.metadata_queries import MetadataQueriesMixin

        class _Retriever(MetadataQueriesMixin):
            def __init__(self, connection):
                self.conn = connection
                self._has_host_data = True

        return _Retriever(conn)

    def test_two_observations_of_one_pair_come_back_as_two_rows(self, tmp_path):
        """MUTATION: drop ``Interaction_ID`` from the projection and this fails.

        The query is a ``SELECT DISTINCT``, so without the identity in its
        select list two rows differing only in their assay are identical in
        every selected column and collapse into one - and the caller has no way
        to tell that it was two.
        """
        source = write_source(
            tmp_path / "private",
            "LabSet",
            [
                dict(MINIMAL_ROW, assay="plaque_assay"),
                dict(MINIMAL_ROW, assay="time_kill"),
            ],
        )
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        frame = self._retriever(conn).get_private_interactions()
        assert len(frame) == 2
        assert frame["Interaction_ID"].nunique() == 2
        assert set(frame["Phage_ID"]) == {"P1"}
        conn.close()

    def test_the_column_is_present_and_null_on_an_older_database(self, tmp_path):
        """C3: an optional column degrades rather than raising.

        A caller that indexes ``Interaction_ID`` must not break against a
        database written before the column existed.
        """
        conn = duckdb.connect(str(tmp_path / "legacy.duckdb"))
        conn.execute(LEGACY_INTERACTIONS_DDL)
        conn.execute(
            """
            INSERT INTO private_interactions
            VALUES ('Old1', 'OldH', 'Escherichia coli', 'infection', 'OldSet', 'private')
            """
        )
        frame = self._retriever(conn).get_private_interactions()
        assert len(frame) == 1
        assert "Interaction_ID" in frame.columns
        assert pd.isna(frame.iloc[0]["Interaction_ID"])
        conn.close()

    def test_the_empty_frame_has_the_same_columns(self, tmp_path):
        conn = duckdb.connect(str(tmp_path / "empty.duckdb"))
        frame = self._retriever(conn).get_private_interactions()
        assert frame.empty
        assert "Interaction_ID" in frame.columns
        conn.close()


class TestValidationWarnings:
    def test_a_half_populated_key_column_is_reported(self, tmp_path):
        """MUTATION: drop the ``partially_populated_key_fields`` call and this fails.

        Rows carrying ``model_system`` hash in one identity space and rows
        leaving it empty in another, so a reader sees two sets of interactions
        that should have been comparable - and nothing errors.
        """
        source = write_source(
            tmp_path / "private",
            "LabSet",
            [
                dict(MINIMAL_ROW, Phage_ID="P1", model_system="rat"),
                dict(MINIMAL_ROW, Phage_ID="P2", model_system=""),
            ],
        )
        validation = validate_private_source(source)
        assert validation.is_valid
        assert any("identity spaces" in warning for warning in validation.warnings)
        assert any("model_system" in warning for warning in validation.warnings)

    def test_a_column_absent_everywhere_is_not_reported(self, tmp_path):
        source = write_source(tmp_path / "private", "LabSet", [dict(MINIMAL_ROW)])
        validation = validate_private_source(source)
        assert validation.warnings == []

    def test_a_non_numeric_moi_is_reported_and_still_distinguishes_rows(self, tmp_path):
        """It cannot be stored in a DOUBLE, so say so rather than lose it silently."""
        source = write_source(
            tmp_path / "private",
            "LabSet",
            [dict(MINIMAL_ROW, MOI="0.1"), dict(MINIMAL_ROW, MOI="about ten")],
        )
        validation = validate_private_source(source)
        assert validation.is_valid
        assert any("not numbers" in warning and "MOI" in warning for warning in validation.warnings)

        conn = fresh_db(tmp_path)
        ingest(conn, source)
        rows = stored(conn)
        assert len(rows) == 2, "the unparseable value still identifies its row"
        assert sorted(row["MOI"] is None for row in rows) == [False, True]
        conn.close()

    def test_equal_numbers_typed_differently_are_one_interaction(self, tmp_path):
        """``1``, ``1.0`` and ``" 1 "`` are the same MOI, so the same observation."""
        source = write_source(
            tmp_path / "private",
            "LabSet",
            [dict(MINIMAL_ROW, MOI="1"), dict(MINIMAL_ROW, MOI="1.0"), dict(MINIMAL_ROW, MOI=" 1 ")],
        )
        conn = fresh_db(tmp_path)
        ingest(conn, source)
        assert len(stored(conn)) == 1
        conn.close()

    def test_the_interaction_count_is_reported(self, tmp_path):
        source = write_source(
            tmp_path / "private",
            "LabSet",
            [
                dict(MINIMAL_ROW, assay="plaque_assay"),
                dict(MINIMAL_ROW, assay="time_kill"),
                dict(MINIMAL_ROW, assay="time_kill"),
            ],
        )
        validation = validate_private_source(source)
        assert validation.stats["rows"] == 3
        assert validation.stats["unique_interactions"] == 2
