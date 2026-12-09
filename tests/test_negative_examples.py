"""
Tests for pbi.negative_examples.NegativeExampleGenerator.

Uses in-memory DuckDB with test data and host FASTA files.
"""

import json
from pathlib import Path

import pandas as pd
import pytest


def _write_fasta(path, records):
    with open(path, "w") as f:
        for header, seq in records.items():
            f.write(f">{header}\n{seq}\n")


def _write_fai(path, records):
    with open(path, "w") as f:
        offset = 0
        for header, seq in records.items():
            seq_len = len(seq)
            line_bytes = seq_len + len(header) + 2
            f.write(f"{header}\t{seq_len}\t{offset}\t{60}\t{61}\n")
            offset += line_bytes


@pytest.fixture()
def neg_gen(tmp_path, tmp_db):
    """Create a NegativeExampleGenerator with test data."""
    from pbi.sequence_retrieval import SequenceRetriever
    from pbi.negative_examples import NegativeExampleGenerator

    # Create phage and protein FASTA files
    phage_records = {
        "phage_001": "ATCG" * 325,    # 1300 bp
        "phage_002": "GCTA" * 240,    # 960 bp
        "phage_003": "TTTT" * 600,    # 2400 bp
    }
    protein_records = {
        "prot_001": "ACGT" * 75,      # 300 aa
        "prot_002": "TGCA" * 111,     # 444 aa
        "prot_003": "AAAA" * 50,      # 200 aa
    }
    host_records = {
        "host_001": "ATCG" * 500,     # 2000 bp
        "host_002": "GCTA" * 400,     # 1600 bp
        "host_003": "CCCC" * 300,     # 1200 bp
    }

    phage_fasta = tmp_path / "phages.fasta"
    protein_fasta = tmp_path / "proteins.fasta"
    host_fasta = tmp_path / "hosts.fasta"

    _write_fasta(phage_fasta, phage_records)
    _write_fasta(protein_fasta, protein_records)
    _write_fasta(host_fasta, host_records)
    _write_fai(phage_fasta.parent / "phages.fasta.fai", phage_records)
    _write_fai(protein_fasta.parent / "proteins.fasta.fai", protein_records)
    _write_fai(host_fasta.parent / "hosts.fasta.fai", host_records)

    retriever = SequenceRetriever(
        db_path=str(tmp_db),
        phage_fasta_path=str(phage_fasta),
        protein_fasta_path=str(protein_fasta),
        host_fasta_path=str(host_fasta),
        preload=False,
    )

    gen = NegativeExampleGenerator(retriever)
    yield gen
    retriever.close()


class TestInit:
    def test_requires_host_data(self, tmp_db, tmp_path):
        from pbi.sequence_retrieval import SequenceRetriever
        from pbi.negative_examples import NegativeExampleGenerator

        phage_fasta = tmp_path / "phages.fasta"
        protein_fasta = tmp_path / "proteins.fasta"
        _write_fasta(phage_fasta, {"p1": "ATCG"})
        _write_fasta(protein_fasta, {"prot1": "ACGT"})
        _write_fai(phage_fasta.parent / "phages.fasta.fai", {"p1": "ATCG"})
        _write_fai(protein_fasta.parent / "proteins.fasta.fai", {"prot1": "ACGT"})

        retriever = SequenceRetriever(
            db_path=str(tmp_db),
            phage_fasta_path=str(phage_fasta),
            protein_fasta_path=str(protein_fasta),
            preload=False,
        )
        with pytest.raises(ValueError, match="host data"):
            NegativeExampleGenerator(retriever)
        retriever.close()

    def test_caches_phages_and_hosts(self, neg_gen):
        assert len(neg_gen.all_phages) > 0
        assert len(neg_gen.all_hosts) > 0


class TestGenerateRandomNegatives:
    def test_correct_count(self, neg_gen):
        positives = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        negatives = neg_gen.generate_random_negatives(positives, ratio=1.0)
        assert len(negatives) > 0
        assert len(negatives) <= 1  # ratio=1.0 with 1 positive

    def test_no_overlap_with_positives(self, neg_gen):
        positives = pd.DataFrame({
            "Phage_ID": ["phage_001", "phage_002"],
            "Host_ID": ["host_001", "host_002"],
        })
        negatives = neg_gen.generate_random_negatives(positives, ratio=1.0)
        pos_set = set(zip(positives["Phage_ID"], positives["Host_ID"]))
        neg_set = set(zip(negatives["Phage_ID"], negatives["Host_ID"]))
        assert len(pos_set & neg_set) == 0

    def test_label_column(self, neg_gen):
        positives = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        negatives = neg_gen.generate_random_negatives(positives, ratio=0.5)
        if len(negatives) > 0:
            assert (negatives["Label"] == 0).all()


class TestGenerateGCBasedNegatives:
    def test_returns_dataframe(self, neg_gen):
        positives = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        negatives = neg_gen.generate_gc_based_negatives(positives, ratio=0.5, min_gc_difference=5.0)
        assert isinstance(negatives, pd.DataFrame)

    def test_gc_difference_threshold(self, neg_gen):
        positives = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        negatives = neg_gen.generate_gc_based_negatives(
            positives, ratio=0.5, min_gc_difference=50.0
        )
        if len(negatives) > 0 and "GC_Difference" in negatives.columns:
            assert (negatives["GC_Difference"] >= 50.0).all()


class TestGenerateTaxonomyBasedNegatives:
    def test_returns_dataframe(self, neg_gen):
        positives = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        negatives = neg_gen.generate_taxonomy_based_negatives(positives, ratio=0.5)
        assert isinstance(negatives, pd.DataFrame)

    def test_with_exclude_species(self, neg_gen):
        positives = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        negatives = neg_gen.generate_taxonomy_based_negatives(
            positives, ratio=0.5, exclude_species=["Escherichia coli"]
        )
        assert isinstance(negatives, pd.DataFrame)


class TestGenerateBalancedDataset:
    def test_random_strategy(self, neg_gen):
        positives = pd.DataFrame({
            "Phage_ID": ["phage_001", "phage_002"],
            "Host_ID": ["host_001", "host_002"],
        })
        dataset = neg_gen.generate_balanced_dataset(
            positive_pairs=positives, strategy="random", positive_ratio=0.5
        )
        assert "Label" in dataset.columns
        assert len(dataset) > 0

    def test_mixed_strategy(self, neg_gen):
        positives = pd.DataFrame({
            "Phage_ID": ["phage_001", "phage_002", "phage_003"],
            "Host_ID": ["host_001", "host_002", "host_003"],
        })
        dataset = neg_gen.generate_balanced_dataset(
            positive_pairs=positives, strategy="mixed", positive_ratio=0.5
        )
        assert "Label" in dataset.columns
        pos_count = (dataset["Label"] == 1).sum()
        neg_count = (dataset["Label"] == 0).sum()
        assert pos_count > 0
        assert neg_count > 0

    def test_unknown_strategy_raises(self, neg_gen):
        positives = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        with pytest.raises(ValueError, match="Unknown strategy"):
            neg_gen.generate_balanced_dataset(
                positive_pairs=positives, strategy="invalid"
            )


class TestReproducibleSeeding:
    """Negative sets must be reproducible when a seed is supplied (R2.5)."""

    def test_same_seed_gives_identical_random_negatives(self, neg_gen):
        positives = pd.DataFrame({
            "Phage_ID": ["phage_001", "phage_002"],
            "Host_ID": ["host_001", "host_002"],
        })
        a = neg_gen.generate_random_negatives(positives, ratio=1.0, seed=123)
        b = neg_gen.generate_random_negatives(positives, ratio=1.0, seed=123)
        pd.testing.assert_frame_equal(a, b)

    def test_different_seeds_can_differ(self, neg_gen):
        """Distinct seeds must not be forced to agree (guards a hardcoded seed)."""
        positives = pd.DataFrame({
            "Phage_ID": ["phage_001", "phage_002"],
            "Host_ID": ["host_001", "host_002"],
        })
        pairs = set()
        for s in range(12):
            df = neg_gen.generate_random_negatives(positives, ratio=1.0, seed=s)
            pairs.update(zip(df["Phage_ID"], df["Host_ID"]))
        assert len(pairs) > 1

    def test_unseeded_calls_advance_the_stream(self, neg_gen):
        """Successive unseeded calls on one instance must not repeat."""
        positives = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        seen = set()
        for _ in range(12):
            df = neg_gen.generate_random_negatives(positives, ratio=1.0)
            seen.update(zip(df["Phage_ID"], df["Host_ID"]))
        assert len(seen) > 1

    def test_generator_level_seed_is_reproducible(self, tmp_path, tmp_db, neg_gen):
        from pbi.negative_examples import NegativeExampleGenerator

        positives = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        first = NegativeExampleGenerator(neg_gen.retriever, seed=7)
        second = NegativeExampleGenerator(neg_gen.retriever, seed=7)
        pd.testing.assert_frame_equal(
            first.generate_random_negatives(positives, ratio=1.0),
            second.generate_random_negatives(positives, ratio=1.0),
        )

    def test_balanced_dataset_is_reproducible(self, neg_gen):
        positives = pd.DataFrame({
            "Phage_ID": ["phage_001", "phage_002", "phage_003"],
            "Host_ID": ["host_001", "host_002", "host_003"],
        })
        a = neg_gen.generate_balanced_dataset(
            positive_pairs=positives.copy(), strategy="mixed", seed=99)
        b = neg_gen.generate_balanced_dataset(
            positive_pairs=positives.copy(), strategy="mixed", seed=99)
        pd.testing.assert_frame_equal(a, b)


class TestPositiveSetScope:
    """Negatives must not contain interactions recorded in the database (R2.5)."""

    def test_database_positives_are_excluded_from_negatives(self, neg_gen):
        """phage_001/host_002 is in the DB; passing only phage_001/host_001
        must still not emit it as a negative."""
        subset = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        emitted = set()
        for s in range(25):
            df = neg_gen.generate_random_negatives(subset, ratio=2.0, seed=s)
            if len(df):
                emitted.update(zip(df["Phage_ID"], df["Host_ID"]))
        known = {("phage_001", "host_001"), ("phage_001", "host_002"),
                 ("phage_002", "host_003"), ("phage_003", "host_001")}
        assert emitted, "no negatives generated, test would be vacuous"
        assert not (emitted & known)

    def test_opt_out_restores_subset_only_behaviour(self, neg_gen):
        from pbi.negative_examples import NegativeExampleGenerator

        gen = NegativeExampleGenerator(neg_gen.retriever, exclude_known_positives=False)
        subset = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        emitted = set()
        for s in range(25):
            df = gen.generate_random_negatives(subset, ratio=2.0, seed=s)
            if len(df):
                emitted.update(zip(df["Phage_ID"], df["Host_ID"]))
        # The supplied pair is still excluded...
        assert ("phage_001", "host_001") not in emitted
        # ...but other database interactions are now reachable.
        assert emitted & {("phage_001", "host_002"), ("phage_002", "host_003"),
                          ("phage_003", "host_001")}

    def test_gc_and_taxonomy_also_respect_database_positives(self, neg_gen):
        subset = pd.DataFrame({"Phage_ID": ["phage_001"], "Host_ID": ["host_001"]})
        known = {("phage_001", "host_002"), ("phage_002", "host_003"),
                 ("phage_003", "host_001")}
        for fn in (neg_gen.generate_gc_based_negatives,
                   neg_gen.generate_taxonomy_based_negatives):
            emitted = set()
            for s in range(15):
                df = fn(subset, ratio=2.0, seed=s)
                if len(df):
                    emitted.update(zip(df["Phage_ID"], df["Host_ID"]))
            assert not (emitted & known), f"{fn.__name__} emitted a known interaction"


class TestEvidenceFilteredPositives:
    """Filtering positives by host evidence must not turn the dropped
    associations into negatives (HP.4 guard).

    A user who trains only on source-provided hosts removes the predicted
    associations from the *positive* set. Those pairs are still recorded
    interactions, so they must stay excluded from the *negative* set: the
    generator has to check against the unfiltered association view.
    """

    def _generator(self, tmp_db, tmp_fasta_files):
        import duckdb
        from pbi.sequence_retrieval import SequenceRetriever
        from pbi.negative_examples import NegativeExampleGenerator

        conn = duckdb.connect(str(tmp_db))
        conn.execute("ALTER TABLE phage_host_associations ADD COLUMN Host_Evidence VARCHAR")
        conn.execute("UPDATE phage_host_associations SET Host_Evidence = "
                     "CASE WHEN Phage_ID = 'phage_001' AND Host_ID = 'host_002' "
                     "THEN 'predicted' ELSE 'source_provided_unspecified' END")
        conn.close()

        retriever = SequenceRetriever(
            db_path=str(tmp_db),
            phage_fasta_path=str(tmp_fasta_files["phage_fasta"]),
            protein_fasta_path=str(tmp_fasta_files["protein_fasta"]),
            host_fasta_path=str(tmp_fasta_files["host_fasta"]),
            preload=False,
        )
        return retriever, NegativeExampleGenerator(retriever)

    def test_predicted_pairs_dropped_from_positives_never_become_negatives(
            self, tmp_db, tmp_fasta_files):
        from pbi.query_utils import host_evidence_condition

        retriever, gen = self._generator(tmp_db, tmp_fasta_files)
        try:
            where = host_evidence_condition(["source_provided_unspecified"], alias="pha")
            positives = gen.conn.execute(
                f"SELECT Phage_ID, Host_ID FROM phage_host_associations pha WHERE {where}"
            ).fetchdf()
            assert ("phage_001", "host_002") not in set(
                zip(positives["Phage_ID"], positives["Host_ID"]))

            emitted = set()
            for fn in (gen.generate_random_negatives,
                       gen.generate_gc_based_negatives,
                       gen.generate_taxonomy_based_negatives):
                for s in range(20):
                    df = fn(positives, ratio=3.0, seed=s)
                    if len(df):
                        emitted.update(zip(df["Phage_ID"], df["Host_ID"]))
            assert emitted, "no negatives generated, test would be vacuous"
            assert ("phage_001", "host_002") not in emitted
        finally:
            retriever.close()
