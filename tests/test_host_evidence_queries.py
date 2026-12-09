"""The ``host_evidence`` filter on the query methods, the REST API and APIClient.

``test_host_provenance.py`` covers the SQL condition itself and the streaming
datasets. This file covers the other consumer paths, which must behave the
same way:

* ``SequenceRetriever.get_phage_host_pairs`` / ``get_phage_host_pairs_iterator``
  and ``get_phage_host_metadata`` take ``host_evidence`` and AND it onto any
  user WHERE clause;
* all three return ``Host_Evidence`` and ``Host_Method`` columns — as NULLs on a
  database built before provenance existed, so old databases keep working;
* filtering a database without provenance fails loudly instead of returning an
  empty frame;
* ``/phage-host-pairs`` and ``/phage-host-metadata`` accept repeated
  ``host_evidence`` parameters and answer 400 for bad input;
* ``APIClient`` forwards the filter.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import duckdb
import pandas as pd
import pytest
from pyfaidx import Fasta

from pbi.query_utils import (
    add_host_evidence_filter,
    association_evidence_columns,
    association_phage_join,
)
from pbi.sequence_retrieval import SequenceRetriever

# Three public phages, one per evidence category, plus one private phage.
PHAGES = [
    # Phage_ID, Source_DB, source_type, Host_ID, Host_Evidence, Host_Method
    ("PH_SRC", "RefSeq", "phagescope", "HOST_A", "source_provided_unspecified", "unspecified"),
    ("PH_PRED", "RefSeq", "phagescope", "HOST_B", "predicted", "DeepHost"),
    ("PH_MISS", "GPD", "phagescope", "HOST_A", "missing", None),
    ("PH_PRIV", "MyLab", "private", "HOST_B", "private_user_supplied", "user_supplied"),
]


def _write_fasta(path: Path, records: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f">{k}\n{v}\n" for k, v in records.items()), encoding="utf-8")
    Fasta(str(path), rebuild=True)


def _build(tmp_path: Path, *, with_provenance: bool = True) -> SequenceRetriever:
    """A tiny database + FASTA set the real SequenceRetriever can open.

    ``with_provenance=False`` reproduces a database built before host
    provenance existed: ``phage_host_associations`` has no evidence columns and
    there is no ``dim_host_provenance`` table.
    """
    phage_fasta = tmp_path / "all_phages.fasta"
    _write_fasta(phage_fasta, {p[0]: "ACGT" * 5 for p in PHAGES})
    protein_fasta = tmp_path / "all_proteins.fasta"
    _write_fasta(protein_fasta, {"PROT_1": "MKKL"})
    host_paths = {}
    for host in ("HOST_A", "HOST_B"):
        path = tmp_path / "hosts" / f"{host}.fna"
        _write_fasta(path, {host: "GGCC" * 5})
        host_paths[host] = str(path)
    host_mapping = tmp_path / "host_fasta_mapping.json"
    host_mapping.write_text(json.dumps(host_paths), encoding="utf-8")

    db_path = tmp_path / "test.duckdb"
    conn = duckdb.connect(str(db_path))
    conn.execute(
        """CREATE TABLE fact_phages (
            Phage_ID VARCHAR, Source_DB VARCHAR, Length INTEGER, GC_content DOUBLE,
            Taxonomy VARCHAR, Completeness VARCHAR, Host VARCHAR, Lifestyle VARCHAR,
            Cluster VARCHAR, Subcluster VARCHAR, source_type VARCHAR)"""
    )
    conn.execute(
        """CREATE TABLE dim_hosts (
            Host_ID VARCHAR, Species_Name VARCHAR, Strain_Name VARCHAR,
            Assembly_Accession VARCHAR, Assembly_Level VARCHAR, Genome_Length BIGINT,
            GC_Content DOUBLE, RefSeq_Category VARCHAR, Source VARCHAR)"""
    )
    conn.execute(
        "INSERT INTO dim_hosts VALUES "
        "('HOST_A', 'Escherichia coli', NULL, 'GCF_1', 'Complete Genome', 20, 0.5, NULL, 'assembly_resolver'), "
        "('HOST_B', 'Bacillus subtilis', NULL, 'GCF_2', 'Complete Genome', 20, 0.5, NULL, 'assembly_resolver')"
    )
    for phage_id, source_db, source_type, *_ in PHAGES:
        conn.execute(
            "INSERT INTO fact_phages VALUES (?, ?, 20, 0.5, NULL, NULL, NULL, NULL, NULL, NULL, ?)",
            [phage_id, source_db, source_type],
        )

    if with_provenance:
        conn.execute(
            """CREATE TABLE phage_host_associations (
                Phage_ID VARCHAR, Source_DB VARCHAR, Host_ID VARCHAR,
                Host_Evidence VARCHAR, Host_Method VARCHAR,
                Provenance_Match_Status VARCHAR)"""
        )
        conn.execute(
            "CREATE TABLE dim_host_provenance (Phage_ID VARCHAR, Source_DB VARCHAR)"
        )
        for phage_id, source_db, _, host_id, evidence, method in PHAGES:
            conn.execute(
                "INSERT INTO phage_host_associations VALUES (?, ?, ?, ?, ?, 'matched')",
                [phage_id, source_db, host_id, evidence, method],
            )
    else:
        conn.execute(
            "CREATE TABLE phage_host_associations (Phage_ID VARCHAR, Host_ID VARCHAR)"
        )
        for phage_id, _, _, host_id, *_ in PHAGES:
            conn.execute("INSERT INTO phage_host_associations VALUES (?, ?)", [phage_id, host_id])
    conn.close()

    return SequenceRetriever(
        str(db_path),
        str(phage_fasta),
        str(protein_fasta),
        host_mapping_path=str(host_mapping),
        preload=False,
    )


@pytest.fixture
def retriever(tmp_path):
    r = _build(tmp_path)
    yield r
    r.close()


@pytest.fixture
def old_retriever(tmp_path):
    r = _build(tmp_path / "old", with_provenance=False)
    yield r
    r.close()


TRUSTED = ["source_provided_unspecified", "private_user_supplied"]


# ---------------------------------------------------------------------------
# query_utils helpers
# ---------------------------------------------------------------------------


def test_add_filter_is_a_no_op_without_values():
    conn = duckdb.connect(":memory:")
    assert add_host_evidence_filter(conn, "x = 1", None) == "x = 1"
    assert add_host_evidence_filter(conn, None, []) is None


def test_add_filter_parenthesises_the_user_clause(retriever):
    """An OR in the user's clause must not let excluded evidence back in."""
    cond = add_host_evidence_filter(retriever.conn, "a = 1 OR b = 2", ["predicted"])
    assert cond == "(a = 1 OR b = 2) AND pha.Host_Evidence IN ('predicted')"


def test_evidence_columns_fall_back_to_nulls_on_an_old_database(old_retriever):
    assert association_evidence_columns(old_retriever.conn) == (
        "NULL::VARCHAR AS Host_Evidence, NULL::VARCHAR AS Host_Method"
    )


# ---------------------------------------------------------------------------
# SequenceRetriever methods
# ---------------------------------------------------------------------------


def test_metadata_without_filter_keeps_every_pair_and_shows_evidence(retriever):
    df = retriever.get_phage_host_metadata()
    assert sorted(df["Phage_ID"]) == sorted(p[0] for p in PHAGES)
    got = dict(zip(df["Phage_ID"], df["Host_Evidence"]))
    assert got == {p[0]: p[4] for p in PHAGES}
    assert "Host_Method" in df.columns


def test_metadata_filter_excludes_predictions(retriever):
    df = retriever.get_phage_host_metadata(host_evidence=TRUSTED)
    assert sorted(df["Phage_ID"]) == ["PH_PRIV", "PH_SRC"]
    assert set(df["Host_Evidence"]) == set(TRUSTED)


def test_metadata_filter_combines_with_a_where_clause(retriever):
    df = retriever.get_phage_host_metadata(
        where_clause="h.Host_ID = 'HOST_B' OR h.Host_ID = 'HOST_A'",
        host_evidence=["predicted"],
    )
    assert list(df["Phage_ID"]) == ["PH_PRED"]


def test_pairs_filter_returns_sequences_only_for_kept_pairs(retriever):
    df = retriever.get_phage_host_pairs(host_evidence=["source_provided_unspecified"])
    assert list(df["Phage_ID"]) == ["PH_SRC"]
    assert df.iloc[0]["Host_Evidence"] == "source_provided_unspecified"
    assert df.iloc[0]["Phage_Sequence"] == "ACGT" * 5


def test_pairs_without_filter_are_unchanged(retriever):
    df = retriever.get_phage_host_pairs()
    assert len(df) == len(PHAGES)


def test_iterator_applies_the_filter(retriever):
    batches = list(
        retriever.get_phage_host_pairs_iterator(batch_size=1, host_evidence=TRUSTED)
    )
    ids = sorted(i for b in batches for i in b["Phage_ID"])
    assert ids == ["PH_PRIV", "PH_SRC"]


def test_iterator_honours_batch_size_in_rows(retriever):
    """``batch_size`` is a row count.

    It used to be handed to DuckDB's ``fetch_df_chunk``, whose argument is a
    number of 2048-row vectors, so every batch held the whole result and the
    default ``batch_size=1000`` would have meant up to two million pairs.
    """
    batches = list(retriever.get_phage_host_pairs_iterator(batch_size=1))
    assert [len(b) for b in batches] == [1] * len(PHAGES)
    assert sorted(i for b in batches for i in b["Phage_ID"]) == sorted(p[0] for p in PHAGES)

    halves = list(retriever.get_phage_host_pairs_iterator(batch_size=3))
    assert [len(b) for b in halves] == [3, 1]
    assert list(halves[0].columns) == list(batches[0].columns)


def test_unknown_value_raises_instead_of_matching_nothing(retriever):
    with pytest.raises(ValueError, match="no 'experimental' category"):
        retriever.get_phage_host_metadata(host_evidence=["experimental"])
    with pytest.raises(ValueError, match="Unknown host_evidence value"):
        retriever.get_phage_host_pairs(host_evidence=["Predicted"])


def test_old_database_still_answers_without_a_filter(old_retriever):
    """Adding the evidence columns must not break databases built before them."""
    meta = old_retriever.get_phage_host_metadata()
    assert len(meta) == len(PHAGES)
    assert meta["Host_Evidence"].isna().all()
    pairs = old_retriever.get_phage_host_pairs()
    assert len(pairs) == len(PHAGES)
    assert pairs["Host_Method"].isna().all()


def test_old_database_refuses_a_filter(old_retriever):
    with pytest.raises(ValueError, match="no dim_host_provenance table"):
        old_retriever.get_phage_host_metadata(host_evidence=TRUSTED)
    with pytest.raises(ValueError, match="no dim_host_provenance table"):
        list(old_retriever.get_phage_host_pairs_iterator(host_evidence=TRUSTED))


def test_refusal_names_the_current_remedy(old_retriever):
    """The message must point at the shipped default, not a removed option."""
    with pytest.raises(ValueError) as exc:
        old_retriever.get_phage_host_pairs(host_evidence=TRUSTED)
    assert "host_provenance.source" in str(exc.value)
    assert "host_provenance.table` set" not in str(exc.value)


# ---------------------------------------------------------------------------
# Shared IMG/VR / MetaVR accessions: join on (Phage_ID, Source_DB)
# ---------------------------------------------------------------------------

SHARED = "IMGVR_UViG_0001"


@pytest.fixture
def shared_retriever(tmp_path):
    """Add one accession present in both IMG/VR and MetaVR with opposite evidence,
    as every one of the 22,720 real shared accessions has."""
    r = _build(tmp_path)
    r.close()
    db_path = tmp_path / "test.duckdb"
    conn = duckdb.connect(str(db_path))
    for source_db, host_id, evidence, method in (
        ("IMGVR", "HOST_A", "source_provided_unspecified", "unspecified"),
        ("MetaVR", "HOST_B", "predicted", "DeepHost"),
    ):
        conn.execute(
            "INSERT INTO fact_phages VALUES (?, ?, 20, 0.5, NULL, NULL, NULL, NULL, NULL, NULL, 'phagescope')",
            [SHARED, source_db],
        )
        conn.execute(
            "INSERT INTO phage_host_associations VALUES (?, ?, ?, ?, ?, 'matched')",
            [SHARED, source_db, host_id, evidence, method],
        )
    conn.close()
    _write_fasta(tmp_path / "all_phages.fasta",
                 {**{p[0]: "ACGT" * 5 for p in PHAGES}, SHARED: "TTTT" * 5})
    r = SequenceRetriever(
        str(db_path), str(tmp_path / "all_phages.fasta"), str(tmp_path / "all_proteins.fasta"),
        host_mapping_path=str(tmp_path / "host_fasta_mapping.json"), preload=False,
    )
    yield r
    r.close()


def _shared_rows(df):
    rows = df[df["Phage_ID"] == SHARED]
    return sorted(zip(rows["Phage_Source"], rows["Host_ID"], rows["Host_Evidence"]))


def test_shared_accession_is_not_duplicated_under_the_wrong_source(shared_retriever):
    """A Phage_ID-only join returns four rows here, two of them mislabelled."""
    assert _shared_rows(shared_retriever.get_phage_host_metadata()) == [
        ("IMGVR", "HOST_A", "source_provided_unspecified"),
        ("MetaVR", "HOST_B", "predicted"),
    ]
    assert _shared_rows(shared_retriever.get_phage_host_pairs()) == [
        ("IMGVR", "HOST_A", "source_provided_unspecified"),
        ("MetaVR", "HOST_B", "predicted"),
    ]


def test_evidence_filter_keeps_only_the_right_source(shared_retriever):
    df = shared_retriever.get_phage_host_metadata(host_evidence=["source_provided_unspecified"])
    assert _shared_rows(df) == [("IMGVR", "HOST_A", "source_provided_unspecified")]
    batches = list(shared_retriever.get_phage_host_pairs_iterator(host_evidence=["predicted"]))
    got = pd.concat(batches)
    assert _shared_rows(got) == [("MetaVR", "HOST_B", "predicted")]


def test_composite_join_returns_one_row_per_association(shared_retriever):
    rows = shared_retriever.conn.execute(
        "SELECT COUNT(*) FROM phage_host_associations pha JOIN fact_phages p ON "
        + association_phage_join(shared_retriever.conn)
    ).fetchone()[0]
    assert rows == len(PHAGES) + 2


@pytest.mark.parametrize("kind", ["streaming", "indexed"])
def test_datasets_return_each_shared_association_once(shared_retriever, tmp_path, kind):
    from pbi.streaming_dataset import PhageHostIndexedDataset, PhageHostStreamingDataset

    shared_retriever.close()  # the datasets open the file read-only
    common = dict(
        db_path=str(tmp_path / "test.duckdb"),
        phage_fasta_path=str(tmp_path / "all_phages.fasta"),
        host_mapping_path=str(tmp_path / "host_fasta_mapping.json"),
    )
    if kind == "streaming":
        ds = PhageHostStreamingDataset(**common)
        samples = list(ds)
    else:
        ds = PhageHostIndexedDataset(**common)
        samples = [ds[i] for i in range(len(ds))]
    ds.close()
    shared = sorted((s["Phage_Source"], s["Host_ID"]) for s in samples if s["Phage_ID"] == SHARED)
    assert shared == [("IMGVR", "HOST_A"), ("MetaVR", "HOST_B")]


def test_join_falls_back_to_phage_id_on_an_old_database(old_retriever):
    assert association_phage_join(old_retriever.conn) == "pha.Phage_ID = p.Phage_ID"


# ---------------------------------------------------------------------------
# REST API
# ---------------------------------------------------------------------------


@pytest.fixture
def api_client(retriever):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    import api.app as app_module

    previous = app_module.retriever
    app_module.retriever = retriever
    try:
        yield TestClient(app_module.app), app_module
    finally:
        app_module.retriever = previous


def test_api_metadata_accepts_repeated_host_evidence(api_client):
    client, _ = api_client
    resp = client.get(
        "/phage-host-metadata",
        params=[("host_evidence", "source_provided_unspecified"),
                ("host_evidence", "private_user_supplied")],
    )
    assert resp.status_code == 200, resp.text
    ids = sorted(r["Phage_ID"] for r in resp.json()["data"])
    assert ids == ["PH_PRIV", "PH_SRC"]


def test_api_pairs_filter(api_client):
    client, _ = api_client
    resp = client.get("/phage-host-pairs", params={"host_evidence": "predicted"})
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert [r["Phage_ID"] for r in data] == ["PH_PRED"]
    assert data[0]["Host_Method"] == "DeepHost"


def test_api_without_filter_keeps_every_pair(api_client):
    client, _ = api_client
    resp = client.get("/phage-host-metadata")
    assert resp.status_code == 200
    assert resp.json()["rows"] == len(PHAGES)


def test_api_unknown_value_is_a_400(api_client):
    client, _ = api_client
    resp = client.get("/phage-host-pairs", params={"host_evidence": "experimental"})
    assert resp.status_code == 400
    assert "experimental" in resp.json()["detail"]


def test_api_database_without_provenance_is_a_400(api_client, old_retriever):
    client, app_module = api_client
    app_module.retriever = old_retriever
    resp = client.get("/phage-host-metadata", params={"host_evidence": "predicted"})
    assert resp.status_code == 400
    assert "dim_host_provenance" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# APIClient
# ---------------------------------------------------------------------------


def _client_with_capture():
    from pbi.api_client import APIClient

    client = APIClient(base_url="http://mock-server:8000", timeout=5)
    resp = MagicMock()
    resp.json.return_value = {"success": True, "rows": 0, "data": []}
    resp.raise_for_status = MagicMock()
    client._session.get = MagicMock(return_value=resp)
    return client


@pytest.mark.parametrize("method", ["get_phage_host_metadata", "get_phage_host_pairs"])
def test_api_client_forwards_host_evidence(method):
    client = _client_with_capture()
    getattr(client, method)(host_evidence=("source_provided_unspecified", "private_user_supplied"))
    params = client._session.get.call_args.kwargs["params"]
    assert params["host_evidence"] == ["source_provided_unspecified", "private_user_supplied"]
    client.close()


@pytest.mark.parametrize("method", ["get_phage_host_metadata", "get_phage_host_pairs"])
def test_api_client_omits_the_parameter_by_default(method):
    client = _client_with_capture()
    getattr(client, method)()
    assert "host_evidence" not in client._session.get.call_args.kwargs["params"]
    client.close()


def test_api_client_iterator_forwards_host_evidence():
    client = _client_with_capture()
    list(client.get_phage_host_pairs_iterator(host_evidence=["predicted"]))
    params = client._session.get.call_args.kwargs["params"]
    assert params["host_evidence"] == ["predicted"]
    client.close()


@pytest.mark.parametrize("factory, cls", [
    ("create_streaming_dataset", "PhageHostStreamingDataset"),
    ("create_indexed_dataset", "PhageHostIndexedDataset"),
])
def test_dataset_factories_forward_the_evidence_filter(shared_retriever, monkeypatch, factory, cls):
    """``retriever.create_*_dataset`` dropped ``host_evidence``, so the filter was only
    reachable by constructing the dataset classes by hand."""
    import pbi.streaming_dataset as sd

    captured = {}
    monkeypatch.setattr(sd, cls, lambda **kwargs: captured.update(kwargs) or "dataset")
    assert getattr(shared_retriever, factory)(host_evidence=TRUSTED) == "dataset"
    assert captured["host_evidence"] == TRUSTED
    getattr(shared_retriever, factory)()
    assert captured["host_evidence"] is None


def test_query_phage_host_pairs_forwards_the_evidence_filter(shared_retriever, monkeypatch):
    """The structured-filter wrapper dropped ``host_evidence``, so its callers silently got
    every pair regardless of evidence."""
    captured = {}
    monkeypatch.setattr(type(shared_retriever), "get_phage_host_pairs",
                        lambda self, **kwargs: captured.update(kwargs) or "pairs")
    assert shared_retriever.query_phage_host_pairs(
        phage_filters={"Lifestyle": "virulent"}, host_evidence=TRUSTED) == "pairs"
    assert captured["host_evidence"] == TRUSTED
    shared_retriever.query_phage_host_pairs(phage_filters={"Lifestyle": "virulent"})
    assert captured["host_evidence"] is None


def test_order_by_combines_with_the_evidence_filter(shared_retriever):
    """A reproducible subset needs ORDER BY *and* the filter.

    The filter wraps the user's conditions in parentheses, so an ORDER BY left
    among them produced ``Parser Error: syntax error at or near "ORDER"``.
    """
    ordered = shared_retriever.get_phage_host_metadata(
        where_clause="ORDER BY pha.Phage_ID DESC", host_evidence=TRUSTED)
    assert list(ordered["Phage_ID"]) == sorted(ordered["Phage_ID"], reverse=True)
    assert set(ordered["Host_Evidence"]) <= set(TRUSTED)

    # An explicit limit overrides a LIMIT in the clause and keeps the ordering.
    one = shared_retriever.get_phage_host_metadata(
        where_clause="ORDER BY pha.Phage_ID LIMIT 99", limit=1, host_evidence=TRUSTED)
    assert len(one) == 1
    assert one["Phage_ID"].iat[0] == min(ordered["Phage_ID"])

    pairs = shared_retriever.get_phage_host_pairs(
        where_clause="p.Source_DB = 'RefSeq' ORDER BY pha.Phage_ID", host_evidence=TRUSTED)
    assert list(pairs["Phage_ID"]) == sorted(pairs["Phage_ID"])
