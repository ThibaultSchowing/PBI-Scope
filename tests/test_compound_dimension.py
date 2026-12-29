"""``dim_compound``: a shared dimension, seeded from a citable source.

Two rules carry the design, and both are about *not* overwriting things:

- a seed row never replaces a row that is already there, so a user's correction
  survives the next ingestion;
- an existing compound is enriched field by field, never renamed, so a second
  dataset mentioning the same molecule adds what it knows without asserting its
  own spelling over the first one's.

The tests marked MUTATION in their docstrings have been run against the mutation
they name and observed to fail.
"""

from __future__ import annotations

import csv
from pathlib import Path

import duckdb
import pytest

from pbi.compounds import CompoundKeyError, joins_across_sources
from pbi.private_data import (
    COMPOUND_COLUMNS,
    default_compound_seed_path,
    ensure_compound_dimension,
    resolve_compound,
)

CIPROFLOXACIN = "MYSWGUAQZAJSOK-UHFFFAOYSA-N"
CEPHALEXIN = "ZAIPMKNFIOOWCQ-UEKVPHQBSA-N"


def write_seed(path: Path, rows: list[dict]) -> Path:
    """Write a seed TSV shaped like the vendored one."""
    fieldnames = [
        "Compound_Key", "Key_Type", "Name", "InChIKey", "InChI", "SMILES",
        "Molecular_Weight", "PubChem_CID", "Class_Source", "Retrieved_At", "Query_Name",
    ]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, delimiter="\t")
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name, "") for name in fieldnames})
    return path


@pytest.fixture(scope="module")
def vendored():
    """The seed table as it actually ships, read as data."""
    path = default_compound_seed_path()
    if path is None:
        pytest.skip("no vendored seed table in this checkout")
    with open(path, encoding="utf-8") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


@pytest.fixture()
def conn():
    connection = duckdb.connect(":memory:")
    yield connection
    connection.close()


@pytest.fixture()
def seeded(conn, tmp_path):
    seed = write_seed(
        tmp_path / "seed.tsv",
        [
            {
                "Compound_Key": CIPROFLOXACIN, "Key_Type": "inchikey",
                "Name": "ciprofloxacin", "InChIKey": CIPROFLOXACIN,
                "Molecular_Weight": "331.3", "PubChem_CID": "2764",
                "Class_Source": "PubChem", "Retrieved_At": "2026-12-29",
            },
            {
                "Compound_Key": CEPHALEXIN, "Key_Type": "inchikey",
                "Name": "cephalexin", "InChIKey": CEPHALEXIN,
                "Molecular_Weight": "347.4", "PubChem_CID": "27447",
                "Class_Source": "PubChem", "Retrieved_At": "2026-12-29",
            },
        ],
    )
    stats = ensure_compound_dimension(conn, seed)
    return conn, seed, stats


class TestSeeding:
    def test_the_table_is_created_and_loaded(self, seeded):
        conn, _, stats = seeded
        assert stats == {"seeded": 2, "existing": 0}
        rows = conn.execute("SELECT Compound_Key, Name, Molecular_Weight FROM dim_compound ORDER BY Name").fetchall()
        assert rows == [
            (CEPHALEXIN, "cephalexin", 347.4),
            (CIPROFLOXACIN, "ciprofloxacin", 331.3),
        ]

    def test_the_molecular_weight_is_a_number_not_a_string(self, seeded):
        """It is what makes a molar dose convertible, so it has to be arithmetic."""
        conn, _, _ = seeded
        value = conn.execute(
            "SELECT Molecular_Weight * 2 FROM dim_compound WHERE Compound_Key = ?",
            [CIPROFLOXACIN],
        ).fetchone()[0]
        assert value == pytest.approx(662.6)

    def test_seeding_twice_inserts_nothing_the_second_time(self, seeded):
        conn, seed, _ = seeded
        again = ensure_compound_dimension(conn, seed)
        assert again == {"seeded": 0, "existing": 2}
        assert conn.execute("SELECT COUNT(*) FROM dim_compound").fetchone()[0] == 2

    def test_a_users_correction_is_not_reverted_by_the_seed(self, seeded):
        """MUTATION: make the seed load an upsert and this fails.

        The seed is a convenience, not an authority. Someone who corrects a
        compound by hand — a mixture whose key names only one component, say —
        must not have the next ingestion quietly restore PubChem's version of it.
        """
        conn, seed, _ = seeded
        conn.execute(
            "UPDATE dim_compound SET Name = ?, Compound_Class = ? WHERE Compound_Key = ?",
            ["ciprofloxacin (corrected)", "fluoroquinolone", CIPROFLOXACIN],
        )
        ensure_compound_dimension(conn, seed)
        name, klass = conn.execute(
            "SELECT Name, Compound_Class FROM dim_compound WHERE Compound_Key = ?",
            [CIPROFLOXACIN],
        ).fetchone()
        assert name == "ciprofloxacin (corrected)"
        assert klass == "fluoroquinolone"

    def test_a_missing_seed_is_not_an_error(self, conn, tmp_path):
        """An installed wheel ships no `workflow/` directory, so this is normal."""
        stats = ensure_compound_dimension(conn, tmp_path / "nothing-here.tsv")
        assert stats == {"seeded": 0, "existing": 0}
        assert conn.execute("SELECT COUNT(*) FROM dim_compound").fetchone()[0] == 0

    def test_the_class_columns_are_deliberately_empty(self, seeded):
        """Chemical databases disagree about class, so the seed asserts none.

        PubChem places valclavam among the beta-lactams where ChEBI calls it a
        peptide. A single-source class would be an assertion, not a fact.
        """
        conn, _, _ = seeded
        rows = conn.execute(
            "SELECT Compound_Class, Mechanism_Group FROM dim_compound"
        ).fetchall()
        assert set(rows) == {(None, None)}


class TestTheVendoredSeed:
    """The table that actually ships, checked as data rather than as code."""

    def test_every_row_is_keyed_by_structure(self, vendored):
        assert vendored, "the vendored seed is empty"
        assert {row["Key_Type"] for row in vendored} == {"inchikey"}
        assert all(joins_across_sources(row["Compound_Key"]) for row in vendored)

    def test_every_key_is_the_rows_own_inchikey(self, vendored):
        mismatched = [row["Name"] for row in vendored if row["Compound_Key"] != row["InChIKey"]]
        assert mismatched == []

    def test_no_compound_appears_twice(self, vendored):
        keys = [row["Compound_Key"] for row in vendored]
        assert len(set(keys)) == len(keys)

    def test_every_value_is_attributable_to_a_request(self, vendored):
        """Decision 6: the seed comes from cited sources, not from memory.

        An InChIKey recalled rather than retrieved is plausible and wrong, and a
        wrong one joins confidently to the wrong molecule. Each row therefore
        carries the record it came from and the date it was fetched.
        """
        for row in vendored:
            assert row["Class_Source"] == "PubChem", row["Name"]
            assert row["PubChem_CID"].isdigit(), row["Name"]
            assert row["Retrieved_At"], row["Name"]
            assert row["Query_Name"], row["Name"]

    def test_the_molecular_weights_are_plausible(self, vendored):
        """A molar dose is converted through this number, so a wrong one is a wrong dose."""
        for row in vendored:
            weight = float(row["Molecular_Weight"])
            assert 100.0 < weight < 2000.0, f"{row['Name']}: {weight}"

    def test_the_compounds_the_release_was_designed_against_are_present(self, vendored):
        """Ciprofloxacin and cephalexin drive the filamentation dataset.

        If they were name-keyed, the worked example would demonstrate the
        fallback rather than the thing it is meant to show.
        """
        by_key = {row["Compound_Key"]: row for row in vendored}
        assert CIPROFLOXACIN in by_key and by_key[CIPROFLOXACIN]["Name"] == "ciprofloxacin"
        assert CEPHALEXIN in by_key and by_key[CEPHALEXIN]["Name"] == "cephalexin"


class TestResolving:
    def test_a_known_compound_resolves_without_inserting(self, seeded):
        conn, _, _ = seeded
        key = resolve_compound(conn, name="ciprofloxacin", inchikey=CIPROFLOXACIN)
        assert key == CIPROFLOXACIN
        assert conn.execute("SELECT COUNT(*) FROM dim_compound").fetchone()[0] == 2

    def test_an_unknown_compound_is_created_rather_than_refused(self, seeded):
        """A laboratory's data must not be refused because of its antibiotic."""
        conn, _, _ = seeded
        key = resolve_compound(conn, name="Some Experimental Agent", source_db="lab_a")
        assert key == "name:some-experimental-agent"
        row = conn.execute(
            "SELECT Key_Type, Name, First_Seen_Source_DB FROM dim_compound WHERE Compound_Key = ?",
            [key],
        ).fetchone()
        assert row == ("name", "Some Experimental Agent", "lab_a")
        assert not joins_across_sources(key)

    def test_an_existing_row_is_enriched_not_overwritten(self, seeded):
        """MUTATION: always write the supplied fields and this fails.

        A second dataset calling ciprofloxacin `cipro` must not rename the
        compound, but a dataset supplying a SMILES string the row lacks should
        add it. The rule is per field: fill what is empty, touch nothing else.
        """
        conn, _, _ = seeded
        resolve_compound(
            conn,
            name="cipro",
            inchikey=CIPROFLOXACIN,
            SMILES="C1CC1N2C=C(C(=O)c3cc(F)c(cc23)N4CCNCC4)C(=O)O",
            source_db="lab_b",
        )
        name, smiles, first_seen = conn.execute(
            "SELECT Name, SMILES, First_Seen_Source_DB FROM dim_compound WHERE Compound_Key = ?",
            [CIPROFLOXACIN],
        ).fetchone()
        assert name == "ciprofloxacin", "the first name stands"
        assert smiles.startswith("C1CC1"), "an empty field is filled"
        assert first_seen is None, "First_Seen_Source_DB is set at creation only"

    def test_two_spellings_of_a_name_keyed_compound_do_not_join(self, seeded):
        """The cost of name keying, demonstrated rather than only documented."""
        conn, _, _ = seeded
        first = resolve_compound(conn, name="polymyxin B", source_db="lab_a")
        second = resolve_compound(conn, name="Polymyxin B sulfate", source_db="lab_b")
        assert first != second
        assert conn.execute(
            "SELECT COUNT(*) FROM dim_compound WHERE Key_Type = 'name'"
        ).fetchone()[0] == 2

    def test_case_and_spacing_of_one_name_do_join(self, seeded):
        conn, _, _ = seeded
        assert resolve_compound(conn, name="polymyxin B") == resolve_compound(
            conn, name="  POLYMYXIN   b  "
        )

    def test_a_malformed_inchikey_refuses_the_compound(self, seeded):
        conn, _, _ = seeded
        with pytest.raises(CompoundKeyError):
            resolve_compound(conn, name="mystery", inchikey="MYSWGUAQZAJSOK")
        assert conn.execute(
            "SELECT COUNT(*) FROM dim_compound WHERE Name = 'mystery'"
        ).fetchone()[0] == 0

    def test_an_unknown_column_is_refused(self, seeded):
        """Guards against a typo silently dropping a field the caller meant to set."""
        conn, _, _ = seeded
        with pytest.raises(ValueError) as caught:
            resolve_compound(conn, name="cipro", inchikey=CIPROFLOXACIN, Molecular_Wieght=331.3)
        assert "Molecular_Wieght" in str(caught.value)

    def test_the_declared_columns_match_the_table(self, seeded):
        conn, _, _ = seeded
        described = [row[0] for row in conn.execute("DESCRIBE dim_compound").fetchall()]
        assert described == [name for name, _ in COMPOUND_COLUMNS]

    def test_the_dimension_carries_no_source_type(self, seeded):
        """A compound is shared; only the measurement made with it is private.

        The corollary is the useful one: `dim_compound` is the single table in
        the private layer a user can hand to a colleague, because it holds no
        measurements.
        """
        conn, _, _ = seeded
        described = {row[0] for row in conn.execute("DESCRIBE dim_compound").fetchall()}
        assert "source_type" not in described
