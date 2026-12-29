"""Reading conditions, measurements, compounds and free-form attributes back.

The ingestion commit wrote four tables; nothing read them. These tests pin the
four accessors that do, and one regression the ingestion commit introduced on
the reader side.

Three properties are load-bearing and each has its own class:

* **A conditioned non-interaction reads as a non-interaction.** Since
  ``phage_host_associations`` holds condition-free interactions only, a reader
  that recovered ``asserts_interaction`` by joining to it reported *every*
  conditioned row as asserting an interaction - so a laboratory-tested
  non-infection under an antibiotic came back as a positive. The flag is read
  from ``private_interactions`` instead, and
  :class:`TestAConditionedDenialIsStillADenial` is what holds that down.
* **An absent table is an empty frame, not an exception.** Each accessor is
  callable on a pre-0.10.0 database and returns its full column list, so a
  notebook written against 0.10.0 does not need a try/except to run against an
  older build.
* **``limit=N`` is the same N rows twice running** (constraint C2). DuckDB
  varies row order between connections, so every accessor passes
  ``default_order=``.

The compound join is a LEFT join on purpose (constraint C6): an agent that
resolved to no molecule must still return its row, and an inner join on a
partially populated dimension looks exactly like a filter working.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd
import pytest

from pbi.metadata_queries import MetadataQueriesMixin

# The ingestion fixtures are reused rather than rebuilt: these tests are about
# what comes back out of a real ingestion, so a hand-written table would test
# the reader against a shape the writer never produces.
from test_interaction_conditions import (  # noqa: E402
    CONTROL_AND_TREATED,
    MINIMAL_ROW,
    fresh_db,
    ingest,
    write_source,
)


def reader(conn: duckdb.DuckDBPyConnection) -> MetadataQueriesMixin:
    """The metadata mixin over a bare connection, as the retriever uses it."""

    class _Retriever(MetadataQueriesMixin):
        def __init__(self, connection):
            self.conn = connection
            self._has_host_data = True

    return _Retriever(conn)


@pytest.fixture
def conditioned(tmp_path):
    """A control row and a ciprofloxacin row for one pair, ingested."""
    conn = fresh_db(tmp_path)
    source = write_source(tmp_path / "sources", "lab_pas", CONTROL_AND_TREATED)
    ingest(conn, source)
    return conn, reader(conn)


# ---------------------------------------------------------------------------
# The regression
# ---------------------------------------------------------------------------


class TestAConditionedDenialIsStillADenial:
    """The defect the ingestion commit opened on the reader side.

    Before conditions, ``asserts_interaction`` lived only on
    ``private_phage_host_associations`` and ``get_private_interactions``
    recovered it by joining there. That table now holds **condition-free**
    interactions only, so a conditioned row matched nothing and
    ``COALESCE(a.asserts_interaction, TRUE)`` answered ``True`` by default.
    """

    @staticmethod
    def _denial_under_an_antibiotic(tmp_path):
        """A pair that infects untreated and is cleared under the antibiotic.

        The two rows must differ in their *label*, not only in their condition:
        with matching labels the old join matched on ``interaction`` and
        happened to return the right answer, which is why this probe is written
        with ``infection`` against ``no_infection``.
        """
        rows = [
            {
                "Phage_ID": "T7", "Host_ID": "TD2158",
                "Host_name": "Escherichia coli TD2158",
                "interaction": "infection",
                "Condition_Type": "none", "Agent": "",
            },
            {
                "Phage_ID": "T7", "Host_ID": "TD2158",
                "Host_name": "Escherichia coli TD2158",
                "interaction": "no_infection",
                "Condition_Type": "compound", "Agent": "ciprofloxacin",
                "Dose_Value": "15", "Dose_Unit": "ng/mL",
            },
        ]
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))
        return conn

    def test_a_conditioned_no_infection_reads_as_false(self, tmp_path):
        """MUTATION: recover the flag by joining to the association table and
        this returns True, serving a tested non-interaction as a positive."""
        conn = self._denial_under_an_antibiotic(tmp_path)
        rows = reader(conn).get_private_interactions()

        by_label = dict(zip(rows["interaction"], rows["asserts_interaction"]))
        assert bool(by_label["no_infection"]) is False
        assert bool(by_label["infection"]) is True

    def test_the_denial_is_reachable_by_filter(self, tmp_path):
        conn = self._denial_under_an_antibiotic(tmp_path)
        denials = reader(conn).get_private_interactions(asserts_interaction=False)

        assert len(denials) == 1
        assert denials["interaction"].iloc[0] == "no_infection"
        assert bool(denials["has_condition"].iloc[0]) is True

    def test_the_denial_is_absent_from_the_association_table(self, tmp_path):
        """The reader is the only way to reach it, which is why it must be right."""
        conn = self._denial_under_an_antibiotic(tmp_path)
        associations = conn.execute(
            "SELECT interaction FROM private_phage_host_associations"
        ).fetchdf()

        assert associations["interaction"].tolist() == ["infection"]


class TestHasConditionIsExposed:
    def test_both_rows_come_back_with_the_flag(self, conditioned):
        _, rdr = conditioned
        rows = rdr.get_private_interactions()

        assert len(rows) == 2
        assert sorted(bool(v) for v in rows["has_condition"]) == [False, True]

    def test_filtering_on_it_separates_them(self, conditioned):
        _, rdr = conditioned

        assert len(rdr.get_private_interactions(has_condition=True)) == 1
        assert len(rdr.get_private_interactions(has_condition=False)) == 1

    def test_the_two_observations_have_distinct_identities(self, conditioned):
        _, rdr = conditioned
        rows = rdr.get_private_interactions()

        assert rows["Interaction_ID"].nunique() == 2


# ---------------------------------------------------------------------------
# Conditions
# ---------------------------------------------------------------------------


class TestReadingConditions:
    def test_only_the_conditioned_interaction_has_one(self, conditioned):
        _, rdr = conditioned
        conditions = rdr.get_interaction_conditions()

        assert len(conditions) == 1
        assert conditions["Agent"].iloc[0] == "ciprofloxacin"
        assert conditions["Condition_Type"].iloc[0] == "compound"

    def test_the_dose_is_returned_both_as_written_and_normalised(self, conditioned):
        _, rdr = conditioned
        row = rdr.get_interaction_conditions().iloc[0]

        assert row["Dose_Value"] == 15.0
        assert row["Dose_Unit"] == "ng/mL"
        assert row["Dose_mg_L"] == pytest.approx(0.015)

    def test_the_molecule_is_joined_in(self, conditioned):
        """MUTATION: drop the ``dim_compound`` join and the name, key and weight
        all go NULL, so a reader holding a dose cannot say what it was of."""
        _, rdr = conditioned
        row = rdr.get_interaction_conditions().iloc[0]

        assert row["Compound_Name"].lower() == "ciprofloxacin"
        assert row["InChIKey"] == "MYSWGUAQZAJSOK-UHFFFAOYSA-N"
        assert row["Molecular_Weight"] == pytest.approx(331.34, abs=0.01)

    def test_filtering_by_the_resolved_key_finds_the_row(self, conditioned):
        """The point of resolving at all: a caller filters on the structure,
        not on whichever spelling the dataset used."""
        _, rdr = conditioned
        found = rdr.get_interaction_conditions(compound="MYSWGUAQZAJSOK-UHFFFAOYSA-N")

        assert len(found) == 1

    def test_filtering_by_agent_is_case_insensitive(self, conditioned):
        _, rdr = conditioned

        assert len(rdr.get_interaction_conditions(agent="CiProFloxacin")) == 1
        assert len(rdr.get_interaction_conditions(agent="cephalexin")) == 0

    def test_filtering_by_condition_type(self, conditioned):
        _, rdr = conditioned

        assert len(rdr.get_interaction_conditions(condition_type="compound")) == 1
        assert len(rdr.get_interaction_conditions(condition_type="genetic")) == 0

    def test_filtering_by_interaction_id(self, conditioned):
        conn, rdr = conditioned
        identity = conn.execute(
            "SELECT Interaction_ID FROM private_interaction_conditions"
        ).fetchone()[0]

        assert len(rdr.get_interaction_conditions(interaction_id=identity)) == 1
        assert len(rdr.get_interaction_conditions(interaction_id="nosuchid")) == 0

    def test_a_named_genetic_agent_resolves_to_a_name_key(self, tmp_path):
        """A perturbation with no molecule still gets a key, by name.

        Worth stating because it is the opposite of what one expects: an
        ``mreB`` depletion is not a compound, but naming it is enough to key it,
        so it joins with another laboratory that spelled it the same way and
        with nothing else. ``Molecular_Weight`` stays empty, which is the signal
        that a dose of it cannot be normalised.
        """
        rows = [
            {
                "Phage_ID": "HK620", "Host_ID": "TD2158",
                "Host_name": "Escherichia coli TD2158", "interaction": "infection",
                "Condition_Type": "genetic", "Agent": "mreB depletion",
                "Target": "mreB", "Role": "inducer",
            }
        ]
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))

        conditions = reader(conn).get_interaction_conditions()
        assert len(conditions) == 1
        assert conditions["Compound_Key"].iloc[0] == "name:mreb-depletion"
        assert conditions["Target"].iloc[0] == "mreB"
        assert pd.isna(conditions["Molecular_Weight"].iloc[0])

    def test_a_condition_with_no_agent_at_all_still_returns_its_row(self, tmp_path):
        """MUTATION: make the compound join inner and this returns nothing.

        This - not a genetic agent - is the row the LEFT join exists for. A
        named agent always resolves to *something*, if only a ``name:`` key, so
        it would survive an inner join; a condition that records a dose without
        naming what it was of has ``Compound_Key`` NULL and is dropped outright.
        An inner join here looks exactly like a filter working (constraint C6).
        """
        rows = [
            {
                "Phage_ID": "T7", "Host_ID": "TD2158",
                "Host_name": "Escherichia coli TD2158", "interaction": "infection",
                "Condition_Type": "physical", "Dose_Value": "42",
                "Dose_Unit": "degC",
            }
        ]
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))

        conditions = reader(conn).get_interaction_conditions()
        assert len(conditions) == 1
        assert conditions["Condition_Type"].iloc[0] == "physical"
        assert conditions["Dose_Value"].iloc[0] == 42.0
        assert pd.isna(conditions["Compound_Key"].iloc[0])
        assert pd.isna(conditions["Compound_Name"].iloc[0])

    def test_the_column_list_is_the_documented_one(self, conditioned):
        _, rdr = conditioned
        assert (
            list(rdr.get_interaction_conditions().columns)
            == MetadataQueriesMixin.CONDITION_RESULT_COLUMNS
        )


# ---------------------------------------------------------------------------
# Measurements
# ---------------------------------------------------------------------------


class TestReadingMeasurements:
    def test_both_observations_have_a_measurement(self, conditioned):
        _, rdr = conditioned
        measurements = rdr.get_interaction_measurements()

        assert len(measurements) == 2
        assert set(measurements["Metric"]) == {"plaque_radius_mm"}
        assert sorted(measurements["Value"]) == [0.62, 0.88]

    def test_dispersion_and_n_come_back_beside_the_value(self, conditioned):
        """A mean without its spread and its N is not a result.

        Published plaque-assay work reports mean +/- SD over hundreds of plaques and
        no synergy metric at all, so these three columns carry the finding.
        """
        _, rdr = conditioned
        rows = rdr.get_interaction_measurements().sort_values("Value")
        control = rows.iloc[0]

        assert control["Dispersion"] == pytest.approx(0.19)
        assert control["Dispersion_Type"] == "SD"
        assert control["N"] == 497

    def test_filtering_by_metric_is_case_insensitive(self, conditioned):
        _, rdr = conditioned

        assert len(rdr.get_interaction_measurements(metric="Plaque_Radius_MM")) == 2
        assert len(rdr.get_interaction_measurements(metric="FICI")) == 0

    def test_summary_only_drops_raw_observations(self, tmp_path):
        """A dataset that ships per-plaque values *and* a mean has both stored.

        Without this flag a caller averaging ``Value`` would mix a summary into
        the population it summarises.
        """
        rows = [
            {
                "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "E. coli MG1655",
                "interaction": "infection", "Metric": "plaque_radius_mm",
                "Value": "0.62", "Dispersion": "0.19", "Dispersion_Type": "SD",
                "N": "2", "Unit": "mm",
            },
            {
                "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "E. coli MG1655",
                "interaction": "infection", "Metric": "plaque_radius_mm",
                "Value": "0.55", "Observation_Index": "1", "Unit": "mm",
            },
            {
                "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "E. coli MG1655",
                "interaction": "infection", "Metric": "plaque_radius_mm",
                "Value": "0.69", "Observation_Index": "2", "Unit": "mm",
            },
        ]
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))
        rdr = reader(conn)

        assert len(rdr.get_interaction_measurements()) == 3
        summaries = rdr.get_interaction_measurements(summary_only=True)
        assert len(summaries) == 1
        assert summaries["N"].iloc[0] == 2

    def test_a_call_comes_back_with_the_thresholds_that_produced_it(self, tmp_path):
        """Published work disagrees on the FICI cutoffs, so a bare call is not
        interpretable. MUTATION: drop either threshold column and this fails."""
        rows = [
            {
                "Phage_ID": "T4", "Host_ID": "MG1655", "Host_name": "E. coli MG1655",
                "interaction": "infection", "Condition_Type": "compound",
                "Agent": "ciprofloxacin", "Dose_Value": "0.5", "Dose_Unit": "mg/L",
                "Metric": "FICI", "Value": "0.37", "Call": "synergy",
                "Threshold_Synergy": "0.5", "Threshold_Antagonism": "4.0",
                "Metric_Definition": "FIC_phage + FIC_antibiotic",
            }
        ]
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))

        row = reader(conn).get_interaction_measurements(call="synergy").iloc[0]
        assert row["Value"] == pytest.approx(0.37)
        assert row["Threshold_Synergy"] == pytest.approx(0.5)
        assert row["Threshold_Antagonism"] == pytest.approx(4.0)
        assert row["Metric_Definition"] == "FIC_phage + FIC_antibiotic"

    def test_the_column_list_is_the_documented_one(self, conditioned):
        _, rdr = conditioned
        assert (
            list(rdr.get_interaction_measurements().columns)
            == MetadataQueriesMixin.MEASUREMENT_RESULT_COLUMNS
        )


# ---------------------------------------------------------------------------
# Compounds
# ---------------------------------------------------------------------------


class TestReadingCompounds:
    def test_the_shipped_seed_is_visible(self, conditioned):
        _, rdr = conditioned
        compounds = rdr.get_compounds()

        assert len(compounds) > 40
        assert set(compounds["Key_Type"]) == {"inchikey"}

    def test_used_only_narrows_to_what_a_dataset_refers_to(self, conditioned):
        """MUTATION: drop the EXISTS clause and this returns the whole seed.

        Without it the answer to "which compounds are in this build" is mostly
        the seed, which is not what a reader is asking.
        """
        _, rdr = conditioned
        used = rdr.get_compounds(used_only=True)

        assert len(used) == 1
        assert used["Compound_Key"].iloc[0] == "MYSWGUAQZAJSOK-UHFFFAOYSA-N"

    def test_filtering_by_name_is_case_insensitive(self, conditioned):
        _, rdr = conditioned

        assert len(rdr.get_compounds(name="CIPROFLOXACIN")) == 1
        assert len(rdr.get_compounds(name="not a molecule")) == 0

    def test_filtering_by_key_type_finds_what_failed_to_resolve(self, tmp_path):
        """``Key_Type = 'name'`` is the quickest way to see what did not resolve,
        and a name key joins only with rows that spelled it the same way."""
        rows = [
            {
                "Phage_ID": "T4", "Host_ID": "MG1655", "Host_name": "E. coli MG1655",
                "interaction": "infection", "Condition_Type": "compound",
                "Agent": "an unlisted experimental compound",
                "Dose_Value": "4", "Dose_Unit": "mg/L",
            }
        ]
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))
        rdr = reader(conn)

        unresolved = rdr.get_compounds(key_type="name")
        assert len(unresolved) == 1
        assert unresolved["Compound_Key"].iloc[0].startswith("name:")
        assert rdr.get_compounds(key_type="name", used_only=True).shape[0] == 1

    def test_a_molar_dose_without_a_weight_has_no_normalised_value(self, tmp_path):
        """MUTATION: default the molecular weight to a constant and this fails.

        Guessing a weight would put a wrong number in ``Dose_mg_L``, which is
        worse than leaving it empty: the caller cannot tell it was guessed.
        """
        rows = [
            {
                "Phage_ID": "T4", "Host_ID": "MG1655", "Host_name": "E. coli MG1655",
                "interaction": "infection", "Condition_Type": "compound",
                "Agent": "an unlisted experimental compound",
                "Dose_Value": "2", "Dose_Unit": "uM",
            }
        ]
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))

        row = reader(conn).get_interaction_conditions().iloc[0]
        assert row["Dose_Value"] == 2.0
        assert row["Dose_Unit"] == "uM"
        assert pd.isna(row["Dose_mg_L"])


# ---------------------------------------------------------------------------
# Free-form attributes
# ---------------------------------------------------------------------------


EXTRA_COLUMN_ROWS = [
    {
        "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "E. coli MG1655",
        "interaction": "infection",
        "adsorbed_phages_per_cell": "3.4",
        "notes": "cells filamented before lysis",
    }
]


class TestReadingFreeFormAttributes:
    """``private_entity_attributes`` was written and never read before 0.10.0."""

    def test_an_unrecognised_column_comes_back(self, tmp_path):
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", EXTRA_COLUMN_ROWS))

        attributes = reader(conn).get_interaction_attributes()
        assert set(attributes["attribute_key"]) == {
            "adsorbed_phages_per_cell",
            "notes",
        }

    def test_a_numeric_value_is_typed_and_usable_as_a_number(self, tmp_path):
        """MUTATION: hard-code ``value_type`` to 'string' as it was before and
        ``numeric_only`` returns nothing, so an MIC cannot be compared."""
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", EXTRA_COLUMN_ROWS))
        rdr = reader(conn)

        numbers = rdr.get_interaction_attributes(numeric_only=True)
        assert len(numbers) == 1
        assert numbers["attribute_key"].iloc[0] == "adsorbed_phages_per_cell"
        assert numbers["attribute_value_num"].iloc[0] == pytest.approx(3.4)
        assert numbers["value_type"].iloc[0] == "number"

    def test_the_text_is_always_kept_verbatim(self, tmp_path):
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", EXTRA_COLUMN_ROWS))

        note = reader(conn).get_interaction_attributes(attribute_key="notes")
        assert note["attribute_value"].iloc[0] == "cells filamented before lysis"
        assert note["value_type"].iloc[0] == "string"
        assert pd.isna(note["attribute_value_num"].iloc[0])

    def test_rows_are_keyed_on_the_interaction(self, tmp_path):
        """Not on ``Phage_ID|Host_ID``: that key could not tell two observations
        of one pair apart, and a pipe in an identifier corrupted it outright."""
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", EXTRA_COLUMN_ROWS))
        rdr = reader(conn)

        identity = rdr.get_private_interactions()["Interaction_ID"].iloc[0]
        assert set(rdr.get_interaction_attributes()["entity_id"]) == {identity}
        assert len(rdr.get_interaction_attributes(interaction_id=identity)) == 2

    def test_two_observations_of_one_pair_keep_their_own_attributes(self, tmp_path):
        """MUTATION: key on the pair and these two collapse into four
        indistinguishable rows against one entity."""
        rows = [
            dict(EXTRA_COLUMN_ROWS[0], Condition_Type="none", Agent=""),
            dict(
                EXTRA_COLUMN_ROWS[0],
                Condition_Type="compound",
                Agent="ciprofloxacin",
                Dose_Value="15",
                Dose_Unit="ng/mL",
                adsorbed_phages_per_cell="7.1",
            ),
        ]
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))
        rdr = reader(conn)

        adsorbed = rdr.get_interaction_attributes(
            attribute_key="adsorbed_phages_per_cell"
        )
        assert len(adsorbed) == 2
        assert adsorbed["entity_id"].nunique() == 2
        assert sorted(adsorbed["attribute_value_num"]) == [
            pytest.approx(3.4),
            pytest.approx(7.1),
        ]

    def test_the_column_list_is_the_documented_one(self, tmp_path):
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", EXTRA_COLUMN_ROWS))

        assert (
            list(reader(conn).get_interaction_attributes().columns)
            == MetadataQueriesMixin.ATTRIBUTE_RESULT_COLUMNS
        )

    def test_an_attribute_of_something_other_than_an_interaction_is_not_returned(
        self, tmp_path
    ):
        """MUTATION: drop the ``entity_type`` filter and the phage row comes back.

        Every row written today is an interaction's, so this passes either way on
        current data - which is exactly why it is worth pinning now. The table is
        generic on purpose, and the first commit to store a phage-level attribute
        would otherwise make this accessor answer with it, labelled as an
        interaction's, with nothing raising.
        """
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", EXTRA_COLUMN_ROWS))
        conn.execute(
            """
            INSERT INTO private_entity_attributes BY NAME
            SELECT 'lab_pas' AS Source_DB, 'private' AS source_type,
                   'phage' AS entity_type, 'T5' AS entity_id,
                   'plaque_morphology' AS attribute_key, 'clear' AS attribute_value,
                   'string' AS value_type, NULL::DOUBLE AS attribute_value_num
            """
        )

        attributes = reader(conn).get_interaction_attributes()
        assert set(attributes["entity_type"]) == {"interaction"}
        assert "plaque_morphology" not in set(attributes["attribute_key"])


# ---------------------------------------------------------------------------
# Constraints C2 and C6, and older databases
# ---------------------------------------------------------------------------


class TestAnOlderDatabaseIsNotAnException:
    """Constraint: a caller written against 0.10.0 runs on a 0.9.0 build.

    Returning an empty frame *with the full column list* is what lets a
    notebook do ``df[df.Metric == 'FICI']`` without first checking a version.
    """

    @staticmethod
    def _bare(tmp_path):
        conn = duckdb.connect(str(tmp_path / "old.duckdb"))
        conn.execute("CREATE TABLE fact_phages (Phage_ID VARCHAR, Source_DB VARCHAR)")
        return reader(conn)

    def test_conditions_are_empty_with_their_columns(self, tmp_path):
        frame = self._bare(tmp_path).get_interaction_conditions()
        assert frame.empty
        assert list(frame.columns) == MetadataQueriesMixin.CONDITION_RESULT_COLUMNS

    def test_measurements_are_empty_with_their_columns(self, tmp_path):
        frame = self._bare(tmp_path).get_interaction_measurements()
        assert frame.empty
        assert list(frame.columns) == MetadataQueriesMixin.MEASUREMENT_RESULT_COLUMNS

    def test_attributes_are_empty_with_their_columns(self, tmp_path):
        frame = self._bare(tmp_path).get_interaction_attributes()
        assert frame.empty
        assert list(frame.columns) == MetadataQueriesMixin.ATTRIBUTE_RESULT_COLUMNS

    def test_compounds_are_empty(self, tmp_path):
        """The one accessor whose empty frame has no columns, because
        ``dim_compound`` is returned with ``SELECT *``; documented as such."""
        assert self._bare(tmp_path).get_compounds().empty

    def test_used_only_without_a_conditions_table_keeps_the_columns(self, tmp_path):
        """A build with the seed loaded but nothing using it yet."""
        conn = duckdb.connect(str(tmp_path / "seedonly.duckdb"))
        conn.execute(
            "CREATE TABLE dim_compound (Compound_Key VARCHAR, Name VARCHAR, Key_Type VARCHAR)"
        )
        conn.execute("INSERT INTO dim_compound VALUES ('K', 'ciprofloxacin', 'inchikey')")

        frame = reader(conn).get_compounds(used_only=True)
        assert frame.empty
        assert list(frame.columns) == ["Compound_Key", "Name", "Key_Type"]

    def test_interactions_without_the_flag_default_to_asserting(self, tmp_path):
        """The oldest shape: no flag anywhere, so every row was an assertion."""
        conn = duckdb.connect(str(tmp_path / "ancient.duckdb"))
        conn.execute(
            """
            CREATE TABLE private_interactions (
                Phage_ID VARCHAR, Host_ID VARCHAR, Host_name VARCHAR,
                interaction VARCHAR, Source_DB VARCHAR
            )
            """
        )
        conn.execute(
            "INSERT INTO private_interactions VALUES ('P1','H1','H one','infection','lab')"
        )

        rows = reader(conn).get_private_interactions()
        assert bool(rows["asserts_interaction"].iloc[0]) is True
        assert bool(rows["has_condition"].iloc[0]) is False
        assert pd.isna(rows["Interaction_ID"].iloc[0])


class TestRowOrderIsStable:
    """Constraint C2: ``limit=N`` must be the same N rows twice running.

    Measured on the December build, the same unordered ``LIMIT 4`` returned
    three different sets of phages in three runs - different records, not the
    same four reordered - so this is not hypothetical.
    """

    @staticmethod
    def _many(tmp_path):
        rows = []
        for index in range(1, 13):
            rows.append(
                {
                    "Phage_ID": f"P{index:02d}", "Host_ID": f"H{index:02d}",
                    "Host_name": f"Host {index}", "interaction": "infection",
                    "Condition_Type": "compound", "Agent": "ciprofloxacin",
                    "Dose_Value": str(index), "Dose_Unit": "mg/L",
                    "Metric": "plaque_radius_mm", "Value": str(index / 10),
                    "Unit": "mm", "extra_note": f"note {index}",
                }
            )
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))
        return reader(conn)

    READERS = [
        "get_private_interactions",
        "get_interaction_conditions",
        "get_interaction_measurements",
        "get_interaction_attributes",
        "get_compounds",
    ]

    @pytest.mark.parametrize("method", READERS)
    def test_the_same_limit_returns_the_same_rows(self, tmp_path, method):
        rdr = self._many(tmp_path)
        first = getattr(rdr, method)(limit=5)
        second = getattr(rdr, method)(limit=5)

        assert len(first) == 5
        pd.testing.assert_frame_equal(first, second)

    @pytest.mark.parametrize("method", READERS)
    def test_every_reader_asks_for_an_order(self, tmp_path, method):
        """MUTATION: drop ``default_order=`` from an accessor and this fails.

        The equality test above does **not** catch that: over a dozen rows in
        one connection DuckDB happens to be stable, so an unordered query passes
        it. What the order protects against only appears at scale - measured on
        the December build, the same unordered ``LIMIT 4`` returned three
        different *sets* of phages in three runs. So the enforceable property is
        that the query carries an ``ORDER BY`` at all, and that is what this
        asserts, by reading the SQL the accessor sends.
        """
        rdr = self._many(tmp_path)
        seen: list[str] = []

        class _Spy:
            """A connection proxy: DuckDB's own ``execute`` is read-only."""

            def __init__(self, connection):
                self._connection = connection

            def execute(self, sql, *args, **kwargs):
                seen.append(sql)
                return self._connection.execute(sql, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self._connection, name)

        getattr(reader(_Spy(rdr.conn)), method)(limit=5)

        # The last statement is the accessor's own; earlier ones are the
        # ``table_exists`` / ``column_exists`` probes it makes first.
        assert seen, "the accessor sent no query"
        assert "ORDER BY" in seen[-1].upper(), seen[-1]

    def test_a_callers_own_order_still_wins(self, tmp_path):
        """The default is a default, not a policy: an explicit ``ORDER BY`` in a
        ``where_clause`` must override it."""
        rdr = self._many(tmp_path)
        descending = rdr.get_interaction_conditions(
            where_clause="ORDER BY Dose_Value DESC", limit=3
        )

        assert descending["Dose_Value"].tolist() == [12.0, 11.0, 10.0]
