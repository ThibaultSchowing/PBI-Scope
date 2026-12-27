#!/usr/bin/env python3
"""The streaming datasets must yield a whole host genome, not one contig.

Both dataset classes read a host genome by hand — ``fasta_obj[keys[0]]`` — rather
than through :func:`pbi.fasta_utils.assemble_genome`. That returned **the first
contig in file order**: not the assembly, and not even the longest contig, with
no parameter to ask for anything else and no warning that it had happened. On a
complete genome it is the whole genome, because there is only one contig; on a
draft assembly it was a fraction of one, and 106,742 of 1,252,358 public links
have a Scaffold or Contig host.

The fixture is built so the three behaviours are *distinguishable*: the first
contig in file order is deliberately not the longest, so a test cannot pass by
accident if the order fix regresses while the mode fix holds.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from pbi.streaming_dataset import (  # noqa: E402
    HOST_CONTIG_MODES,
    PhageHostIndexedDataset,
    PhageHostStreamingDataset,
)

# File order: A (4) then B (12) then C (4). Longest is B, which is NOT first.
CONTIG_A = "AAAA"
CONTIG_B = "GGGGGGGGGGGG"
CONTIG_C = "TTTT"
WHOLE_ASSEMBLY = CONTIG_B + CONTIG_A + CONTIG_C  # length_desc, key ascending
HOST_ID = "GCF_TEST_0001"

DATASET_CLASSES = pytest.mark.parametrize(
    "cls", [PhageHostStreamingDataset, PhageHostIndexedDataset], ids=lambda c: c.__name__
)


def _make_db(path: Path) -> None:
    """A database with just enough shape for ``_load_metadata`` to run.

    ``PhageHostIndexedDataset`` builds its row index in ``__init__``, so unlike
    the streaming class it cannot be constructed against a placeholder file.
    """
    import duckdb

    conn = duckdb.connect(str(path))
    conn.execute(
        "CREATE TABLE fact_phages (Phage_ID VARCHAR, Source_DB VARCHAR, Length BIGINT, "
        "GC_content DOUBLE, Taxonomy VARCHAR, Completeness VARCHAR, Lifestyle VARCHAR, "
        "Cluster VARCHAR, Subcluster VARCHAR)"
    )
    conn.execute(
        "CREATE TABLE dim_hosts (Host_ID VARCHAR, Species_Name VARCHAR, Assembly_Level VARCHAR, "
        "Genome_Length BIGINT, GC_Content DOUBLE, RefSeq_Category VARCHAR)"
    )
    conn.execute(
        "CREATE TABLE phage_host_associations (Phage_ID VARCHAR, Host_ID VARCHAR, Source_DB VARCHAR)"
    )
    conn.execute("INSERT INTO fact_phages VALUES ('PHAGE_1', 'TEST', 8, 50.0, '', '', '', '', '')")
    conn.execute(f"INSERT INTO dim_hosts VALUES ('{HOST_ID}', 'Testus bacterius', 'Contig', 20, 40.0, '')")
    conn.execute(f"INSERT INTO phage_host_associations VALUES ('PHAGE_1', '{HOST_ID}', 'TEST')")
    conn.close()


@pytest.fixture
def build(tmp_path):
    """Return a factory making a dataset over one three-contig host."""
    db_path = tmp_path / "db.duckdb"
    _make_db(db_path)

    phage_fasta = tmp_path / "phages.fasta"
    phage_fasta.write_text(">PHAGE_1\nACGTACGT\n")

    host_fasta = tmp_path / f"{HOST_ID}.fna"
    host_fasta.write_text(
        f">contig_A len4\n{CONTIG_A}\n>contig_B len12\n{CONTIG_B}\n>contig_C len4\n{CONTIG_C}\n"
    )

    mapping = tmp_path / "host_mapping.json"
    mapping.write_text(json.dumps({HOST_ID: str(host_fasta)}))

    def _build(cls, **kwargs):
        return cls(
            db_path=str(db_path),
            phage_fasta_path=str(phage_fasta),
            host_mapping_path=str(mapping),
            **kwargs,
        )

    return _build


@DATASET_CLASSES
def test_default_returns_the_whole_assembly(build, cls):
    ds = build(cls)
    seq = ds._get_host_sequence_safe(HOST_ID)

    assert len(seq) == len(WHOLE_ASSEMBLY) == 20
    assert seq == WHOLE_ASSEMBLY
    for contig in (CONTIG_A, CONTIG_B, CONTIG_C):
        assert contig in seq, "every contig of the assembly must be present"
    ds.close()


@DATASET_CLASSES
def test_the_old_behaviour_is_gone(build, cls):
    """Guards the exact defect: contig 0 in file order, 4 of 20 bases."""
    ds = build(cls)
    seq = ds._get_host_sequence_safe(HOST_ID)

    assert seq != CONTIG_A, "returned the first contig in file order"
    assert len(seq) > len(CONTIG_A)
    ds.close()


@DATASET_CLASSES
def test_first_is_available_and_means_the_longest(build, cls):
    """Opting out gives the *longest* contig, matching get_host_sequence.

    The old hand-rolled read gave file order, so even a caller who wanted one
    contig got an arbitrary one.
    """
    ds = build(cls, host_contig_mode="first")
    seq = ds._get_host_sequence_safe(HOST_ID)

    assert seq == CONTIG_B
    assert seq != CONTIG_A, "'first' must mean longest, not first in the file"
    ds.close()


@DATASET_CLASSES
def test_an_unknown_mode_is_refused_at_construction(build, cls):
    """Not mid-epoch, hours into a training run."""
    with pytest.raises(ValueError, match="host_contig_mode"):
        build(cls, host_contig_mode="longest")


@DATASET_CLASSES
def test_both_classes_agree_on_the_same_host(build, cls):
    """Swapping streaming for indexed access must not change the sequence."""
    ds = build(cls)
    seq = ds._get_host_sequence_safe(HOST_ID)
    ds.close()

    other = PhageHostIndexedDataset if cls is PhageHostStreamingDataset else PhageHostStreamingDataset
    ds2 = build(other)
    assert seq == ds2._get_host_sequence_safe(HOST_ID)
    ds2.close()


def test_a_single_contig_host_is_unaffected(build, tmp_path):
    """Complete genomes are most public hosts, and nothing changes for them."""
    host = tmp_path / "GCF_SINGLE.fna"
    host.write_text(">chr\nACGTACGTAC\n")
    mapping = tmp_path / "single_mapping.json"
    mapping.write_text(json.dumps({"GCF_SINGLE": str(host)}))

    ds = PhageHostStreamingDataset(
        db_path=str(tmp_path / "db.duckdb"),
        phage_fasta_path=str(tmp_path / "phages.fasta"),
        host_mapping_path=str(mapping),
    )
    assert ds._get_host_sequence_safe("GCF_SINGLE") == "ACGTACGTAC"

    ds_first = PhageHostStreamingDataset(
        db_path=str(tmp_path / "db.duckdb"),
        phage_fasta_path=str(tmp_path / "phages.fasta"),
        host_mapping_path=str(mapping),
        host_contig_mode="first",
    )
    assert ds_first._get_host_sequence_safe("GCF_SINGLE") == "ACGTACGTAC"
    ds.close()
    ds_first.close()


def test_the_accepted_modes_are_the_documented_ones():
    assert HOST_CONTIG_MODES == ("concat", "first")


@pytest.mark.parametrize(
    "factory", ["create_streaming_dataset", "create_indexed_dataset"]
)
def test_the_retriever_factories_forward_the_mode(factory):
    """The factories are the documented way to build these datasets.

    A dataset parameter the factory does not accept is unreachable for anyone
    following the guide, so the signature check on the classes alone is not
    enough — both ends have to agree.
    """
    import inspect

    from pbi.sequence_retrieval import SequenceRetriever

    func = getattr(SequenceRetriever, factory)
    params = inspect.signature(func).parameters
    assert "host_contig_mode" in params, f"{factory} cannot set the host contig mode"
    assert params["host_contig_mode"].default == "concat"

    source = inspect.getsource(func)
    assert "host_contig_mode=host_contig_mode" in source, (
        f"{factory} accepts host_contig_mode but does not pass it on"
    )


@DATASET_CLASSES
def test_an_empty_fasta_still_reports_rather_than_crashes(build, cls, tmp_path, caplog):
    """assemble_genome raises KeyError on an empty file; the guard runs first."""
    empty = tmp_path / "GCF_EMPTY.fna"
    empty.write_text("")
    mapping = tmp_path / "empty_mapping.json"
    mapping.write_text(json.dumps({"GCF_EMPTY": str(empty)}))

    ds = cls(
        db_path=str(tmp_path / "db.duckdb"),
        phage_fasta_path=str(tmp_path / "phages.fasta"),
        host_mapping_path=str(mapping),
    )
    assert ds._get_host_sequence_safe("GCF_EMPTY") == ""
    ds.close()
