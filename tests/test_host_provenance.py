#!/usr/bin/env python3
"""Host-provenance derivation, reconciliation and database integration.

The upstream snapshot distinguishes computationally predicted host annotations
(BLAST, DeepHost) from source-provided ones. It records **no** per-association
experimental evidence, so ``source_provided_unspecified`` must never be
presented as experimentally validated — several tests pin that wording.
"""

import csv
import gzip
import hashlib
import json
import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "workflow" / "scripts" / "preprocessing"))
sys.path.insert(0, str(REPO_ROOT / "workflow" / "scripts" / "database"))

import build_host_provenance_table as bhpt  # noqa: E402
import reconcile_host_provenance as rhp  # noqa: E402
import create_duckdb  # noqa: E402

SHARED_ID = "IMGVR_UViG_0001"

# (accession, source_database, host_raw, host_source_raw, host_evidence, host_method, exp_status)
ROWS = [
    ("NC_000001.1", "RefSeq", "Escherichia coli", "Given annotation",
     "source_provided_unspecified", "unspecified", "not_recorded"),
    ("NC_000002.1", "RefSeq", "Bacillus subtilis", "DeepHost",
     "predicted", "DeepHost", "not_recorded"),
    ("NC_000003.1", "GPD", "Escherichia coli", "BLAST",
     "predicted", "BLAST", "not_recorded"),
    ("NC_000004.1", "RefSeq", "-", "Given annotation",
     "missing", "", "not_applicable"),
    # The IMGVR/MetaVR collision: same accession, different evidence.
    (SHARED_ID, "IMG_VR", "Escherichia coli", "Given annotation",
     "source_provided_unspecified", "unspecified", "not_recorded"),
    (SHARED_ID, "MetaVR", "Escherichia coli", "DeepHost",
     "predicted", "DeepHost", "not_recorded"),
    # Our TYMEFLIES label maps onto this upstream name.
    ("TYME_0001", "TYMEFLIES_Viral", "Pseudomonas putida", "BLAST",
     "predicted", "BLAST", "not_recorded"),
]

SNAPSHOT = "2026-12-02"
HEADER = [
    "phagescope_record_id", "phage_accession", "source_database", "host_raw",
    "host", "host_source_raw", "host_evidence", "host_method",
    "experimental_evidence_status", "snapshot_date",
]
MISSING_TOKENS = {"", "-", "na", "n/a", "unknown", "none", "nan", "null", "unidentified"}


@pytest.fixture
def package(tmp_path):
    """A minimal but structurally faithful provenance package."""
    pkg = tmp_path / "phagescope-host-provenance-2026-12-02"
    pkg.mkdir()
    mapping = pkg / "phagescope_host_provenance_2026-12-02.tsv.gz"

    with gzip.open(mapping, "wt", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, delimiter="\t", lineterminator="\n")
        writer.writerow(HEADER)
        for i, (acc, src, host_raw, src_raw, ev, method, exp) in enumerate(ROWS, 1):
            screened = "" if host_raw.strip().lower() in MISSING_TOKENS else host_raw
            writer.writerow([i, acc, src, host_raw, screened, src_raw, ev, method,
                             exp, SNAPSHOT])

    digest = hashlib.sha256(mapping.read_bytes()).hexdigest()
    (pkg / "SHA256SUMS").write_text(f"{digest}  {mapping.name}\n", encoding="utf-8")

    counts = {}
    for row in ROWS:
        counts[row[4]] = counts.get(row[4], 0) + 1
    (pkg / "manifest.json").write_text(
        json.dumps({"record_count": len(ROWS), "evidence_counts": counts}),
        encoding="utf-8",
    )
    return pkg


@pytest.fixture
def provenance_parquet(package, tmp_path):
    out = tmp_path / "host_provenance.parquet"
    bhpt.derive(package, out)
    return out


# ---------------------------------------------------------------------------
# Derivation
# ---------------------------------------------------------------------------


def test_derivation_keeps_the_columns_we_need(provenance_parquet):
    cols = duckdb.sql(
        f"SELECT * FROM read_parquet('{provenance_parquet.as_posix()}') LIMIT 0"
    ).columns
    assert cols == list(bhpt.COLUMN_MAP.values())
    # host_raw is kept deliberately: it is what the host-agreement check uses.
    assert "Host_Raw" in cols
    assert "phagescope_record_id" not in cols


def test_derivation_writes_an_auditable_sidecar(package, tmp_path):
    out = tmp_path / "t.parquet"
    sidecar = bhpt.derive(package, out)

    assert sidecar["row_count"] == len(ROWS)
    assert sidecar["upstream_checksum_verified"] is True
    assert sidecar["upstream_manifest_reconciled"] is True
    assert sidecar["snapshot_dates"] == [SNAPSHOT]
    mapping = next(package.glob(bhpt.MAPPING_GLOB))
    assert sidecar["upstream_sha256"] == hashlib.sha256(mapping.read_bytes()).hexdigest()
    assert json.loads(out.with_suffix(".parquet.json").read_text())["row_count"] == len(ROWS)


def test_derivation_refuses_a_tampered_package(package, tmp_path):
    mapping = next(package.glob(bhpt.MAPPING_GLOB))
    with gzip.open(mapping, "at", encoding="utf-8") as fh:
        fh.write("999\tEVIL\tRefSeq\tx\tx\tGiven annotation\tpredicted\tx\tx\t2026-12-02\n")
    with pytest.raises(SystemExit, match="Checksum mismatch"):
        bhpt.derive(package, tmp_path / "t.parquet")


def test_derivation_refuses_counts_that_disagree_with_the_manifest(package, tmp_path):
    (package / "manifest.json").write_text(
        json.dumps({"record_count": 999999}), encoding="utf-8"
    )
    with pytest.raises(SystemExit, match="disagrees with the upstream manifest"):
        bhpt.derive(package, tmp_path / "t.parquet")


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------


def _metadata(tmp_path, rows):
    path = tmp_path / "merged_phage_metadata.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


def _reconcile(tmp_path, provenance_parquet, rows, **kw):
    out = tmp_path / "recon.csv"
    summary = rhp.reconcile(
        metadata_csv=_metadata(tmp_path, rows),
        provenance_parquet=provenance_parquet,
        output_csv=out,
        summary_json=tmp_path / "recon.summary.json",
        **kw,
    )
    return pd.read_csv(out, keep_default_na=False), summary


def test_reconciliation_applies_both_source_aliases(tmp_path, provenance_parquet):
    """Our labels IMGVR and TYMEFLIES differ from the upstream spellings."""
    rows = [
        {"Phage_ID": SHARED_ID, "Source_DB": "IMGVR", "Host": "Escherichia coli"},
        {"Phage_ID": "TYME_0001", "Source_DB": "TYMEFLIES", "Host": "Pseudomonas putida"},
    ]
    table, summary = _reconcile(tmp_path, provenance_parquet, rows)
    assert list(table["Provenance_Match_Status"]) == ["matched", "matched"]
    assert summary["aliases_applied"] == rhp.SOURCE_ALIASES


def test_reconciliation_separates_the_imgvr_metavr_collision(tmp_path, provenance_parquet):
    """The same accession must get different evidence per source."""
    rows = [
        {"Phage_ID": SHARED_ID, "Source_DB": "IMGVR", "Host": "Escherichia coli"},
        {"Phage_ID": SHARED_ID, "Source_DB": "MetaVR", "Host": "Escherichia coli"},
    ]
    table, _ = _reconcile(tmp_path, provenance_parquet, rows)
    got = dict(zip(table["Source_DB"], table["Host_Evidence"]))
    assert got == {
        "IMGVR": "source_provided_unspecified",
        "MetaVR": "predicted",
    }, "joining on accession alone would give both rows the same evidence"


@pytest.mark.parametrize(
    "row, expected",
    [
        ({"Phage_ID": "NC_000001.1", "Source_DB": "RefSeq", "Host": "Escherichia coli"},
         "matched"),
        ({"Phage_ID": "NC_000001.1", "Source_DB": "RefSeq", "Host": "Wrong host"},
         "host_mismatch"),
        ({"Phage_ID": "NOPE", "Source_DB": "RefSeq", "Host": "Escherichia coli"},
         "not_found"),
        ({"Phage_ID": "", "Source_DB": "RefSeq", "Host": "Escherichia coli"},
         "missing_key"),
        ({"Phage_ID": "NC_000001.1", "Source_DB": "", "Host": "Escherichia coli"},
         "missing_key"),
    ],
)
def test_reconciliation_match_statuses(tmp_path, provenance_parquet, row, expected):
    table, _ = _reconcile(tmp_path, provenance_parquet, [row])
    assert table.loc[0, "Provenance_Match_Status"] == expected


def test_unmatched_rows_carry_no_evidence(tmp_path, provenance_parquet):
    """Unmatched rows must not be counted as predicted, source-provided or missing."""
    rows = [
        {"Phage_ID": "NOPE", "Source_DB": "RefSeq", "Host": "Escherichia coli"},
        {"Phage_ID": "NC_000001.1", "Source_DB": "RefSeq", "Host": "Wrong host"},
    ]
    table, summary = _reconcile(tmp_path, provenance_parquet, rows)
    assert set(table["Host_Evidence"]) == {""}
    assert set(table["Host_Method"]) == {""}
    assert set(table["Experimental_Evidence_Status"]) == {""}
    # Evidence counts are over matched rows only.
    assert summary["evidence_counts_matched_only"] == {}
    assert summary["matched_rows"] == 0


def test_reconciliation_preserves_row_count_and_order(tmp_path, provenance_parquet):
    rows = [
        {"Phage_ID": "NC_000003.1", "Source_DB": "GPD", "Host": "Escherichia coli"},
        {"Phage_ID": "NC_000001.1", "Source_DB": "RefSeq", "Host": "Escherichia coli"},
        {"Phage_ID": "NC_000001.1", "Source_DB": "RefSeq", "Host": "Escherichia coli"},
    ]
    table, summary = _reconcile(tmp_path, provenance_parquet, rows)
    assert summary["input_rows"] == 3
    assert len(table) == 3, "repeated input rows stay repeated"
    assert list(table["Phage_ID"]) == sorted(table["Phage_ID"])


def test_missing_host_is_evidence_missing_not_unmatched(tmp_path, provenance_parquet):
    """A placeholder host matches and is labelled missing, not not_found."""
    rows = [{"Phage_ID": "NC_000004.1", "Source_DB": "RefSeq", "Host": "-"}]
    table, _ = _reconcile(tmp_path, provenance_parquet, rows)
    assert table.loc[0, "Provenance_Match_Status"] == "matched"
    assert table.loc[0, "Host_Evidence"] == "missing"
    assert table.loc[0, "Experimental_Evidence_Status"] == "not_applicable"


def test_no_matched_row_claims_experimental_evidence(tmp_path, provenance_parquet):
    """The snapshot records no experimental evidence; nothing may imply otherwise."""
    rows = [{"Phage_ID": acc, "Source_DB": src.replace("IMG_VR", "IMGVR")
             .replace("TYMEFLIES_Viral", "TYMEFLIES"), "Host": host}
            for acc, src, host, *_ in ROWS]
    table, summary = _reconcile(tmp_path, provenance_parquet, rows)
    assert set(table["Experimental_Evidence_Status"]) <= {
        "not_recorded", "not_applicable", ""
    }
    assert "experimental" not in set(table["Host_Evidence"])
    assert set(summary["evidence_counts_matched_only"]) <= {
        "predicted", "source_provided_unspecified", "missing"
    }


# ---------------------------------------------------------------------------
# The source-coverage guard
# ---------------------------------------------------------------------------


def test_guard_fails_on_an_unmappable_source(tmp_path, provenance_parquet):
    """A label with no upstream counterpart is a missing alias, not a data gap."""
    rows = [{"Phage_ID": "x", "Source_DB": "BRAND_NEW", "Host": "Escherichia coli"}]
    with pytest.raises(SystemExit, match="do not exist in the provenance snapshot"):
        _reconcile(tmp_path, provenance_parquet, rows)


def test_guard_writes_no_partial_output(tmp_path, provenance_parquet):
    rows = [{"Phage_ID": "x", "Source_DB": "BRAND_NEW", "Host": "Escherichia coli"}]
    with pytest.raises(SystemExit):
        _reconcile(tmp_path, provenance_parquet, rows)
    assert not (tmp_path / "recon.csv").exists()


def test_guard_can_be_overridden_for_a_real_gap(tmp_path, provenance_parquet):
    rows = [{"Phage_ID": "x", "Source_DB": "BRAND_NEW", "Host": "Escherichia coli"}]
    table, _ = _reconcile(
        tmp_path, provenance_parquet, rows, allow_absent={"BRAND_NEW"}
    )
    assert table.loc[0, "Provenance_Match_Status"] == "not_found"


def test_guard_would_have_caught_the_tymeflies_alias_gap(tmp_path, provenance_parquet,
                                                         monkeypatch):
    """Regression guard for the bug the upstream reference reconciler has."""
    monkeypatch.setattr(rhp, "SOURCE_ALIASES", {"imgvr": "IMG_VR"})
    rows = [{"Phage_ID": "TYME_0001", "Source_DB": "TYMEFLIES",
             "Host": "Pseudomonas putida"}]
    with pytest.raises(SystemExit, match="TYMEFLIES"):
        _reconcile(tmp_path, provenance_parquet, rows)


# ---------------------------------------------------------------------------
# Database integration
# ---------------------------------------------------------------------------


def _db(tmp_path, provenance_parquet, *, with_provenance=True, with_private=False):
    conn = duckdb.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE dim_hosts AS SELECT * FROM (VALUES
            ('host_ec', 'Escherichia coli', 'GCF_000001'),
            ('host_bs', 'Bacillus subtilis', 'GCF_000002')
        ) AS t(Host_ID, Species_Name, Assembly_Accession)
        """
    )
    conn.execute(
        """
        CREATE TABLE dim_phage_host_links AS SELECT * FROM (VALUES
            ('NC_000001.1', 'RefSeq', 'GCF_000001'),
            ('NC_000002.1', 'RefSeq', 'GCF_000002'),
            ('IMGVR_UViG_0001', 'IMGVR', 'GCF_000001'),
            ('IMGVR_UViG_0001', 'MetaVR', 'GCF_000002')
        ) AS t(Phage_ID, Source_DB, Assembly_Accession)
        """
    )
    if with_private:
        conn.execute(
            """
            CREATE TABLE private_phage_host_associations AS SELECT * FROM (VALUES
                ('lab_phage_1', 'host_bs', 'MyLab', 'private')
            ) AS t(Phage_ID, Host_ID, Source_DB, source_type)
            """
        )
    if with_provenance:
        rows = [
            {"Phage_ID": "NC_000001.1", "Source_DB": "RefSeq",
             "Host_Evidence": "source_provided_unspecified", "Host_Method": "unspecified",
             "Experimental_Evidence_Status": "not_recorded",
             "Provenance_Match_Status": "matched", "Provenance_Snapshot_Date": SNAPSHOT},
            {"Phage_ID": "NC_000002.1", "Source_DB": "RefSeq",
             "Host_Evidence": "predicted", "Host_Method": "DeepHost",
             "Experimental_Evidence_Status": "not_recorded",
             "Provenance_Match_Status": "matched", "Provenance_Snapshot_Date": SNAPSHOT},
            {"Phage_ID": SHARED_ID, "Source_DB": "IMGVR",
             "Host_Evidence": "source_provided_unspecified", "Host_Method": "unspecified",
             "Experimental_Evidence_Status": "not_recorded",
             "Provenance_Match_Status": "matched", "Provenance_Snapshot_Date": SNAPSHOT},
            {"Phage_ID": SHARED_ID, "Source_DB": "MetaVR",
             "Host_Evidence": "predicted", "Host_Method": "DeepHost",
             "Experimental_Evidence_Status": "not_recorded",
             "Provenance_Match_Status": "matched", "Provenance_Snapshot_Date": SNAPSHOT},
        ]
        csv_path = tmp_path / "recon_for_db.csv"
        pd.DataFrame(rows).to_csv(csv_path, index=False)
        assert create_duckdb._create_host_provenance_table(conn, str(csv_path)) == 4
    create_duckdb._create_phage_host_associations_view(conn)
    return conn


def test_view_exposes_evidence_columns(tmp_path, provenance_parquet):
    conn = _db(tmp_path, provenance_parquet)
    cols = [r[0] for r in conn.execute("DESCRIBE phage_host_associations").fetchall()]
    # Phage_Source_DB is appended, not inserted: the view's contract is that
    # the key columns come first and later work adds to the tail.
    assert cols == ["Phage_ID", "Source_DB", "Host_ID", "Host_Evidence",
                    "Host_Method", "Provenance_Match_Status", "Phage_Source_DB"]


def test_view_gives_shared_accession_its_per_source_evidence(tmp_path, provenance_parquet):
    conn = _db(tmp_path, provenance_parquet)
    rows = conn.execute(
        "SELECT Source_DB, Host_Evidence FROM phage_host_associations "
        f"WHERE Phage_ID = '{SHARED_ID}' ORDER BY Source_DB"
    ).fetchall()
    assert rows == [("IMGVR", "source_provided_unspecified"), ("MetaVR", "predicted")]


def test_filtering_out_predicted_hosts_works_from_the_view(tmp_path, provenance_parquet):
    conn = _db(tmp_path, provenance_parquet)
    kept = conn.execute(
        "SELECT Phage_ID, Source_DB FROM phage_host_associations "
        "WHERE Host_Evidence <> 'predicted' ORDER BY Phage_ID, Source_DB"
    ).fetchall()
    assert kept == [(SHARED_ID, "IMGVR"), ("NC_000001.1", "RefSeq")]


def test_view_left_joins_so_unmatched_phages_keep_their_association(tmp_path,
                                                                    provenance_parquet):
    """A phage absent from the provenance table must not vanish from the view."""
    conn = _db(tmp_path, provenance_parquet)
    conn.execute(
        "INSERT INTO dim_phage_host_links VALUES ('NC_999999.9', 'RefSeq', 'GCF_000001')"
    )
    create_duckdb._create_phage_host_associations_view(conn)
    row = conn.execute(
        "SELECT Host_ID, Host_Evidence FROM phage_host_associations "
        "WHERE Phage_ID = 'NC_999999.9'"
    ).fetchall()
    assert row == [("host_ec", None)]


def test_private_associations_are_labelled_distinctly(tmp_path, provenance_parquet):
    """Private pairs are user-vouched, not 'source provided with unspecified evidence'."""
    conn = _db(tmp_path, provenance_parquet, with_private=True)
    row = conn.execute(
        "SELECT Host_Evidence, Host_Method, Provenance_Match_Status "
        "FROM phage_host_associations WHERE Phage_ID = 'lab_phage_1'"
    ).fetchall()
    assert row == [("private_user_supplied", "user_supplied", "not_applicable_private")]


def test_view_without_provenance_still_has_the_columns(tmp_path, provenance_parquet):
    """Builds without the snapshot must keep every consumer query valid."""
    conn = _db(tmp_path, provenance_parquet, with_provenance=False)
    cols = [r[0] for r in conn.execute("DESCRIBE phage_host_associations").fetchall()]
    # Phage_Source_DB is appended, not inserted: the view's contract is that
    # the key columns come first and later work adds to the tail.
    assert cols == ["Phage_ID", "Source_DB", "Host_ID", "Host_Evidence",
                    "Host_Method", "Provenance_Match_Status", "Phage_Source_DB"]
    assert conn.execute(
        "SELECT COUNT(*) FROM phage_host_associations WHERE Host_Evidence IS NULL"
    ).fetchone()[0] == 4


def test_provenance_table_absent_is_not_an_error(tmp_path):
    conn = duckdb.connect(":memory:")
    assert create_duckdb._create_host_provenance_table(conn, "") == 0
    assert create_duckdb._create_host_provenance_table(
        conn, str(tmp_path / "nope.csv")
    ) == 0
    assert not create_duckdb._table_exists(conn, "dim_host_provenance")


# ---------------------------------------------------------------------------
# The host_evidence filter exposed to pbi consumers
# ---------------------------------------------------------------------------

sys.path.insert(0, str(REPO_ROOT / "src"))
from pbi.query_utils import (  # noqa: E402
    HOST_EVIDENCE_VALUES,
    host_evidence_condition,
    require_host_provenance,
)


def test_no_filter_by_default():
    """Default must keep every pair: silently dropping 60% of the data on
    upgrade would break every existing notebook."""
    assert host_evidence_condition(None) is None
    assert host_evidence_condition([]) is None


def test_filter_builds_an_in_condition():
    cond = host_evidence_condition(["source_provided_unspecified"])
    assert cond == "pha.Host_Evidence IN ('source_provided_unspecified')"
    cond = host_evidence_condition(
        ["source_provided_unspecified", "private_user_supplied"], alias="a"
    )
    assert cond == (
        "a.Host_Evidence IN ('source_provided_unspecified', 'private_user_supplied')"
    )


def test_filter_deduplicates_preserving_order():
    cond = host_evidence_condition(["missing", "predicted", "missing"])
    assert cond == "pha.Host_Evidence IN ('missing', 'predicted')"


def test_there_is_no_experimental_category():
    """The snapshot records no experimental evidence, so no such value exists."""
    assert "experimental" not in HOST_EVIDENCE_VALUES
    with pytest.raises(ValueError, match="no 'experimental' category"):
        host_evidence_condition(["experimental"])


def test_unknown_value_raises_rather_than_matching_nothing():
    with pytest.raises(ValueError, match="Unknown host_evidence value"):
        host_evidence_condition(["Predicted"])  # wrong case
    with pytest.raises(ValueError, match="Unknown host_evidence value"):
        host_evidence_condition(["source_provided"])  # truncated


def test_filter_is_usable_against_the_real_view(tmp_path, provenance_parquet):
    conn = _db(tmp_path, provenance_parquet)
    cond = host_evidence_condition(
        ["source_provided_unspecified", "private_user_supplied"]
    )
    rows = conn.execute(
        f"SELECT Phage_ID, Source_DB FROM phage_host_associations pha "
        f"WHERE {cond} ORDER BY Phage_ID, Source_DB"
    ).fetchall()
    assert rows == [(SHARED_ID, "IMGVR"), ("NC_000001.1", "RefSeq")]


def test_require_host_provenance_guards_a_db_without_it(tmp_path, provenance_parquet):
    """Filtering a provenance-less database would return nothing; fail instead."""
    conn = _db(tmp_path, provenance_parquet, with_provenance=False)
    with pytest.raises(ValueError, match="no dim_host_provenance table"):
        require_host_provenance(conn)


def test_require_host_provenance_passes_when_present(tmp_path, provenance_parquet):
    conn = _db(tmp_path, provenance_parquet)
    require_host_provenance(conn)  # must not raise
