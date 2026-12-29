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
    measure_fasta,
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
            -- Named rather than positional: the table gains columns (most
            -- recently Phage_Source_DB), and a positional insert writes into
            -- whichever column happens to sit at that offset.
            INSERT INTO private_phage_host_associations
                (Phage_ID, Host_ID, Source_DB, Phage_Source_DB, source_type,
                 interaction, asserts_interaction)
            VALUES ('P1', 'H2', 'LabSet', 'LabSet', 'private', 'infection', TRUE)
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

    def test_bulk_host_retrieval_returns_the_whole_assembly(self, tmp_path, caplog):
        """``get_host_sequences`` used to inherit ``get_host_sequence``'s own
        ``"first"`` default, so a bulk query quietly returned the longest contig
        of every draft assembly — and warned once per host while doing it."""
        retriever = self._retriever(tmp_path, [100, 400, 500])
        with caplog.at_level("WARNING"):
            frame = retriever._fetch_host_sequences(["H9"])
        assert frame.loc[0, "Length"] == 1000, "bulk retrieval must not truncate"
        assert not [r for r in caplog.records if "contig_mode" in r.getMessage()]

    def test_bulk_host_retrieval_can_still_ask_for_the_first_contig(self, tmp_path):
        retriever = self._retriever(tmp_path, [100, 400, 500])
        frame = retriever._fetch_host_sequences(["H9"], contig_mode="first")
        assert frame.loc[0, "Length"] == 500


class TestHostContigModeDefaultsAgree:
    """Every path that returns a host genome must default to the same mode.

    A user who swaps ``SequenceRetriever`` for ``APIClient``, or a pair query for
    a bulk host query, must not silently get a different sequence for the same
    host. ``APIClient.get_phage_host_pairs_iterator`` defaulted to ``"first"``
    and so overrode the endpoint's own ``"concat"`` default.
    """

    @staticmethod
    def _default(func, name):
        import inspect

        return inspect.signature(func).parameters[name].default

    def test_every_pair_method_defaults_to_concat(self):
        from pbi.api_client import APIClient
        from pbi.sequence_retrieval import SequenceRetriever

        for func in (
            SequenceRetriever.get_phage_host_pairs,
            SequenceRetriever.get_phage_host_pairs_iterator,
            APIClient.get_phage_host_pairs,
            APIClient.get_phage_host_pairs_iterator,
        ):
            assert self._default(func, "host_contig_mode") == "concat", (
                f"{func.__qualname__} must default to the whole assembly"
            )

    def test_bulk_host_query_defaults_to_concat(self):
        from pbi.sequence_ops import SequenceOpsMixin
        from pbi.sequence_retrieval import SequenceRetriever

        assert self._default(SequenceRetriever.get_host_sequences, "contig_mode") == "concat"
        assert self._default(SequenceOpsMixin._fetch_host_sequences, "contig_mode") == "concat"
        assert self._default(SequenceOpsMixin._get_sequence_safe, "host_contig_mode") == "concat"

    def test_single_host_lookup_also_defaults_to_concat(self):
        """0.9.0: the last ``"first"`` default is gone.

        ``get_host_sequence`` is what every bulk and pair path delegates to, so
        leaving it truncating meant the whole-assembly guarantee rested on four
        callers each remembering to override it. ``"first"`` is still available
        and still warns; it is simply no longer what you get by not asking.
        """
        from pbi.sequence_retrieval import SequenceRetriever

        assert self._default(SequenceRetriever.get_host_sequence, "contig_mode") == "concat"

    def test_streaming_datasets_default_to_concat(self):
        """They had no such parameter at all and always took contig 0."""
        from pbi.streaming_dataset import (
            PhageHostIndexedDataset,
            PhageHostStreamingDataset,
        )

        for cls in (PhageHostStreamingDataset, PhageHostIndexedDataset):
            assert self._default(cls.__init__, "host_contig_mode") == "concat", (
                f"{cls.__name__} must default to the whole assembly"
            )

    def test_no_first_default_survives_anywhere(self):
        """A regression net: catch a new truncating default wherever it appears.

        Every parameter named ``*contig_mode`` across the package must default to
        ``"concat"``. This is the check that would have caught all four of the
        0.8.2 sites and both 0.9.0 ones without anyone reading a signature.
        """
        import inspect

        from pbi import api_client, sequence_ops, sequence_retrieval, streaming_dataset

        offenders = []
        for module in (sequence_retrieval, sequence_ops, api_client, streaming_dataset):
            for _, cls in inspect.getmembers(module, inspect.isclass):
                if cls.__module__ != module.__name__:
                    continue
                for fname, func in inspect.getmembers(cls, inspect.isfunction):
                    try:
                        params = inspect.signature(func).parameters
                    except (ValueError, TypeError):  # pragma: no cover
                        continue
                    for pname, param in params.items():
                        if not pname.endswith("contig_mode"):
                            continue
                        if param.default == "first":
                            offenders.append(f"{cls.__name__}.{fname}({pname})")

        assert not offenders, (
            "these default to a truncated genome: " + ", ".join(sorted(offenders))
        )


class TestPrivateSequencesAreMeasured:
    """Without Length and GC_content, private rows are invisible to the
    negative generators, whose candidate pool is every phage that has both."""

    def test_measure_fasta_per_record(self, tmp_path):
        path = tmp_path / "p.fasta"
        path.write_text(">P1 first\nGGCC\nAATT\n>P2\nGGGGGGGGNN\n")
        stats = measure_fasta(path, per_record=True)
        assert stats["P1"] == (8, 50.0, 1)
        # Ambiguous bases count towards the length, as PhageScope's GC does.
        assert stats["P2"] == (10, 80.0, 1)

    def test_measure_fasta_pools_an_assembly(self, tmp_path):
        path = tmp_path / "H1.fna"
        path.write_text(">c1\nGGCC\n>c2\nAATT\n>c3\nGGGG\n")
        stats = measure_fasta(path, per_record=False)
        assert stats == {"H1": (12, round(100 * 8 / 12, 4), 3)}

    def test_empty_records_are_skipped(self, tmp_path):
        path = tmp_path / "p.fasta"
        path.write_text(">P1\n>P2\nACGT\n")
        assert set(measure_fasta(path)) == {"P2"}

    def test_phage_length_and_gc_reach_fact_phages(self, ingested):
        rows = ingested.execute(
            "SELECT Phage_ID, Length, GC_content FROM fact_phages "
            "WHERE source_type = 'private' ORDER BY Phage_ID"
        ).fetchall()
        assert [r[0] for r in rows] == ["P1", "P2"]
        assert all(r[1] == 10 for r in rows), rows
        assert all(r[2] == 50.0 for r in rows), rows

    def test_host_length_and_gc_reach_dim_hosts(self, ingested):
        rows = ingested.execute(
            "SELECT Host_ID, Genome_Length, GC_Content, Assembly_Level FROM dim_hosts "
            "WHERE source_type = 'private' ORDER BY Host_ID"
        ).fetchall()
        assert [r[0] for r in rows] == ["H1", "H2"]
        assert all(r[1] == 16 for r in rows), rows
        assert all(r[2] == 50.0 for r in rows), rows
        assert all(r[3] == "Complete Genome (private)" for r in rows), rows

    def test_a_multi_contig_assembly_is_labelled_as_such(self, tmp_path):
        root = tmp_path / "private"
        source = _write_source(
            root, "Draft",
            [{"Phage_ID": "P1", "Host_ID": "H1", "Host_name": "Escherichia coli",
              "interaction": "infection"}],
        )
        with open(source / "hosts" / "H1.fna", "w") as handle:
            handle.write(">H1\nGGCC\n>H1_c2\nAATT\n")
        conn = duckdb.connect(str(tmp_path / "draft.duckdb"))
        conn.execute(
            """
            CREATE TABLE fact_phages (
                Phage_ID VARCHAR, Source_DB VARCHAR, Length BIGINT, GC_content DOUBLE,
                Taxonomy VARCHAR, Completeness VARCHAR, Host VARCHAR, Lifestyle VARCHAR,
                Cluster VARCHAR, Subcluster VARCHAR, Phage_Source VARCHAR, source_type VARCHAR
            )
            """
        )
        assert ingest_private_sources_into_db(conn, [str(source)])["skipped"] == []
        level, length = conn.execute(
            "SELECT Assembly_Level, Genome_Length FROM dim_hosts WHERE Host_ID = 'H1'"
        ).fetchone()
        assert level == "Contig (private)"
        assert length == 8
        conn.close()

    def test_the_generator_pool_now_holds_private_rows(self, ingested):
        """The point of measuring them."""
        phages = ingested.execute(
            "SELECT COUNT(*) FROM fact_phages "
            "WHERE GC_content IS NOT NULL AND Length IS NOT NULL AND source_type = 'private'"
        ).fetchone()[0]
        hosts = ingested.execute(
            "SELECT COUNT(*) FROM dim_hosts "
            "WHERE GC_Content IS NOT NULL AND Genome_Length IS NOT NULL AND source_type = 'private'"
        ).fetchone()[0]
        assert (phages, hosts) == (2, 2)
