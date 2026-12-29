"""A phage whose host was tested but never sequenced (F.14).

The ask is not hypothetical and it is not rare. The first real public
phage-antibiotic synergy dataset (Bulssico *et al.* 2023) has its **largest
sheet on a strain with no public genome at all**: *E. coli* TD2158 returns zero
hits in ``assembly``, ``nuccore`` and ``biosample``. Its sister sheet on MG1655
ingests today. So a panel where *some* phages have a sequenced host and others
do not is the normal case, and until now it could not be ingested at all:
``Host_ID`` is mandatory, and once ``hosts/`` exists every owned ``Host_ID``
must resolve to a FASTA.

The declaration is ``Host_Source_DB: none`` - the column added for cross-source
references, answering "nowhere" rather than naming a source. Three properties
follow, and each has its own class:

* **``Host_ID`` stays a real identifier.** Two unsequenced strains stay
  distinguishable, which collapsing them to ``unknown`` would destroy, and
  nothing is smuggled into the identifier itself.
* **The interaction is recorded; the association is not.** The experiment
  happened and must be stored. But a pair with no host genome is not something
  a consumer can train on, and writing it with a dangling key would hand every
  downstream query a host it cannot resolve.
* **It is per row, beside host-bearing neighbours.** ``hosts/`` stays required
  for the rows that do own their hosts.

⚠️ ``Host_ID = "unknown"`` keeps exactly the meaning it had: an anonymous host
in a source that supplies no genomes at all. The two are different statements -
"I did not record which strain" against "this strain is not deposited" - and a
dataset that knows its strain should not have to lie about it to be ingested.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from pbi.private_data import (
    UNSEQUENCED_SOURCE_DB,
    ingest_private_sources_into_db,
    validate_private_source,
    validate_private_sources,
)

from test_interaction_conditions import fresh_db, frame, write_source


def write_mixed_panel(root: Path, source_db: str = "lab_panel") -> Path:
    """A panel with one sequenced host and one that is not deposited.

    This is the shape of the real dataset: the same phages tested on two
    strains, one of which has a public genome and one of which does not.
    """
    source = root / source_db
    (source / "hosts").mkdir(parents=True)
    rows = [
        {"Phage_ID": "HK620", "Host_ID": "MG1655",
         "Host_name": "Escherichia coli K-12 MG1655", "interaction": "infection",
         "Host_Source_DB": "", "assay": "plaque_assay"},
        {"Phage_ID": "HK620", "Host_ID": "TD2158",
         "Host_name": "Escherichia coli TD2158", "interaction": "infection",
         "Host_Source_DB": UNSEQUENCED_SOURCE_DB, "assay": "plaque_assay"},
    ]
    frame_ = pd.DataFrame(rows)
    frame_["Source_DB"] = source_db
    frame_.to_csv(source / "metadata.csv", index=False)
    (source / "phage.fasta").write_text(">HK620 test phage\nACGTACGTAC\n", encoding="utf-8")
    (source / "hosts" / "MG1655.fna").write_text(
        ">MG1655 test host\nACGTACGTACGTACGT\n", encoding="utf-8"
    )
    return source


class TestHostIdStaysARealIdentifier:
    """The alternative - collapse to ``unknown`` - loses the strain."""

    def test_the_sentinel_is_the_source_column_not_the_identifier(self, tmp_path):
        source = write_mixed_panel(tmp_path / "sources")
        result = validate_private_source(source)

        assert result.errors == [], result.errors

    def test_two_unsequenced_strains_stay_distinct(self, tmp_path):
        root = tmp_path / "sources"
        source = root / "lab_panel"
        source.mkdir(parents=True)
        rows = [
            {"Phage_ID": "P1", "Host_ID": "TD2158", "Host_name": "Escherichia coli TD2158",
             "interaction": "infection", "Host_Source_DB": UNSEQUENCED_SOURCE_DB},
            {"Phage_ID": "P1", "Host_ID": "LC-E75", "Host_name": "Escherichia coli LC-E75",
             "interaction": "no_infection", "Host_Source_DB": UNSEQUENCED_SOURCE_DB},
        ]
        f = pd.DataFrame(rows)
        f["Source_DB"] = "lab_panel"
        f.to_csv(source / "metadata.csv", index=False)
        (source / "phage.fasta").write_text(">P1 p\nACGT\n", encoding="utf-8")
        conn = fresh_db(tmp_path)

        result = ingest_private_sources_into_db(conn, [str(source)])
        assert result["skipped"] == [], result["skipped"]

        hosts = sorted(
            row[0] for row in conn.execute(
                "SELECT DISTINCT Host_ID FROM private_interactions"
            ).fetchall()
        )
        assert hosts == ["LC-E75", "TD2158"], (
            "collapsing an unsequenced host to 'unknown' would merge two strains"
        )

    def test_the_two_rows_are_two_interactions(self, tmp_path):
        """A different host is a different experiment, sequenced or not."""
        source = write_mixed_panel(tmp_path / "sources")
        conn = fresh_db(tmp_path)
        ingest_private_sources_into_db(conn, [str(source)])

        ids = frame(conn, "private_interactions")["Interaction_ID"].tolist()

        assert len(set(ids)) == 2, ids

    def test_a_source_directory_may_not_take_the_reserved_name(self, tmp_path):
        """Otherwise ``Host_Source_DB: none`` would be ambiguous between "not
        deposited" and "held by the source called none"."""
        source = write_source(tmp_path / "sources", UNSEQUENCED_SOURCE_DB, [
            {"Phage_ID": "P1", "Host_ID": "H1", "Host_name": "E. coli H1",
             "interaction": "infection"},
        ])

        result = validate_private_source(source)

        assert result.errors, "a source named after the sentinel was accepted"
        assert any(UNSEQUENCED_SOURCE_DB in message for message in result.errors), result.errors


class TestTheInteractionIsRecordedButNotAssociated:
    """The experiment happened; the pair is not trainable."""

    @pytest.fixture
    def ingested(self, tmp_path):
        source = write_mixed_panel(tmp_path / "sources")
        conn = fresh_db(tmp_path)
        result = ingest_private_sources_into_db(conn, [str(source)])
        assert result["skipped"] == [], result["skipped"]
        return conn

    def test_both_interactions_are_stored(self, ingested):
        rows = ingested.execute(
            "SELECT Host_ID, Host_Source_DB FROM private_interactions ORDER BY Host_ID"
        ).fetchall()

        assert rows == [("MG1655", "lab_panel"), ("TD2158", UNSEQUENCED_SOURCE_DB)]

    def test_only_the_sequenced_pair_becomes_an_association(self, ingested):
        """MUTATION: drop the sentinel from the association INSERT's WHERE and
        TD2158 appears here, giving every consumer a pair whose host genome
        cannot be fetched."""
        hosts = sorted(
            row[0] for row in ingested.execute(
                "SELECT DISTINCT Host_ID FROM private_phage_host_associations"
            ).fetchall()
        )

        assert hosts == ["MG1655"], hosts

    def test_the_unsequenced_host_is_still_named(self, ingested):
        """``dim_hosts`` records what was tested, with no genome measurements.

        Dropping the row instead would lose the species name, which is the only
        thing known about the strain and the thing a reader needs to go and look
        for an assembly.
        """
        row = ingested.execute(
            "SELECT Species_Name, Genome_Length, GC_Content FROM dim_hosts "
            "WHERE Host_ID = 'TD2158'"
        ).fetchone()

        assert row is not None, "the tested strain vanished from dim_hosts"
        assert row[0] == "Escherichia coli TD2158"
        assert row[1] is None and row[2] is None

    def test_the_sequenced_host_keeps_its_measurements(self, ingested):
        row = ingested.execute(
            "SELECT Genome_Length, GC_Content FROM dim_hosts WHERE Host_ID = 'MG1655'"
        ).fetchone()

        assert row[0] == 16, row
        assert row[1] is not None


class TestItIsPerRowBesideHostBearingNeighbours:
    """``hosts/`` stays required for the rows that own their hosts."""

    def test_a_missing_fasta_is_still_an_error_for_an_owned_host(self, tmp_path):
        source = write_mixed_panel(tmp_path / "sources")
        (source / "hosts" / "MG1655.fna").unlink()

        result = validate_private_source(source)

        assert any("MG1655" in message for message in result.errors), result.errors

    def test_the_unsequenced_host_is_never_looked_up(self, tmp_path):
        """It has no file and must not be reported as missing one."""
        source = write_mixed_panel(tmp_path / "sources")

        result = validate_private_source(source)

        assert not any("TD2158" in message for message in result.errors), result.errors
        assert not (source / "hosts" / "TD2158.fna").exists()

    def test_a_source_with_no_hosts_directory_at_all_still_validates(self, tmp_path):
        """Every host unsequenced, which is a panel against undeposited isolates."""
        root = tmp_path / "sources"
        source = root / "lab_panel"
        source.mkdir(parents=True)
        f = pd.DataFrame([
            {"Phage_ID": "P1", "Host_ID": "TD2158",
             "Host_name": "Escherichia coli TD2158", "interaction": "infection",
             "Source_DB": "lab_panel", "Host_Source_DB": UNSEQUENCED_SOURCE_DB},
        ])
        f.to_csv(source / "metadata.csv", index=False)
        (source / "phage.fasta").write_text(">P1 p\nACGT\n", encoding="utf-8")

        result = validate_private_source(source)

        assert result.errors == [], result.errors

    def test_the_counts_say_how_many_hosts_are_unsequenced(self, tmp_path):
        source = write_mixed_panel(tmp_path / "sources")

        result = validate_private_source(source)

        assert result.stats["unsequenced_hosts"] == 1, result.stats


class TestUnknownKeepsItsMeaning:
    """⚠️ Read this if the sentinel changes.

    ``Host_ID = "unknown"`` is the older declaration and says something
    different: not "this strain is not deposited" but "I did not record which
    strain". Both must keep working, because every source written before this
    uses the first one.
    """

    def test_a_phage_only_source_is_unchanged(self, tmp_path):
        root = tmp_path / "sources"
        source = root / "lab_phages"
        source.mkdir(parents=True)
        f = pd.DataFrame([
            {"Phage_ID": "P1", "Host_ID": "unknown", "Host_name": "unknown",
             "interaction": "virulent", "Source_DB": "lab_phages"},
        ])
        f.to_csv(source / "metadata.csv", index=False)
        (source / "phage.fasta").write_text(">P1 p\nACGT\n", encoding="utf-8")

        result = validate_private_source(source)

        assert result.errors == [], result.errors
        assert any("unknown" in w for w in result.warnings), result.warnings

    def test_unknown_still_needs_every_host_to_be_unknown(self, tmp_path):
        """The old rule, unchanged: a real Host_ID with no hosts/ is an error.

        Declaring ``Host_Source_DB: none`` is now the way to say that, and it is
        a statement a reader can check, where a missing directory is not.
        """
        root = tmp_path / "sources"
        source = root / "lab_mixed"
        source.mkdir(parents=True)
        f = pd.DataFrame([
            {"Phage_ID": "P1", "Host_ID": "unknown", "Host_name": "unknown",
             "interaction": "virulent", "Source_DB": "lab_mixed"},
            {"Phage_ID": "P2", "Host_ID": "TD2158", "Host_name": "E. coli TD2158",
             "interaction": "infection", "Source_DB": "lab_mixed"},
        ])
        f.to_csv(source / "metadata.csv", index=False)
        (source / "phage.fasta").write_text(">P1 p\nACGT\n>P2 p\nACGT\n", encoding="utf-8")

        result = validate_private_source(source)

        assert result.errors, "a real Host_ID passed without a hosts/ directory"


class TestNegativeSampling:
    """What such a phage contributes, stated rather than left to emerge.

    It has no host, so it is a candidate **phage** but not a candidate **pair**.
    That falls out of the candidate pool requiring a length and a GC value on
    both sides, which an unsequenced host has neither of - but it is the kind of
    property that holds by accident until someone changes the pool, so it is
    pinned here.
    """

    def test_the_phage_is_measured_and_so_can_be_sampled(self, tmp_path):
        source = write_mixed_panel(tmp_path / "sources")
        conn = fresh_db(tmp_path)
        ingest_private_sources_into_db(conn, [str(source)])

        row = conn.execute(
            "SELECT Length, GC_content FROM fact_phages WHERE Phage_ID = 'HK620'"
        ).fetchone()

        assert row[0] == 10 and row[1] is not None, row

    def test_the_unsequenced_host_cannot_enter_a_candidate_pair(self, tmp_path):
        source = write_mixed_panel(tmp_path / "sources")
        conn = fresh_db(tmp_path)
        ingest_private_sources_into_db(conn, [str(source)])

        usable = conn.execute(
            "SELECT COUNT(*) FROM dim_hosts "
            "WHERE Genome_Length IS NOT NULL AND GC_Content IS NOT NULL"
        ).fetchone()[0]

        assert usable == 1, "an unsequenced host reached the candidate pool"


class TestTheSentinelIsRejectedWhereItIsNotMeant:
    """It answers "where does this host live", not "where does this phage live"."""

    def test_a_phage_cannot_be_unsequenced(self, tmp_path):
        """A phage's sequence is what the source is for; an unsequenced phage is
        a row with nothing in it, not a recorded experiment."""
        root = tmp_path / "sources"
        source = root / "lab_panel"
        (source / "hosts").mkdir(parents=True)
        f = pd.DataFrame([
            {"Phage_ID": "P1", "Host_ID": "H1", "Host_name": "E. coli H1",
             "interaction": "infection", "Source_DB": "lab_panel",
             "Phage_Source_DB": UNSEQUENCED_SOURCE_DB},
        ])
        f.to_csv(source / "metadata.csv", index=False)
        (source / "phage.fasta").write_text(">P1 p\nACGT\n", encoding="utf-8")
        (source / "hosts" / "H1.fna").write_text(">H1 h\nACGTACGT\n", encoding="utf-8")

        results = validate_private_sources([source])

        assert results[0].errors, "an unsequenced phage was accepted"
        assert any("Phage_Source_DB" in m for m in results[0].errors), results[0].errors


class TestTheDeclarationReachesTheIdentity:
    """⚠️ The defect this class exists for was real and would have been silent.

    ``_normalise_text`` folds the null-like spellings ``""``, ``nan``, ``none``
    and ``<na>`` to empty, which is right for free text that pandas has written
    out: a ``Metric`` of ``None`` is no metric. Applied to ``Host_Source_DB`` it
    erased the one value the column exists to carry, and
    ``_with_source_defaults`` then replaced it with the row's own source. So
    "tested on a strain that is not deposited anywhere" hashed exactly the same
    as "tested on the strain whose genome is in this directory" - the same
    collision F.23 added these two components to prevent, reintroduced for one
    value.

    Free to fix now, unfixable once identifiers are in anybody's database.
    """

    def test_an_undeposited_host_is_not_the_local_host_of_the_same_name(self):
        from pbi.interaction_id import compute_interaction_id

        base = {
            "Source_DB": "lab_panel", "Phage_ID": "P1", "Host_ID": "TD2158",
            "interaction": "infection",
        }

        local = compute_interaction_id(base)
        undeposited = compute_interaction_id({**base, "Host_Source_DB": UNSEQUENCED_SOURCE_DB})

        assert local != undeposited, (
            "the 'not deposited anywhere' declaration was folded away as a null-like "
            "spelling and defaulted back to the row's own source"
        )

    def test_a_blank_still_defaults_to_the_rows_own_source(self):
        """The five-column metadata.csv must keep hashing as it did."""
        from pbi.interaction_id import compute_interaction_id

        base = {
            "Source_DB": "lab_panel", "Phage_ID": "P1", "Host_ID": "H1",
            "interaction": "infection",
        }

        assert compute_interaction_id(base) == compute_interaction_id(
            {**base, "Host_Source_DB": "", "Phage_Source_DB": "   "}
        )
        assert compute_interaction_id(base) == compute_interaction_id(
            {**base, "Host_Source_DB": "lab_panel", "Phage_Source_DB": "lab_panel"}
        )

    def test_the_sentinel_survives_ingestion_into_the_identity(self, tmp_path):
        """End to end: the stored id is the one the declaration produces."""
        from pbi.interaction_id import compute_interaction_id

        source = write_mixed_panel(tmp_path / "sources")
        conn = fresh_db(tmp_path)
        ingest_private_sources_into_db(conn, [str(source)])

        stored = conn.execute(
            "SELECT Interaction_ID FROM private_interactions WHERE Host_ID = 'TD2158'"
        ).fetchone()[0]

        assert stored == compute_interaction_id({
            "Source_DB": "lab_panel", "Phage_ID": "HK620", "Host_ID": "TD2158",
            "Host_Source_DB": UNSEQUENCED_SOURCE_DB, "interaction": "infection",
            "assay": "plaque_assay",
        })

    def test_the_serialised_key_shows_the_declaration(self):
        """MUTATION: drop ``_SOURCE_FIELDS`` from ``_component``.

        The ids still differ (``_with_source_defaults`` is what separates
        them), but the key a developer reads renders the declaration as an
        empty field, which looks like no declaration at all.
        """
        from pbi.interaction_id import serialise_interaction_key

        key = serialise_interaction_key({
            "Source_DB": "lab_panel", "Phage_ID": "P1", "Host_ID": "TD2158",
            "Host_Source_DB": UNSEQUENCED_SOURCE_DB, "interaction": "infection",
        })

        assert UNSEQUENCED_SOURCE_DB in key.split("\x1f"), key.replace("\x1f", " | ")
