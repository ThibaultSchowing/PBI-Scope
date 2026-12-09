#!/usr/bin/env python3
"""Source_DB must survive the host-resolution path and reach the database.

``Phage_ID`` is not globally unique: IMGVR and MetaVR share ``IMGVR_UViG_*``
identifiers (22,720 of them in the current release). Keying on ``Phage_ID``
alone merges two distinct phages, and those are exactly the records whose
upstream host evidence differs, so the mistake is systematic rather than random.
"""

import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "workflow" / "scripts" / "sequences"))
sys.path.insert(0, str(REPO_ROOT / "workflow" / "scripts" / "database"))

import download_host_genomes_robust as dhg  # noqa: E402
import create_duckdb  # noqa: E402
import create_host_status_report as chsr  # noqa: E402

SHARED_ID = "IMGVR_UViG_0001"


# ---------------------------------------------------------------------------
# Source_DB extraction from phage metadata rows
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "row, expected",
    [
        ({"Source_DB": "MetaVR"}, "MetaVR"),
        ({"source_db": "IMGVR"}, "IMGVR"),
        ({"Phage_Source": "GPD"}, "GPD"),          # upstream alias
        ({"Phage_source": "RefSeq"}, "RefSeq"),    # upstream alias
        ({"Source_DB": "  MetaVR  "}, "MetaVR"),   # trimmed
        ({"Source_DB": "nan"}, ""),                # pandas stringified NaN
        ({"Source_DB": None}, ""),
        ({}, ""),
    ],
)
def test_source_db_of_accepts_schema_aliases(row, expected):
    assert dhg._source_db_of(row) == expected


def test_source_db_of_prefers_canonical_over_alias():
    row = {"Source_DB": "MetaVR", "Phage_Source": "IMGVR"}
    assert dhg._source_db_of(row) == "MetaVR"


# ---------------------------------------------------------------------------
# Candidate generation keeps the two sources apart
# ---------------------------------------------------------------------------


def _resolver():
    """A resolver instance without running __init__ (needs network/config)."""
    return dhg.RobustHostGenomeDownloader.__new__(dhg.RobustHostGenomeDownloader)


def test_generate_candidates_carries_source_db():
    phage_df = pd.DataFrame(
        [
            {"Phage_ID": SHARED_ID, "Source_DB": "IMGVR", "Host": "Escherichia coli"},
            {"Phage_ID": SHARED_ID, "Source_DB": "MetaVR", "Host": "Bacillus subtilis"},
        ]
    )
    candidates = _resolver()._generate_candidates(phage_df)

    assert "Source_DB" in candidates.columns
    assert set(candidates["Source_DB"]) == {"IMGVR", "MetaVR"}
    # The shared identifier must yield two independent candidate rows.
    assert len(candidates) == 2
    by_source = dict(zip(candidates["Source_DB"], candidates["Host_Raw"]))
    assert by_source["IMGVR"] == "Escherichia coli"
    assert by_source["MetaVR"] == "Bacillus subtilis"


# ---------------------------------------------------------------------------
# The association view
# ---------------------------------------------------------------------------


def _db_with_links(links: pd.DataFrame) -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
    conn.register("links_src", links)
    conn.execute("CREATE TABLE dim_phage_host_links AS SELECT * FROM links_src")
    conn.execute(
        """
        CREATE TABLE dim_hosts AS
        SELECT * FROM (VALUES
            ('host_ec', 'Escherichia coli', 'GCF_000001'),
            ('host_bs', 'Bacillus subtilis', 'GCF_000002')
        ) AS t(Host_ID, Species_Name, Assembly_Accession)
        """
    )
    return conn


def test_view_exposes_source_db_and_keeps_shared_ids_distinct():
    links = pd.DataFrame(
        [
            {"Phage_ID": SHARED_ID, "Source_DB": "IMGVR", "Assembly_Accession": "GCF_000001"},
            {"Phage_ID": SHARED_ID, "Source_DB": "MetaVR", "Assembly_Accession": "GCF_000002"},
        ]
    )
    conn = _db_with_links(links)
    create_duckdb._create_phage_host_associations_view(conn)

    cols = [r[0] for r in conn.execute("DESCRIBE phage_host_associations").fetchall()]
    # Prefix, not equality: the key columns come first and later work appends
    # provenance columns to this same view (see test_host_provenance.py).
    assert cols[:3] == ["Phage_ID", "Source_DB", "Host_ID"]

    rows = conn.execute(
        "SELECT Phage_ID, Source_DB, Host_ID FROM phage_host_associations "
        "ORDER BY Source_DB"
    ).fetchall()
    assert rows == [
        (SHARED_ID, "IMGVR", "host_ec"),
        (SHARED_ID, "MetaVR", "host_bs"),
    ], "the two sources sharing an IMGVR_UViG_* id must stay separate rows"


def test_view_still_dedupes_within_one_source():
    links = pd.DataFrame(
        [
            {"Phage_ID": SHARED_ID, "Source_DB": "IMGVR", "Assembly_Accession": "GCF_000001"},
            {"Phage_ID": SHARED_ID, "Source_DB": "IMGVR", "Assembly_Accession": "GCF_000001"},
        ]
    )
    conn = _db_with_links(links)
    create_duckdb._create_phage_host_associations_view(conn)
    assert conn.execute("SELECT COUNT(*) FROM phage_host_associations").fetchone()[0] == 1


def test_view_is_empty_but_well_formed_without_link_tables():
    conn = duckdb.connect(":memory:")
    conn.execute(
        "CREATE TABLE dim_hosts AS SELECT * FROM (VALUES ('h', 's', 'a')) "
        "AS t(Host_ID, Species_Name, Assembly_Accession)"
    )
    create_duckdb._create_phage_host_associations_view(conn)

    cols = [r[0] for r in conn.execute("DESCRIBE phage_host_associations").fetchall()]
    assert cols[:3] == ["Phage_ID", "Source_DB", "Host_ID"]
    assert conn.execute("SELECT COUNT(*) FROM phage_host_associations").fetchone()[0] == 0


def test_view_unions_private_associations_with_their_source():
    links = pd.DataFrame(
        [{"Phage_ID": "pub_1", "Source_DB": "RefSeq", "Assembly_Accession": "GCF_000001"}]
    )
    conn = _db_with_links(links)
    conn.execute(
        """
        CREATE TABLE private_phage_host_associations AS
        SELECT * FROM (VALUES ('priv_1', 'host_bs', 'MyLab', 'private'))
        AS t(Phage_ID, Host_ID, Source_DB, source_type)
        """
    )
    create_duckdb._create_phage_host_associations_view(conn)

    rows = conn.execute(
        "SELECT Phage_ID, Source_DB, Host_ID FROM phage_host_associations ORDER BY Phage_ID"
    ).fetchall()
    assert rows == [("priv_1", "MyLab", "host_bs"), ("pub_1", "RefSeq", "host_ec")]


# ---------------------------------------------------------------------------
# The status report must not fan out across sources
# ---------------------------------------------------------------------------


def test_status_report_joins_on_the_composite_key(tmp_path, monkeypatch):
    """Without Source_DB in the join key this merge produces 4 rows, not 2."""
    candidates = pd.DataFrame(
        [
            {"Phage_ID": SHARED_ID, "Source_DB": "IMGVR", "Host_Raw": "Escherichia coli",
             "Host_Token": "Escherichia coli", "Token_Type": "species_name", "Token_Order": 1},
            {"Phage_ID": SHARED_ID, "Source_DB": "MetaVR", "Host_Raw": "Escherichia coli",
             "Host_Token": "Escherichia coli", "Token_Type": "species_name", "Token_Order": 1},
        ]
    )
    assemblies = pd.DataFrame(
        [
            {"Phage_ID": SHARED_ID, "Source_DB": "IMGVR", "Host_Token": "Escherichia coli",
             "Assembly_Accession": "GCF_000001", "Resolution_Source": "species_to_taxid_to_assembly",
             "Resolution_Rank": 1, "Confidence": 0.7, "Assembly_Level": "Complete Genome",
             "RefSeq_Category": "na", "Quality_Score": 1010, "Ambiguous": False,
             "Ambiguity_Reason": ""},
            {"Phage_ID": SHARED_ID, "Source_DB": "MetaVR", "Host_Token": "Escherichia coli",
             "Assembly_Accession": "GCF_000002", "Resolution_Source": "fallback",
             "Resolution_Rank": 1, "Confidence": 0.3, "Assembly_Level": "Scaffold",
             "RefSeq_Category": "na", "Quality_Score": 110, "Ambiguous": False,
             "Ambiguity_Reason": ""},
        ]
    )

    paths = {}
    for name, frame in (("candidates", candidates), ("assemblies", assemblies)):
        paths[name] = tmp_path / f"{name}.csv"
        frame.to_csv(paths[name], index=False)
    # Absent optional inputs: the report treats a missing path as "no data".
    for name in ("asm_meta", "qc_log"):
        paths[name] = tmp_path / f"{name}.csv"  # deliberately not created

    out = tmp_path / "host_status_report.csv"
    chsr.create_host_status_report(
        candidates_csv=str(paths["candidates"]),
        assemblies_csv=str(paths["assemblies"]),
        assembly_metadata_csv=str(paths["asm_meta"]),
        qc_log_csv=str(paths["qc_log"]),
        output_csv=str(out),
    )

    report = pd.read_csv(out)
    assert len(report) == 2, f"expected one row per source, got {len(report)}"
    got = dict(zip(report["Source_DB"], report["Assembly_Accession"]))
    assert got == {"IMGVR": "GCF_000001", "MetaVR": "GCF_000002"}


def test_status_report_summary_counts_records_on_the_composite_key():
    """The log used to print 'Total phages' on Phage_ID alone, merging the
    IMGVR and MetaVR records of a shared accession."""
    merged = pd.DataFrame({
        "Phage_ID": ["IMGVR_UViG_1", "IMGVR_UViG_1", "NC_1", "NC_1"],
        "Source_DB": ["IMGVR", "MetaVR", "RefSeq", "RefSeq"],
        "Resolution_Status": ["resolved", "unresolved", "resolved", "resolved"],
        "Download_Status": ["success", None, "success", "success"],
        "Assembly_Accession": ["GCF_1", None, "GCF_2", "GCF_3"],
        "index_status": ["indexed", None, "indexed", "already_indexed"],
    })
    summary = chsr.summarise_report(merged)
    assert summary["phage_records"] == 3
    assert summary["phage_records_resolved"] == 2
    assert summary["distinct_phage_ids"] == 2
    assert summary["assemblies_downloaded"] == 3
    assert summary["assemblies_indexed"] == 3
    assert summary["assemblies_rejected"] == 0
