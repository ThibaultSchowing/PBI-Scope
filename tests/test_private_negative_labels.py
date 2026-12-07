"""A private pair labelled as a tested non-interaction must not be served as one.

``interaction`` is free-form, which is the point: users label pairs in their own
vocabulary. But the association table used to be built from *every* private row,
so a laboratory-tested ``no_infection`` arrived in training data as a positive
pair — and, because sampled negatives exclude anything the database records as an
interaction, it could not be drawn as a negative either. These tests pin the
behaviour both ways round and fail against the old code.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from pbi.private_data import (
    NON_INTERACTION_LABELS,
    ingest_private_sources_into_db,
    is_non_interaction_label,
    normalize_interaction_label,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_create_duckdb():
    """Import the pipeline script by path; it is not an installed module."""
    path = REPO_ROOT / "workflow" / "scripts" / "database" / "create_duckdb.py"
    spec = importlib.util.spec_from_file_location("ci_create_duckdb", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_source(root: Path, source_db: str, rows: list[dict]) -> Path:
    """Write a minimal valid private source directory."""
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


@pytest.fixture()
def ingested(tmp_path):
    """A database holding one asserted and one denied private pair."""
    root = tmp_path / "private"
    source = _write_source(
        root,
        "LabSet",
        [
            {"Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli", "interaction": "infection"},
            {"Phage_ID": "P1", "Host_ID": "H2", "Host_name": "Escherichia coli", "interaction": "no_infection"},
            {"Phage_ID": "P2", "Host_ID": "H1", "Host_name": "Escherichia coli", "interaction": "No Infection"},
            {"Phage_ID": "P2", "Host_ID": "H2", "Host_name": "Escherichia coli", "interaction": "lysogenic"},
        ],
    )
    conn = duckdb.connect(str(tmp_path / "db.duckdb"))
    conn.execute(
        """
        CREATE TABLE fact_phages (
            Phage_ID VARCHAR, Source_DB VARCHAR, Length BIGINT, GC_content DOUBLE,
            Taxonomy VARCHAR, Completeness VARCHAR, Host VARCHAR, Lifestyle VARCHAR,
            Cluster VARCHAR, Subcluster VARCHAR, Phage_Source VARCHAR, source_type VARCHAR
        )
        """
    )
    result = ingest_private_sources_into_db(conn, [str(source)])
    assert result["skipped"] == [], result["skipped"]
    _load_create_duckdb()._create_phage_host_associations_view(conn)
    yield conn
    conn.close()


class TestLabelNormalization:
    @pytest.mark.parametrize(
        "label",
        ["no_infection", "No Infection", "NO-INFECTION", " no   infection ", "negative", "resistant", "0"],
    )
    def test_denials_are_recognised(self, label):
        assert is_non_interaction_label(label)

    @pytest.mark.parametrize(
        "label",
        ["infection", "lysogenic", "virulent", "plaque_assay", "", None, float("nan"), "unknown"],
    )
    def test_everything_else_asserts_an_interaction(self, label):
        """An unrecognised or empty label keeps the meaning it had before."""
        assert not is_non_interaction_label(label)

    def test_normalisation_folds_separators_and_case(self):
        assert normalize_interaction_label("  No--Infection ") == "no_infection"
        assert normalize_interaction_label(None) == ""

    def test_the_denial_set_is_lower_case_and_normalised(self):
        for label in NON_INTERACTION_LABELS:
            assert normalize_interaction_label(label) == label


class TestAssociationsExcludeDenials:
    def test_denied_pairs_are_absent_from_the_association_view(self, ingested):
        pairs = set(
            map(
                tuple,
                ingested.execute(
                    "SELECT Phage_ID, Host_ID FROM phage_host_associations ORDER BY 1, 2"
                ).fetchall(),
            )
        )
        assert pairs == {("P1", "H1"), ("P2", "H2")}

    def test_every_row_is_still_recorded_with_its_label(self, ingested):
        rows = ingested.execute(
            "SELECT COUNT(*) FROM private_interactions WHERE Source_DB = 'LabSet'"
        ).fetchone()[0]
        assert rows == 4

    def test_the_flag_is_stored_per_label(self, ingested):
        stored = dict(
            ingested.execute(
                """
                SELECT interaction, BOOL_OR(asserts_interaction)
                FROM private_phage_host_associations GROUP BY 1
                """
            ).fetchall()
        )
        assert stored == {
            "infection": True,
            "lysogenic": True,
            "no_infection": False,
            # Ingestion lower-cases the label; the space is folded when it is
            # compared, so a differently spelled denial is still a denial.
            "no infection": False,
        }

    def test_a_pair_tested_both_ways_counts_as_an_interaction(self, ingested):
        """One denial must not erase a positive result for the same pair."""
        ingested.execute(
            """
            INSERT INTO private_phage_host_associations
            VALUES ('P1', 'H2', 'LabSet', 'private', 'infection', TRUE)
            """
        )
        _load_create_duckdb()._create_phage_host_associations_view(ingested)
        pairs = set(
            map(
                tuple,
                ingested.execute(
                    "SELECT Phage_ID, Host_ID FROM phage_host_associations"
                ).fetchall(),
            )
        )
        assert ("P1", "H2") in pairs

    def test_hosts_tested_only_negatively_are_still_registered(self, ingested):
        """Their genome is needed to use them as negatives."""
        hosts = {
            row[0]
            for row in ingested.execute(
                "SELECT Host_ID FROM dim_hosts WHERE source_type = 'private'"
            ).fetchall()
        }
        assert {"H1", "H2"} <= hosts


class TestOlderDatabasesKeepWorking:
    def test_a_table_without_the_flag_is_read_as_all_assertions(self, tmp_path):
        conn = duckdb.connect(str(tmp_path / "old.duckdb"))
        conn.execute(
            """
            CREATE TABLE dim_hosts (Host_ID VARCHAR, Assembly_Accession VARCHAR, source_type VARCHAR);
            CREATE TABLE private_phage_host_associations AS SELECT * FROM (VALUES
                ('P1', 'H1', 'LabSet', 'private'),
                ('P1', 'H2', 'LabSet', 'private')
            ) AS t(Phage_ID, Host_ID, Source_DB, source_type);
            """
        )
        _load_create_duckdb()._create_phage_host_associations_view(conn)
        assert conn.execute("SELECT COUNT(*) FROM phage_host_associations").fetchone()[0] == 2
        conn.close()


class TestAccessor:
    def test_get_private_interactions_returns_labels_and_the_flag(self, ingested):
        from pbi.metadata_queries import MetadataQueriesMixin

        class _Retriever(MetadataQueriesMixin):
            def __init__(self, conn):
                self.conn = conn
                self._has_host_data = True

        frame = _Retriever(ingested).get_private_interactions()
        assert len(frame) == 4
        assert set(frame.columns) >= {"Phage_ID", "Host_ID", "interaction", "asserts_interaction"}

        denied = _Retriever(ingested).get_private_interactions(asserts_interaction=False)
        assert set(map(tuple, denied[["Phage_ID", "Host_ID"]].values)) == {("P1", "H2"), ("P2", "H1")}

        one = _Retriever(ingested).get_private_interactions(interaction="NO_INFECTION")
        assert len(one) == 1 and one.iloc[0]["Host_ID"] == "H2"

    def test_accessor_is_empty_not_broken_without_private_data(self, tmp_path):
        from pbi.metadata_queries import MetadataQueriesMixin

        class _Retriever(MetadataQueriesMixin):
            def __init__(self, conn):
                self.conn = conn
                self._has_host_data = True

        conn = duckdb.connect(str(tmp_path / "empty.duckdb"))
        frame = _Retriever(conn).get_private_interactions()
        assert frame.empty and "asserts_interaction" in frame.columns
        conn.close()


class TestNegativeSamplingSeesDenialsAsAvailable:
    def test_a_denied_pair_is_not_a_known_positive(self, ingested):
        """The point of the fix: those pairs are legitimate negatives."""
        from pbi.negative_examples import NegativeExampleGenerator

        generator = NegativeExampleGenerator.__new__(NegativeExampleGenerator)
        generator.conn = ingested
        generator._database_positive_set = None
        known = generator._get_database_positive_set()
        assert ("P1", "H1") in known
        assert ("P1", "H2") not in known


class TestDraftAssemblyTruncationIsVisible:
    """``contig_mode="first"`` on a multi-contig assembly used to be silent."""

    def _retriever(self, tmp_path, contigs):
        import pyfaidx
        from pbi.sequence_retrieval import SequenceRetriever

        fasta = tmp_path / "H9.fna"
        with open(fasta, "w") as handle:
            for index, length in enumerate(contigs, start=1):
                name = "H9" if index == 1 else f"H9_c{index}"
                handle.write(f">{name}\n{'A' * length}\n")
        pyfaidx.Fasta(str(fasta))

        retriever = SequenceRetriever.__new__(SequenceRetriever)
        retriever._has_host_data = True
        retriever._use_host_mapping = True
        retriever._truncation_warned = set()
        retriever._get_host_fasta_for_id = lambda host_id: pyfaidx.Fasta(str(fasta))
        return retriever

    def test_a_draft_assembly_warns_once(self, tmp_path, caplog):
        retriever = self._retriever(tmp_path, [100, 400, 500])
        with caplog.at_level("WARNING"):
            first = retriever.get_host_sequence("H9", contig_mode="first")
            retriever.get_host_sequence("H9", contig_mode="first")
        assert len(first) == 500
        warnings = [r for r in caplog.records if "contig_mode='first'" in r.getMessage()]
        assert len(warnings) == 1
        assert "50.0%" in warnings[0].getMessage()

    def test_a_complete_genome_stays_quiet(self, tmp_path, caplog):
        retriever = self._retriever(tmp_path, [1000])
        with caplog.at_level("WARNING"):
            retriever.get_host_sequence("H9", contig_mode="first")
        assert not [r for r in caplog.records if "contig_mode" in r.getMessage()]

    def test_concat_does_not_warn_and_returns_everything(self, tmp_path, caplog):
        retriever = self._retriever(tmp_path, [100, 400, 500])
        with caplog.at_level("WARNING"):
            whole = retriever.get_host_sequence("H9", contig_mode="concat")
        assert len(whole) == 1000
        assert not [r for r in caplog.records if "contig_mode" in r.getMessage()]
