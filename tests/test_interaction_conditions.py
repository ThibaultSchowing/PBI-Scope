"""Conditions and measurements recorded against an interaction.

An interaction used to be one free-text label on a pair, which cannot record a
phage-antibiotic synergy assay: that is a phage, a host, *a compound at a
concentration*, and an outcome. These tests pin the two new tables, the
derivation of ``has_condition``, the resolution of an agent to a compound, the
normalisation of a dose, and the one decision with the furthest reach - that
``phage_host_associations`` is built from condition-free interactions only.

Three properties are load-bearing and each has its own class:

* **Re-derivability survives conditions.** An id computed over a condition must
  still be recomputable from the stored rows, which is why the *resolved*
  ``Compound_Key`` is kept out of the identity (see
  :func:`pbi.private_data.condition_identity_view`).
* **A measurement is not part of the identity.** Two rows that differ only in
  their metric are two measurements of one interaction - a plaque radius and a
  cell length from one assay - and both must be stored.
* **A conditioned pair is not a phage-host interaction.** A pair that clears
  infection only under a perturbation must not reach the association table.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd
import pytest

from pbi.compounds import is_inchikey
from pbi.interaction_id import compute_interaction_id
from pbi.private_data import (
    CONDITION_COLUMNS,
    DESCRIPTIVE_COLUMNS,
    MEASUREMENT_COLUMNS,
    PRIVATE_SOURCE_TABLES,
    RECOGNIZED_COLUMNS,
    condition_identity_view,
    ingest_private_sources_into_db,
    row_condition,
    row_has_condition,
    validate_private_source,
)

FACT_PHAGES_DDL = """
    CREATE TABLE fact_phages (
        Phage_ID VARCHAR, Source_DB VARCHAR, Length BIGINT, GC_content DOUBLE,
        Taxonomy VARCHAR, Completeness VARCHAR, Host VARCHAR, Lifestyle VARCHAR,
        Cluster VARCHAR, Subcluster VARCHAR, Phage_Source VARCHAR, source_type VARCHAR
    )
"""

# ``private_interactions`` as it stood before conditions existed: the identity
# columns of the previous commit, and nothing of this one. Used to check the
# migration.
PRE_CONDITION_INTERACTIONS_DDL = """
    CREATE TABLE private_interactions (
        Interaction_ID VARCHAR, Phage_ID VARCHAR, Host_ID VARCHAR, Host_name VARCHAR,
        interaction VARCHAR, Source_DB VARCHAR, source_type VARCHAR,
        Phage_Source_DB VARCHAR, Host_Source_DB VARCHAR, assay VARCHAR,
        model_system VARCHAR, host_state VARCHAR, replicate VARCHAR,
        MOI DOUBLE, Timepoint_h DOUBLE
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


def frame(conn, table: str) -> pd.DataFrame:
    return conn.execute(f"SELECT * FROM {table}").fetchdf()


#: A control row and a treated row for the same pair, which is the layout the
#: guide recommends: the control is what says the phage infects the host, the
#: treated row says something else.
CONTROL_AND_TREATED = [
    {
        "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "Escherichia coli MG1655",
        "interaction": "infection", "assay": "plaque_assay", "model_system": "in_vitro",
        "Condition_Type": "none", "Agent": "", "Dose_Value": "", "Dose_Unit": "",
        "Metric": "plaque_radius_mm", "Value": "0.62", "Dispersion": "0.19",
        "Dispersion_Type": "SD", "N": "497", "Unit": "mm", "Readout": "plaque",
    },
    {
        "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "Escherichia coli MG1655",
        "interaction": "infection", "assay": "plaque_assay", "model_system": "in_vitro",
        "Condition_Type": "compound", "Agent": "ciprofloxacin", "Dose_Value": "15",
        "Dose_Unit": "ng/mL", "Dose_Qualifier": "sublethal", "Role": "antibiotic",
        "Metric": "plaque_radius_mm", "Value": "0.88", "Dispersion": "0.26",
        "Dispersion_Type": "SD", "N": "414", "Unit": "mm", "Readout": "plaque",
    },
]

MINIMAL_ROW = [
    {
        "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
        "interaction": "infection",
    }
]


class TestTheFiveColumnSourceIsUnaffected:
    """The minimal format must ingest exactly as it did before this commit."""

    def test_no_conditions_and_no_measurements_are_recorded(self, tmp_path):
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", MINIMAL_ROW)
        result = ingest(conn, source)

        assert result["conditions"] == 0
        assert result["measurements"] == 0
        assert frame(conn, "private_interaction_conditions").empty
        assert frame(conn, "private_interaction_measurements").empty

    def test_the_pair_still_reaches_the_association_table(self, tmp_path):
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", MINIMAL_ROW)
        ingest(conn, source)

        associations = frame(conn, "private_phage_host_associations")
        assert list(zip(associations["Phage_ID"], associations["Host_ID"])) == [("P1", "H1")]

    def test_has_condition_is_false_not_null(self, tmp_path):
        """A reader filtering ``WHERE NOT has_condition`` must see these rows.

        Leaving it NULL would make the obvious filter silently drop every row
        written by the minimal format, which is most of them.
        """
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", MINIMAL_ROW)
        ingest(conn, source)

        interactions = frame(conn, "private_interactions")
        assert interactions["has_condition"].tolist() == [False]
        assert interactions["asserts_interaction"].tolist() == [True]

    def test_validation_warns_about_nothing(self, tmp_path):
        source = write_source(tmp_path / "sources", "lab", MINIMAL_ROW)
        validation = validate_private_source(source)
        assert validation.errors == []
        assert validation.warnings == []


class TestWhatCountsAsACondition:
    """``row_condition`` decides whether a row perturbed the bacterium."""

    def test_an_agent_alone_is_a_condition(self):
        assert row_has_condition({"Agent": "ciprofloxacin"})

    def test_an_empty_row_is_not(self):
        assert row_condition({}) is None
        assert row_condition({"Agent": "", "Dose_Value": ""}) is None

    @pytest.mark.parametrize("declared", ["none", "None", "control", "untreated", "-", "no"])
    def test_an_explicit_no_condition_type_overrides_the_other_columns(self, declared):
        """A user writing ``control`` means it, even beside a leftover agent.

        The alternative - inferring from blanks only - makes a reader guess
        whether a blank meant "nothing applied" or "not recorded".
        """
        row = {"Condition_Type": declared, "Agent": "ciprofloxacin", "Dose_Value": "15"}
        assert row_condition(row) is None

    def test_a_dose_without_an_agent_is_still_a_condition(self):
        """Incomplete, but recorded: dropping it would lose the only evidence
        that anything was applied at all."""
        assert row_has_condition({"Dose_Value": "15", "Dose_Unit": "ng/mL"})


class TestConditionsAreStored:
    def test_one_condition_row_per_conditioned_interaction(self, tmp_path):
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        result = ingest(conn, source)

        assert result["conditions"] == 1
        conditions = frame(conn, "private_interaction_conditions")
        assert len(conditions) == 1
        assert conditions["Agent"].tolist() == ["ciprofloxacin"]
        assert conditions["Role"].tolist() == ["antibiotic"]
        assert conditions["Dose_Qualifier"].tolist() == ["sublethal"]

    def test_the_agent_is_resolved_against_the_shipped_seed(self, tmp_path):
        """The reason the seed exists.

        Without the name lookup a laboratory writing ``ciprofloxacin`` would be
        given ``name:ciprofloxacin`` while the seed held its InChIKey, and two
        laboratories doing the same would not join - so the seed would be
        decoration.
        """
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        ingest(conn, source)

        key = frame(conn, "private_interaction_conditions")["Compound_Key"].iloc[0]
        assert is_inchikey(key), key
        name = conn.execute(
            "SELECT Name FROM dim_compound WHERE Compound_Key = ?", [key]
        ).fetchone()[0]
        assert name.lower() == "ciprofloxacin"

    def test_a_compound_condition_is_typed_compound(self, tmp_path):
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        ingest(conn, source)
        assert frame(conn, "private_interaction_conditions")["Condition_Type"].tolist() == [
            "compound"
        ]

    def test_a_genetic_condition_keeps_its_target_and_is_not_called_a_compound(self, tmp_path):
        """A condition may perturb the host genetically as well as chemically.

        A link table called "compounds" would have had nowhere to put this,
        which is why it is named for conditions.
        """
        conn = fresh_db(tmp_path)
        source = write_source(
            tmp_path / "sources",
            "lab",
            [
                {
                    "Phage_ID": "T7", "Host_ID": "LCE75", "Host_name": "Escherichia coli LC-E75",
                    "interaction": "infection", "Condition_Type": "genetic",
                    "Agent": "anhydrotetracycline", "Target": "mreB", "Role": "inducer",
                    "Dose_Value": "30", "Dose_Unit": "ng/mL",
                },
                {
                    "Phage_ID": "T7", "Host_ID": "LCE75", "Host_name": "Escherichia coli LC-E75",
                    "interaction": "infection", "Condition_Type": "none",
                },
            ],
        )
        ingest(conn, source)

        conditions = frame(conn, "private_interaction_conditions")
        assert conditions["Condition_Type"].tolist() == ["genetic"]
        assert conditions["Target"].tolist() == ["mreB"]

    def test_an_unrecognised_agent_is_recorded_rather_than_refused(self, tmp_path):
        """A laboratory's data must not be refused because the antibiotic is
        not in a table we shipped."""
        conn = fresh_db(tmp_path)
        source = write_source(
            tmp_path / "sources",
            "lab",
            [
                {
                    "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
                    "interaction": "infection", "Agent": "compound-XYZ-42",
                    "Dose_Value": "4", "Dose_Unit": "mg/L",
                },
                {
                    "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
                    "interaction": "infection", "Condition_Type": "none",
                },
            ],
        )
        ingest(conn, source)

        key = frame(conn, "private_interaction_conditions")["Compound_Key"].iloc[0]
        assert key == "name:compound-xyz-42"
        assert conn.execute(
            "SELECT COUNT(*) FROM dim_compound WHERE Compound_Key = ?", [key]
        ).fetchone()[0] == 1


class TestDosesAreNormalisedOrLeftAlone:
    def _ingest_dose(self, tmp_path, name, value, unit, extra=None):
        conn = fresh_db(tmp_path)
        row = {
            "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
            "interaction": "infection", "Agent": name,
            "Dose_Value": value, "Dose_Unit": unit,
        }
        row.update(extra or {})
        control = {
            "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
            "interaction": "infection", "Condition_Type": "none",
        }
        source = write_source(tmp_path / "sources", "lab", [row, control])
        ingest(conn, source)
        return frame(conn, "private_interaction_conditions").iloc[0]

    def test_a_mass_per_volume_dose_converts(self, tmp_path):
        row = self._ingest_dose(tmp_path, "ciprofloxacin", "15", "ng/mL")
        assert row["Dose_mg_L"] == pytest.approx(0.015)

    def test_a_molar_dose_converts_through_the_seeded_molecular_weight(self, tmp_path):
        """The reason ``Molecular_Weight`` is in ``dim_compound`` at all."""
        row = self._ingest_dose(tmp_path, "ciprofloxacin", "10", "uM")
        assert row["Dose_mg_L"] is not None
        assert row["Dose_mg_L"] == pytest.approx(10e-6 * 331.3 * 1000, rel=1e-3)

    def test_a_molar_dose_for_an_unknown_compound_is_not_guessed(self, tmp_path):
        """A guessed molecular weight is a wrong dose, and a wrong dose is worse
        than a missing one."""
        row = self._ingest_dose(tmp_path, "compound-XYZ-42", "10", "uM")
        assert pd.isna(row["Dose_mg_L"])
        assert row["Dose_Value"] == 10.0
        assert row["Dose_Unit"] == "uM"

    def test_a_relative_dose_has_no_concentration_and_that_is_correct(self, tmp_path):
        """``1/2 MIC`` is how a sublethal dose is normally stated; the MIC it is
        relative to usually is not reported."""
        row = self._ingest_dose(
            tmp_path, "cephalexin", "", "", extra={"Dose_Qualifier": "1/2 MIC"}
        )
        assert pd.isna(row["Dose_mg_L"])
        assert row["Dose_Qualifier"] == "1/2 MIC"

    def test_the_verbatim_dose_is_always_kept_beside_the_normalised_one(self, tmp_path):
        row = self._ingest_dose(tmp_path, "ciprofloxacin", "15", "ng/mL")
        assert row["Dose_Value"] == 15.0
        assert row["Dose_Unit"] == "ng/mL"


class TestAMeasurementIsNotPartOfTheIdentity:
    """Two readouts of one assay are one interaction and two measurements."""

    TWO_METRICS = [
        {
            "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "Escherichia coli MG1655",
            "interaction": "infection", "assay": "plaque_assay",
            "Condition_Type": "compound", "Agent": "ciprofloxacin",
            "Dose_Value": "15", "Dose_Unit": "ng/mL",
            "Metric": "plaque_radius_mm", "Value": "0.88", "N": "414", "Unit": "mm",
        },
        {
            "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "Escherichia coli MG1655",
            "interaction": "infection", "assay": "plaque_assay",
            "Condition_Type": "compound", "Agent": "ciprofloxacin",
            "Dose_Value": "15", "Dose_Unit": "ng/mL",
            "Metric": "cell_length_um", "Value": "4.11", "N": "2684", "Unit": "um",
        },
    ]

    def test_both_measurements_survive_deduplication(self, tmp_path):
        """⚠️ The regression this guards: ``private_interactions`` is
        deduplicated on ``Interaction_ID``, and building the measurements from
        the deduplicated frame would keep one metric and silently lose the
        other."""
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", self.TWO_METRICS)
        result = ingest(conn, source)

        assert len(frame(conn, "private_interactions")) == 1
        measurements = frame(conn, "private_interaction_measurements")
        assert sorted(measurements["Metric"]) == ["cell_length_um", "plaque_radius_mm"]
        assert result["measurements"] == 2

    def test_both_measurements_point_at_the_one_interaction(self, tmp_path):
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", self.TWO_METRICS)
        ingest(conn, source)

        interaction_id = frame(conn, "private_interactions")["Interaction_ID"].iloc[0]
        measurements = frame(conn, "private_interaction_measurements")
        assert set(measurements["Interaction_ID"]) == {interaction_id}

    def test_one_condition_row_not_two(self, tmp_path):
        """Every condition field is in the identity, so rows sharing an identity
        carry one condition between them."""
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", self.TWO_METRICS)
        ingest(conn, source)
        assert len(frame(conn, "private_interaction_conditions")) == 1

    def test_dispersion_and_n_are_stored_with_their_types(self, tmp_path):
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        ingest(conn, source)

        measurements = frame(conn, "private_interaction_measurements").sort_values("N")
        assert measurements["Dispersion"].tolist() == [0.26, 0.19]
        assert measurements["Dispersion_Type"].tolist() == ["SD", "SD"]
        assert measurements["N"].tolist() == [414, 497]

    def test_a_text_outcome_goes_in_value_text(self, tmp_path):
        """A bare yes/no survival outcome is common in the in vivo literature
        and has no numeric value."""
        conn = fresh_db(tmp_path)
        source = write_source(
            tmp_path / "sources",
            "lab",
            [
                {
                    "Phage_ID": "Sb1", "Host_ID": "AW7", "Host_name": "Staphylococcus aureus AW7",
                    "interaction": "infection", "model_system": "rat", "assay": "time_kill",
                    "Agent": "daptomycin", "Dose_Qualifier": "sub-MIC", "Role": "antibiotic",
                    "effect": "survival", "Metric": "survival", "Value_Text": "no",
                    "Readout": "survival",
                },
                {
                    "Phage_ID": "Sb1", "Host_ID": "AW7", "Host_name": "Staphylococcus aureus AW7",
                    "interaction": "infection", "model_system": "rat", "Condition_Type": "none",
                },
            ],
        )
        ingest(conn, source)

        measurements = frame(conn, "private_interaction_measurements")
        assert measurements["Value_Text"].tolist() == ["no"]
        assert pd.isna(measurements["Value"].iloc[0])


class TestReDerivabilitySurvivesConditions:
    """An id a reader cannot recompute from the stored rows is not an id."""

    def test_every_stored_interaction_recomputes_from_its_own_rows(self, tmp_path):
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        ingest(conn, source)

        interactions = frame(conn, "private_interactions")
        conditions = frame(conn, "private_interaction_conditions")
        assert len(interactions) == 2

        for _, row in interactions.iterrows():
            stored = {
                key: ("" if pd.isna(value) else value)
                for key, value in row.to_dict().items()
            }
            # ⚠️ The id has to be removed first: ``compute_interaction_id``
            # honours a non-empty one as a user-supplied override, so leaving it
            # in makes this assertion vacuous.
            stored_id = stored.pop("Interaction_ID")
            mine = conditions[conditions["Interaction_ID"] == stored_id]
            views = [
                condition_identity_view(
                    {
                        field: ("" if pd.isna(c.get(field)) else c.get(field))
                        for field in CONDITION_COLUMNS
                    }
                )
                for _, c in mine.iterrows()
            ]
            assert compute_interaction_id(stored, conditions=views or None) == stored_id

    def test_the_resolved_compound_key_is_not_in_the_identity(self, tmp_path):
        """Two laboratories, one naming the agent and one also giving its key,
        must get the same id for the same experiment - and extending the seed
        must never reissue an identifier.
        """
        named = {
            "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
            "Source_DB": "lab", "interaction": "infection",
            "Agent": "ciprofloxacin", "Dose_Value": "15", "Dose_Unit": "ng/mL",
        }
        keyed = dict(named, Compound_Key="MYSWGUAQZAJSOK-UHFFFAOYSA-N")

        def identify(row):
            condition = row_condition(row)
            return compute_interaction_id(
                row, conditions=[condition_identity_view(condition)]
            )

        assert identify(named) == identify(keyed)

    def test_a_different_dose_is_a_different_interaction(self, tmp_path):
        """What was done to the bacterium differs, so it is not a replicate."""
        conn = fresh_db(tmp_path)
        rows = [
            {
                "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "Escherichia coli MG1655",
                "interaction": "infection", "Agent": "ciprofloxacin",
                "Dose_Value": dose, "Dose_Unit": "ng/mL",
                "Metric": "plaque_radius_mm", "Value": "0.8",
            }
            for dose in ("15", "30")
        ]
        rows.append(
            {
                "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "Escherichia coli MG1655",
                "interaction": "infection", "Condition_Type": "none",
            }
        )
        source = write_source(tmp_path / "sources", "lab", rows)
        ingest(conn, source)

        assert frame(conn, "private_interactions")["Interaction_ID"].nunique() == 3

    def test_a_condition_free_row_keeps_the_id_it_had_before_this_commit(self, tmp_path):
        """Adding conditions must not reissue the identifiers already stored.

        A row with no condition contributes no condition tokens, so its
        serialised key is byte-identical to the one the previous commit built.
        """
        row = {
            "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
            "Source_DB": "lab", "interaction": "infection",
        }
        assert compute_interaction_id(row, conditions=None) == compute_interaction_id(row)


class TestAConditionedPairIsNotAPhageHostInteraction:
    """The decision with the furthest reach, and the easiest to undo by accident."""

    def test_the_treated_row_does_not_reach_the_association_table(self, tmp_path):
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        ingest(conn, source)

        associations = frame(conn, "private_phage_host_associations")
        assert len(associations) == 1, "the control row carries the pair, the treated one does not"

    def test_a_pair_tested_only_under_a_condition_has_no_association_at_all(self, tmp_path):
        """A pair that clears infection only under a perturbation has not been
        shown to interact on its own; folding it in would hand every consumer a
        positive pair the phage did not earn."""
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", [CONTROL_AND_TREATED[1]])
        ingest(conn, source)

        assert frame(conn, "private_phage_host_associations").empty
        assert len(frame(conn, "private_interactions")) == 1

    def test_validation_warns_when_a_pair_has_no_condition_free_row(self, tmp_path):
        """The consequence is invisible from the file, so it is said out loud."""
        source = write_source(tmp_path / "sources", "lab", [CONTROL_AND_TREATED[1]])
        validation = validate_private_source(source)

        assert validation.errors == []
        assert any(
            "only under a condition" in warning for warning in validation.warnings
        ), validation.warnings

    def test_no_warning_when_the_control_row_is_there(self, tmp_path):
        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        validation = validate_private_source(source)
        assert not any("only under a condition" in w for w in validation.warnings), (
            validation.warnings
        )


class TestNegativeSamplingSeesTheWiderSet:
    """Two sets, deliberately different, which reads like a bug.

    The *positive* set labels a training set and holds condition-free pairs. The
    *exclusion* set keeps pairs out of sampled negatives and holds pairs that
    interact under **any** condition, because a pair known to interact when the
    bacterium is perturbed is a poor negative.
    """

    def _conn_with_a_conditioned_pair(self, tmp_path):
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", [CONTROL_AND_TREATED[1]])
        ingest(conn, source)
        conn.execute(
            """
            CREATE VIEW phage_host_associations AS
            SELECT Phage_ID, Host_ID, Source_DB, interaction
            FROM private_phage_host_associations
            WHERE asserts_interaction
            """
        )
        return conn

    def test_the_pair_is_absent_from_the_positive_set(self, tmp_path):
        conn = self._conn_with_a_conditioned_pair(tmp_path)
        assert conn.execute("SELECT COUNT(*) FROM phage_host_associations").fetchone()[0] == 0

    def test_but_present_in_the_exclusion_set(self, tmp_path):
        from pbi.negative_examples import NegativeExampleGenerator

        conn = self._conn_with_a_conditioned_pair(tmp_path)
        generator = NegativeExampleGenerator.__new__(NegativeExampleGenerator)
        generator.conn = conn
        generator._database_positive_set = None

        assert generator._get_database_positive_set() == {("T5", "MG1655")}

    def test_an_older_database_without_the_column_yields_nothing(self, tmp_path):
        """A database built before 0.10.0 has no ``has_condition``; the lookup
        must degrade rather than raise."""
        from pbi.negative_examples import NegativeExampleGenerator

        conn = duckdb.connect(str(tmp_path / "old.duckdb"))
        conn.execute(PRE_CONDITION_INTERACTIONS_DDL)
        generator = NegativeExampleGenerator.__new__(NegativeExampleGenerator)
        generator.conn = conn

        assert generator._get_conditioned_pairs() == set()

    def test_a_denied_interaction_under_a_condition_is_not_excluded(self, tmp_path):
        """A laboratory-tested non-infection is the best negative there is, and
        a condition does not change that."""
        from pbi.negative_examples import NegativeExampleGenerator

        conn = fresh_db(tmp_path)
        source = write_source(
            tmp_path / "sources",
            "lab",
            [
                {
                    "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
                    "interaction": "no_infection", "Agent": "meropenem",
                    "Dose_Value": "2", "Dose_Unit": "mg/L",
                }
            ],
        )
        ingest(conn, source)
        generator = NegativeExampleGenerator.__new__(NegativeExampleGenerator)
        generator.conn = conn

        assert generator._get_conditioned_pairs() == set()


class TestMigratingAnExistingDatabase:
    def test_the_new_columns_and_tables_are_added(self, tmp_path):
        conn = duckdb.connect(str(tmp_path / "old.duckdb"))
        conn.execute(FACT_PHAGES_DDL)
        conn.execute(PRE_CONDITION_INTERACTIONS_DDL)
        conn.execute(
            "INSERT INTO private_interactions (Interaction_ID, Phage_ID, Host_ID, "
            "Host_name, interaction, Source_DB, source_type) "
            "VALUES ('abc', 'OLD', 'OLDH', 'old host', 'infection', 'older', 'private')"
        )

        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        ingest(conn, source)

        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(private_interactions)").fetchall()
        }
        assert {"effect", "Phage_Titre_PFU_mL", "Cocktail_ID", "has_condition"} <= columns
        assert len(frame(conn, "private_interaction_conditions")) == 1

    def test_rows_from_another_source_are_untouched(self, tmp_path):
        conn = duckdb.connect(str(tmp_path / "old.duckdb"))
        conn.execute(FACT_PHAGES_DDL)
        conn.execute(PRE_CONDITION_INTERACTIONS_DDL)
        conn.execute(
            "INSERT INTO private_interactions (Interaction_ID, Phage_ID, Host_ID, "
            "Host_name, interaction, Source_DB, source_type) "
            "VALUES ('abc', 'OLD', 'OLDH', 'old host', 'infection', 'older', 'private')"
        )

        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        ingest(conn, source)

        kept = conn.execute(
            "SELECT Interaction_ID FROM private_interactions WHERE Source_DB = 'older'"
        ).fetchall()
        assert kept == [("abc",)]

    def test_the_insert_is_by_name_so_a_migrated_order_still_works(self, tmp_path):
        """⚠️ ``ALTER TABLE ... ADD COLUMN`` appends, so a migrated table's
        column order differs from a fresh one's. A positional insert would shift
        every field along without erroring."""
        conn = duckdb.connect(str(tmp_path / "old.duckdb"))
        conn.execute(FACT_PHAGES_DDL)
        conn.execute(PRE_CONDITION_INTERACTIONS_DDL)

        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        ingest(conn, source)

        interactions = frame(conn, "private_interactions")
        assert set(interactions["Phage_ID"]) == {"T5"}
        assert set(interactions["Host_ID"]) == {"MG1655"}
        assert all(len(str(i)) == 24 for i in interactions["Interaction_ID"])


class TestReIngestionReplacesRatherThanAppends:
    def test_conditions_and_measurements_do_not_accumulate(self, tmp_path):
        """Forgetting a table in the cleanup list leaves its rows behind after
        the source that wrote them changes, which no error reports."""
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        ingest(conn, source)
        ingest(conn, source)

        assert len(frame(conn, "private_interaction_conditions")) == 1
        assert len(frame(conn, "private_interaction_measurements")) == 2

    def test_a_vanished_source_leaves_nothing_behind(self, tmp_path):
        conn = fresh_db(tmp_path)
        first = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        ingest(conn, first)
        second = write_source(tmp_path / "sources", "other", MINIMAL_ROW)
        ingest(conn, second)

        # Named here rather than taken from PRIVATE_SOURCE_TABLES on purpose:
        # driving the loop off the list under test means dropping a table from
        # the list also drops it from the check, and the test passes.
        for table in (
            "fact_phages",
            "private_interactions",
            "private_entity_attributes",
            "private_interaction_conditions",
            "private_interaction_measurements",
        ):
            remaining = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE source_type = 'private' "
                "AND Source_DB = 'lab'"
            ).fetchone()[0]
            assert remaining == 0, table


class TestValidationWarnings:
    def test_a_dose_without_a_unit_is_reported(self, tmp_path):
        source = write_source(
            tmp_path / "sources",
            "lab",
            [
                {
                    "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
                    "interaction": "infection", "Agent": "ciprofloxacin",
                    "Dose_Value": "15", "Dose_Unit": "",
                }
            ],
        )
        validation = validate_private_source(source)
        assert any("Dose_Value with no Dose_Unit" in w for w in validation.warnings), (
            validation.warnings
        )

    def test_a_unit_without_a_dose_is_reported(self, tmp_path):
        source = write_source(
            tmp_path / "sources",
            "lab",
            [
                {
                    "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
                    "interaction": "infection", "Agent": "ciprofloxacin",
                    "Dose_Value": "", "Dose_Unit": "mg/L",
                }
            ],
        )
        validation = validate_private_source(source)
        assert any("Dose_Unit with no Dose_Value" in w for w in validation.warnings), (
            validation.warnings
        )

    def test_rows_that_disagree_on_a_descriptive_column_are_reported(self, tmp_path):
        """``effect`` is stored once per interaction and is not in the identity,
        so two rows disagreeing about it lose one value."""
        source = write_source(
            tmp_path / "sources",
            "lab",
            [
                {
                    "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
                    "interaction": "infection", "effect": effect,
                    "Metric": "MIC", "Value": "2",
                }
                for effect in ("lysis", "biofilm_removal")
            ],
        )
        validation = validate_private_source(source)
        assert any("disagree on" in w for w in validation.warnings), validation.warnings

    def test_two_measurements_of_one_interaction_are_not_reported_as_duplicates(self, tmp_path):
        """The designed case must not produce a warning, or every real dataset
        warns and the warning stops being read."""
        source = write_source(
            tmp_path / "sources", "lab", TestAMeasurementIsNotPartOfTheIdentity.TWO_METRICS
        )
        validation = validate_private_source(source)
        assert not any("indistinguishable" in w for w in validation.warnings), (
            validation.warnings
        )

    def test_rows_with_no_measurement_at_all_are_reported_as_duplicates(self, tmp_path):
        source = write_source(
            tmp_path / "sources",
            "lab",
            [
                {
                    "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
                    "interaction": "infection",
                }
            ]
            * 2,
        )
        validation = validate_private_source(source)
        assert any("indistinguishable" in w for w in validation.warnings), validation.warnings

    def test_a_non_numeric_value_is_reported_with_the_text_column_named(self, tmp_path):
        source = write_source(
            tmp_path / "sources",
            "lab",
            [
                {
                    "Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli H1",
                    "interaction": "infection", "Metric": "survival", "Value": "no",
                }
            ],
        )
        validation = validate_private_source(source)
        assert any("Value_Text" in w for w in validation.warnings), validation.warnings

    def test_the_new_columns_are_not_reported_as_extra_attributes(self, tmp_path):
        source = write_source(tmp_path / "sources", "lab", CONTROL_AND_TREATED)
        validation = validate_private_source(source)
        assert validation.extra_columns == []
        assert validation.stats["extra_attributes"] == 0


class TestTheColumnContract:
    def test_every_new_column_is_recognised(self):
        for column in DESCRIPTIVE_COLUMNS + CONDITION_COLUMNS + MEASUREMENT_COLUMNS:
            assert column in RECOGNIZED_COLUMNS, column

    def test_the_cleanup_list_covers_both_new_tables(self):
        assert "private_interaction_conditions" in PRIVATE_SOURCE_TABLES
        assert "private_interaction_measurements" in PRIVATE_SOURCE_TABLES

    def test_condition_identity_view_drops_only_the_resolved_key(self):
        condition = {field: f"v-{field}" for field in CONDITION_COLUMNS}
        view = condition_identity_view(condition)
        assert "Compound_Key" not in view
        assert set(view) == set(CONDITION_COLUMNS) - {"Compound_Key"}
