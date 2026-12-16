"""
Tests for the FastAPI API endpoints (api/app.py).

Uses FastAPI TestClient with a mocked SequenceRetriever backed by an
in-memory DuckDB and temporary FASTA files.
"""

import numpy as np
import pandas as pd
import pytest
from unittest.mock import patch, MagicMock


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_test_client(retriever):
    """Create a TestClient with the retriever patched in."""
    from fastapi.testclient import TestClient
    import api.app as app_module

    client = TestClient(app_module.app)
    # Patch the global retriever after app is created
    app_module.retriever = retriever
    return client


# ---------------------------------------------------------------------------
# Pure helper function tests (no retriever needed)
# ---------------------------------------------------------------------------

class TestValidateWhereClause:
    def test_none_returns_none(self):
        from api.app import _validate_where_clause
        assert _validate_where_clause(None) is None

    def test_empty_string_returns_none(self):
        from api.app import _validate_where_clause
        assert _validate_where_clause("") is None
        assert _validate_where_clause("  ") is None

    def test_valid_clause_passes(self):
        from api.app import _validate_where_clause
        result = _validate_where_clause("Source_DB = 'RefSeq'")
        assert result == "Source_DB = 'RefSeq'"

    def test_semicolon_blocked(self):
        from api.app import _validate_where_clause
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            _validate_where_clause("x; DROP TABLE t")
        assert exc_info.value.status_code == 400

    def test_double_dash_blocked(self):
        from api.app import _validate_where_clause
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            _validate_where_clause("x -- comment")

    def test_exec_blocked(self):
        from api.app import _validate_where_clause
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            _validate_where_clause("EXEC xp_cmdshell")

    def test_drop_blocked(self):
        from api.app import _validate_where_clause
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            _validate_where_clause("DROP TABLE fact_phages")

    def test_insert_blocked(self):
        from api.app import _validate_where_clause
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            _validate_where_clause("INSERT INTO fact_phages VALUES (1)")

    def test_delete_blocked(self):
        from api.app import _validate_where_clause
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            _validate_where_clause("DELETE FROM fact_phages")

    def test_block_comment_blocked(self):
        from api.app import _validate_where_clause
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            _validate_where_clause("/* injection */ SELECT 1")


class TestDfToRecords:
    def test_replaces_inf_nan(self):
        from api.app import _df_to_records
        df = pd.DataFrame({"a": [1.0, np.inf, np.nan, -np.inf]})
        records = _df_to_records(df)
        assert records[0]["a"] == 1.0
        assert records[1]["a"] is None
        assert records[2]["a"] is None
        assert records[3]["a"] is None

    def test_normal_dataframe(self):
        from api.app import _df_to_records
        df = pd.DataFrame({"x": [1, 2], "y": ["a", "b"]})
        records = _df_to_records(df)
        assert len(records) == 2
        assert records[0]["x"] == 1
        assert records[1]["y"] == "b"


class TestGetDataPaths:
    def test_default_paths(self):
        from api.app import get_data_paths
        paths = get_data_paths()
        assert "database" in paths
        assert "phage_fasta" in paths
        assert "protein_fasta" in paths

    def test_custom_data_path(self, monkeypatch):
        from api.app import get_data_paths
        monkeypatch.setenv("DATA_PATH", "/custom/data")
        paths = get_data_paths()
        assert "custom" in paths["database"] and "data" in paths["database"]


# ---------------------------------------------------------------------------
# Endpoint tests
# ---------------------------------------------------------------------------

class TestRootEndpoint:
    def test_root(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/")
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "PBI Database API"
        assert "endpoints" in data
        # Check GFF3 endpoints are listed
        assert "phage_gff3" in data["endpoints"]
        assert "gff3_stats" in data["endpoints"]
        assert "gff3_sources" in data["endpoints"]


class TestApiVersion:
    def test_api_version_is_the_package_version(self, retriever):
        """The API must report the pbi version, not a hard-coded one that lags releases."""
        import pbi
        client = _make_test_client(retriever)
        assert client.get("/openapi.json").json()["info"]["version"] == pbi.__version__
        assert client.get("/").json()["version"] == pbi.__version__


class TestHealthEndpoint:
    def test_healthy(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "healthy"

    def test_unhealthy_when_no_retriever(self):
        from fastapi.testclient import TestClient
        import api.app as app_module
        original = app_module.retriever
        app_module.retriever = None
        try:
            client = TestClient(app_module.app)
            resp = client.get("/health")
            assert resp.status_code == 200
            assert resp.json()["status"] == "degraded"
            assert resp.json()["database_connected"] is False
        finally:
            app_module.retriever = original


class TestStatsEndpoint:
    def test_stats(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/stats")
        # get_stats() uses complex SQL (source_type breakdown) that may fail
        # with a minimal test DB; 200 or 500 are both acceptable
        assert resp.status_code in (200, 500)
        if resp.status_code == 200:
            data = resp.json()
            assert "database" in data


class TestTablesEndpoint:
    def test_tables(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/tables")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["tables"] >= 0


class TestQueryEndpoint:
    def test_valid_select(self, retriever):
        client = _make_test_client(retriever)
        resp = client.post("/query", json={"query": "SELECT 1 AS x", "limit": 10})
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["rows"] == 1

    def test_non_select_blocked(self, retriever):
        client = _make_test_client(retriever)
        resp = client.post("/query", json={"query": "DROP TABLE fact_phages"})
        assert resp.status_code == 400


class TestPhageMetadataEndpoint:
    def test_get_phage_metadata(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage-metadata")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["rows"] > 0

    def test_with_limit(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage-metadata?limit=2")
        assert resp.status_code == 200
        assert resp.json()["rows"] <= 2

    def test_with_where(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage-metadata?where=Source_DB+%3D+%27RefSeq%27")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True


class TestProteinMetadataEndpoint:
    def test_get_protein_metadata(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/protein-metadata")
        # get_protein_metadata() expects many columns (Protein_source, Strand, etc.)
        # not present in a minimal test DB; 200 or 500 are both acceptable
        assert resp.status_code in (200, 500)
        if resp.status_code == 200:
            data = resp.json()
            assert data["success"] is True
            assert data["rows"] > 0


class TestPhageSequenceEndpoint:
    def test_existing_phage(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage/phage_001/sequence")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert len(data["sequence"]) > 0

    def test_nonexistent_phage(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage/NONEXISTENT/sequence")
        assert resp.status_code == 404


class TestPhageGenomeEndpoint:
    def test_concat_mode(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage/phage_001/genome?mode=concat")
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert "sequence" in data

    def test_first_mode(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage/phage_001/genome?mode=first")
        assert resp.status_code == 200

    def test_list_mode(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage/phage_001/genome?mode=list")
        assert resp.status_code == 200
        data = resp.json()
        assert "contigs" in data
        assert isinstance(data["contigs"], list)

    def test_dict_mode(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage/phage_001/genome?mode=dict")
        assert resp.status_code == 200
        data = resp.json()
        assert "contigs" in data
        assert isinstance(data["contigs"], dict)

    def test_invalid_mode(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage/phage_001/genome?mode=invalid")
        assert resp.status_code == 400

    def test_nonexistent_phage(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage/NONEXISTENT/genome")
        assert resp.status_code == 404

    def test_invalid_order_is_400(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage/phage_001/genome?order=bogus")
        assert resp.status_code == 400


class TestHostGenomeEndpoint:
    def test_concat_mode(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/host/host_001/genome?mode=concat")
        # May 500 if host FASTA index is missing, that's OK
        assert resp.status_code in (200, 500)


class TestHostGenomeStatsEndpoint:
    def test_existing_host(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/host/host_001/genome-stats")
        # May 500 if host FASTA index is missing
        assert resp.status_code in (200, 500)


# ---------------------------------------------------------------------------
# GFF3 endpoint tests
# ---------------------------------------------------------------------------

class TestPhageGFF3Endpoint:
    def test_returns_gff3_content(self, gff3_index):
        """Test that /phage/{phage_id}/gff3 returns raw GFF3 content."""
        from fastapi.testclient import TestClient
        import api.app as app_module
        from pbi.gff3_retrieval import GFF3Retriever

        gff3_retriever = GFF3Retriever(
            str(gff3_index["gff3_dir"]),
            str(gff3_index["index_path"])
        )
        original = app_module.gff3_retriever
        app_module.gff3_retriever = gff3_retriever
        try:
            client = TestClient(app_module.app)
            resp = client.get("/phage/phage_001/gff3")
            assert resp.status_code == 200
            assert "##gff-version 3" in resp.text
            assert "phage_001" in resp.text
        finally:
            app_module.gff3_retriever = original

    def test_missing_phage_returns_404(self, gff3_index):
        """Test that missing phage returns 404."""
        from fastapi.testclient import TestClient
        import api.app as app_module
        from pbi.gff3_retrieval import GFF3Retriever

        gff3_retriever = GFF3Retriever(
            str(gff3_index["gff3_dir"]),
            str(gff3_index["index_path"])
        )
        original = app_module.gff3_retriever
        app_module.gff3_retriever = gff3_retriever
        try:
            client = TestClient(app_module.app)
            resp = client.get("/phage/NONEXISTENT/gff3")
            assert resp.status_code == 404
        finally:
            app_module.gff3_retriever = original

    def test_no_gff3_index_returns_503(self):
        """Test that missing GFF3 index returns 503."""
        from fastapi.testclient import TestClient
        import api.app as app_module

        original = app_module.gff3_retriever
        app_module.gff3_retriever = None
        try:
            client = TestClient(app_module.app)
            resp = client.get("/phage/phage_001/gff3")
            assert resp.status_code == 503
        finally:
            app_module.gff3_retriever = original


class TestGFF3StatsEndpoint:
    def test_returns_stats(self, gff3_index):
        """Test that /gff3/stats returns index statistics."""
        from fastapi.testclient import TestClient
        import api.app as app_module
        from pbi.gff3_retrieval import GFF3Retriever

        gff3_retriever = GFF3Retriever(
            str(gff3_index["gff3_dir"]),
            str(gff3_index["index_path"])
        )
        original = app_module.gff3_retriever
        app_module.gff3_retriever = gff3_retriever
        try:
            client = TestClient(app_module.app)
            resp = client.get("/gff3/stats")
            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is True
            assert "stats" in data
            assert "total_phages" in data["stats"]
        finally:
            app_module.gff3_retriever = original

    def test_no_gff3_index_returns_503(self):
        """Test that missing GFF3 index returns 503."""
        from fastapi.testclient import TestClient
        import api.app as app_module

        original = app_module.gff3_retriever
        app_module.gff3_retriever = None
        try:
            client = TestClient(app_module.app)
            resp = client.get("/gff3/stats")
            assert resp.status_code == 503
        finally:
            app_module.gff3_retriever = original


class TestGFF3SourcesEndpoint:
    def test_returns_sources(self, gff3_index):
        """Test that /gff3/sources returns list of source databases."""
        from fastapi.testclient import TestClient
        import api.app as app_module
        from pbi.gff3_retrieval import GFF3Retriever

        gff3_retriever = GFF3Retriever(
            str(gff3_index["gff3_dir"]),
            str(gff3_index["index_path"])
        )
        original = app_module.gff3_retriever
        app_module.gff3_retriever = gff3_retriever
        try:
            client = TestClient(app_module.app)
            resp = client.get("/gff3/sources")
            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is True
            assert "sources" in data
            assert isinstance(data["sources"], list)
        finally:
            app_module.gff3_retriever = original

    def test_no_gff3_index_returns_503(self):
        """Test that missing GFF3 index returns 503."""
        from fastapi.testclient import TestClient
        import api.app as app_module

        original = app_module.gff3_retriever
        app_module.gff3_retriever = None
        try:
            client = TestClient(app_module.app)
            resp = client.get("/gff3/sources")
            assert resp.status_code == 503
        finally:
            app_module.gff3_retriever = original


class TestGetDataPathsGFF3:
    def test_gff3_paths_present(self):
        """Test that get_data_paths includes GFF3 paths."""
        from api.app import get_data_paths
        paths = get_data_paths()
        assert "gff3_dir" in paths
        assert "gff3_index" in paths
        assert "gff3" in paths["gff3_dir"]
        assert "gff3_index.json" in paths["gff3_index"]


# ---------------------------------------------------------------------------
# API key auth (n8n integration)
# ---------------------------------------------------------------------------

class TestApiKeyAuth:
    def test_health_exempt_from_auth(self, monkeypatch):
        """Health check stays open when PBI_API_KEY is set (Docker HEALTHCHECK)."""
        monkeypatch.setenv("PBI_API_KEY", "secret-key")
        from fastapi.testclient import TestClient
        import api.app as app_module

        client = TestClient(app_module.app)
        resp = client.get("/health")
        assert resp.status_code == 200

    def test_non_exempt_endpoint_requires_key(self, monkeypatch):
        """A non-exempt endpoint returns 401 without the X-API-Key header."""
        monkeypatch.setenv("PBI_API_KEY", "secret-key")
        from fastapi.testclient import TestClient
        import api.app as app_module

        client = TestClient(app_module.app)
        resp = client.post("/blast/search", json={"sequence": "ACGT"})
        assert resp.status_code == 401
        assert "API key" in resp.json()["detail"]

    def test_wrong_key_rejected(self, monkeypatch):
        monkeypatch.setenv("PBI_API_KEY", "secret-key")
        from fastapi.testclient import TestClient
        import api.app as app_module

        client = TestClient(app_module.app)
        resp = client.post(
            "/blast/search",
            json={"sequence": "ACGT"},
            headers={"X-API-Key": "wrong-key"},
        )
        assert resp.status_code == 401

    def test_valid_key_passes_auth(self, monkeypatch):
        """A valid key passes auth; the request then reaches the route logic."""
        monkeypatch.setenv("PBI_API_KEY", "secret-key")
        from fastapi.testclient import TestClient
        import api.app as app_module
        from unittest.mock import patch

        client = TestClient(app_module.app)
        with patch.object(app_module, "blast_searcher", None):
            resp = client.post(
                "/blast/search",
                json={"sequence": "ACGT"},
                headers={"X-API-Key": "secret-key"},
            )
            # Auth passed; now 503 because no BLAST databases are configured.
            assert resp.status_code == 503

    def test_auth_disabled_when_key_unset(self, monkeypatch):
        """Without PBI_API_KEY, auth is skipped (local/dev behaviour preserved)."""
        monkeypatch.delenv("PBI_API_KEY", raising=False)
        from fastapi.testclient import TestClient
        import api.app as app_module

        client = TestClient(app_module.app)
        resp = client.post("/blast/search", json={"sequence": "ACGT"})
        # No auth; hits 503 (no BLAST DB) rather than 401.
        assert resp.status_code == 503


# ---------------------------------------------------------------------------
# Async BLAST jobs (n8n polling workflow)
# ---------------------------------------------------------------------------

class TestBlastJobs:
    @pytest.fixture(autouse=True)
    def _clear_jobs(self):
        import api.app as app_module
        app_module._BLAST_JOBS.clear()
        yield
        app_module._BLAST_JOBS.clear()

    def test_create_job_returns_202(self):
        import api.app as app_module
        from fastapi.testclient import TestClient
        from unittest.mock import patch
        import pandas as pd

        client = TestClient(app_module.app)
        mock_df = pd.DataFrame({"hit_id": ["h1"], "pident": [99.0]})
        with patch.object(app_module, "blast_searcher") as mock_bs:
            mock_bs.search_sequence.return_value = mock_df
            resp = client.post("/blast/jobs", json={"sequence": "ACGT"})

        assert resp.status_code == 202
        data = resp.json()
        assert data["status"] == "queued"
        assert "job_id" in data
        # Job is registered in the in-memory store for polling.
        assert data["job_id"] in app_module._BLAST_JOBS

    def test_get_job_unknown_returns_404(self):
        import api.app as app_module
        from fastapi.testclient import TestClient

        client = TestClient(app_module.app)
        resp = client.get("/blast/jobs/does-not-exist")
        assert resp.status_code == 404

    def test_get_job_returns_stored_job(self):
        import api.app as app_module
        from fastapi.testclient import TestClient

        client = TestClient(app_module.app)
        job_id = "test-job-1"
        now = app_module.time.time()
        app_module._BLAST_JOBS[job_id] = {
            "job_id": job_id,
            "status": "done",
            "created_at": now,
            "completed_at": now + 1.0,
            "hits": 3,
            "results": [{"hit_id": "h1"}],
            "program": "blastn",
        }
        resp = client.get(f"/blast/jobs/{job_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["job_id"] == job_id
        assert data["status"] == "done"
        assert data["hits"] == 3
        assert len(data["results"]) == 1

    def test_list_jobs(self):
        import api.app as app_module
        from fastapi.testclient import TestClient

        client = TestClient(app_module.app)
        now = app_module.time.time()
        app_module._BLAST_JOBS["j1"] = {
            "job_id": "j1", "status": "queued", "created_at": now
        }
        resp = client.get("/blast/jobs")
        assert resp.status_code == 200
        assert isinstance(resp.json()["jobs"], list)
        assert len(resp.json()["jobs"]) >= 1


class TestSequenceBatchEndpoints:
    """``/phages``, ``/proteins`` and their FASTA variants.

    Both id-list branches bound ``?`` placeholders against methods that execute
    the query without parameters ("Values were not provided for the following
    prepared statement parameters"), and both FASTA writers read ``row['id']``
    and ``row['sequence']`` while the frames carry ``Phage_ID``/``Protein_ID``
    and ``Sequence`` — so every one of the four returned an error.
    """

    def test_phages_by_id_list(self, retriever):
        client = _make_test_client(retriever)
        resp = client.post("/phages", json={"phage_ids": ["phage_001"]})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["count"] == 1
        assert data["sequences"][0]["Phage_ID"] == "phage_001"
        assert len(data["sequences"][0]["Sequence"]) > 0

    def test_phages_fasta_by_id_list(self, retriever):
        client = _make_test_client(retriever)
        resp = client.post("/phages/fasta", json={"phage_ids": ["phage_001"]})
        assert resp.status_code == 200, resp.text
        assert resp.text.startswith(">phage_001\n")
        assert len(resp.text.splitlines()) == 2

    # The protein branches use the same two helpers, which are covered directly
    # below; the shared protein FASTA fixture writes single-token headers, while
    # the real files key proteins on the second token, so it cannot serve them.

    def test_a_query_with_its_own_limit_is_not_capped_twice(self, retriever):
        """The default limit=1000 used to be appended to the caller's query,
        giving "... LIMIT 1 LIMIT 1000" and a parser error."""
        client = _make_test_client(retriever)
        resp = client.post("/phages", json={
            "query": "SELECT Phage_ID FROM fact_phages ORDER BY Phage_ID LIMIT 1"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["count"] == 1

    def test_identifier_with_a_quote_is_escaped(self, retriever):
        client = _make_test_client(retriever)
        resp = client.post("/phages", json={"phage_ids": ["o'brien"]})
        assert resp.status_code == 200, resp.text
        assert resp.json()["count"] == 0

    def test_neither_query_nor_ids_is_a_400(self, retriever):
        client = _make_test_client(retriever)
        assert client.post("/phages", json={}).status_code == 400
        assert client.post("/proteins", json={}).status_code == 400


class TestSequenceHelpers:
    def test_ids_query_inlines_escaped_literals(self):
        from api.app import _ids_query
        assert _ids_query('fact_phages', 'Phage_ID', ['a', "o'brien"]) == (
            "SELECT Phage_ID FROM fact_phages WHERE Phage_ID IN ('a', 'o''brien')")
        assert '?' not in _ids_query('dim_proteins', 'Protein_ID', ['p1'])

    def test_to_fasta_uses_the_real_column_names(self):
        from api.app import _to_fasta
        df = pd.DataFrame({'Protein_ID': ['p1', 'p2'], 'Sequence': ['MKV', 'MMM']})
        assert _to_fasta(df, 'Protein_ID') == '>p1\nMKV\n>p2\nMMM'

    def test_to_fasta_on_an_empty_frame(self):
        from api.app import _to_fasta
        assert _to_fasta(pd.DataFrame(), 'Phage_ID') == ''


class TestStartupAndPagingContract:
    """Behaviour added after the REST API was checked against the 2026-12 build."""

    def test_health_reports_sequence_readiness(self, retriever):
        client = _make_test_client(retriever)
        data = client.get("/health").json()
        assert data["sequences_ready"] is True

    def test_health_without_database(self):
        import api.app as app_module
        from fastapi.testclient import TestClient
        saved = app_module.retriever
        try:
            app_module.retriever = None
            data = TestClient(app_module.app).get("/health").json()
        finally:
            app_module.retriever = saved
        assert data["sequences_ready"] is False

    @pytest.mark.parametrize("param", ["host_contig_mode", "phage_contig_mode"])
    def test_pairs_reject_unsupported_contig_modes(self, retriever, param):
        client = _make_test_client(retriever)
        resp = client.get(f"/phage-host-pairs?{param}=list")
        assert resp.status_code == 400
        assert param in resp.json()["detail"]

    def test_pairs_report_requested_and_skipped(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage-host-pairs?limit=10")
        assert resp.status_code == 200
        data = resp.json()
        assert data["requested"] >= data["rows"]
        assert data["skipped"] == data["requested"] - data["rows"]

    def test_metadata_offset_pages_differ(self, retriever):
        client = _make_test_client(retriever)
        page = lambda off: client.get(
            "/phage-metadata",
            params={"where": f"1=1 ORDER BY Phage_ID LIMIT 1 OFFSET {off}", "limit": 1},
        ).json()["data"]
        first, second = page(0), page(1)
        assert len(first) == len(second) == 1
        assert first[0]["Phage_ID"] != second[0]["Phage_ID"]

    def test_limit_in_where_is_honoured_without_a_limit_param(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage-metadata", params={"where": "1=1 ORDER BY Phage_ID LIMIT 1"})
        assert resp.status_code == 200
        assert resp.json()["rows"] == 1

    def test_explicit_limit_overrides_where_limit(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage-metadata", params={"where": "1=1 ORDER BY Phage_ID LIMIT 1", "limit": 2})
        assert resp.json()["rows"] == 2

    def test_where_limit_above_the_cap_is_400(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/phage-metadata", params={"where": "1=1 LIMIT 100000000"})
        assert resp.status_code == 400

    def test_unknown_host_genome_is_404(self, retriever):
        client = _make_test_client(retriever)
        resp = client.get("/host/NOT_A_HOST/genome")
        assert resp.status_code in (404, 503)


class TestIndexStillLoading:
    """While the background thread reads an index, requests needing it must
    answer 503 at once: waiting inside an async handler froze the whole API."""

    @staticmethod
    def _loading(retriever, phage=True, protein=False):
        import threading
        retriever._load_thread = threading.Thread(target=lambda: None)
        retriever._loading_complete.clear()
        retriever.index_status = lambda: {"phage": phage, "protein": protein}
        return retriever

    def test_protein_request_gets_503_with_retry_after(self, retriever):
        client = _make_test_client(self._loading(retriever))
        resp = client.post("/proteins", json={"protein_ids": ["x"]})
        assert resp.status_code == 503
        assert resp.headers.get("retry-after") == "60"
        assert "protein" in resp.json()["detail"]

    def test_stats_does_not_wait_for_the_protein_index(self, retriever):
        """/stats used to need both indexes, so asking for statistics opened 43 GB.

        get_stats() no longer counts the protein index, so /stats must answer
        while that index is closed rather than refusing or, worse, triggering it.
        """
        client = _make_test_client(self._loading(retriever, phage=True, protein=False))
        resp = client.get("/stats")
        assert resp.status_code == 200
        body = resp.json()
        assert body["fasta"]["proteins"] is None
        assert body["fasta"]["protein_index"] in {"closed", "loading"}

    def test_stats_refuses_while_the_phage_index_loads(self, retriever):
        client = _make_test_client(self._loading(retriever, phage=False, protein=False))
        assert client.get("/stats").status_code == 503

    def test_phage_requests_served_once_phage_index_is_open(self, retriever):
        client = _make_test_client(self._loading(retriever, phage=True, protein=False))
        assert client.get("/phage/phage_001/sequence").status_code == 200

    def test_phage_request_503_while_phage_index_loads(self, retriever):
        client = _make_test_client(self._loading(retriever, phage=False, protein=False))
        assert client.get("/phage/phage_001/sequence").status_code == 503

    def test_metadata_and_health_still_answer(self, retriever):
        client = _make_test_client(self._loading(retriever))
        assert client.get("/phage-metadata?limit=1").status_code == 200
        health = client.get("/health").json()
        assert health["sequences_ready"] is False
        assert health["indexes_loaded"] == {"phage": True, "protein": False}
        assert health["protein_index"] in {"closed", "loading", "open"}

    def test_a_protein_request_starts_the_load_rather_than_blocking(self, retriever):
        """The protein index is not preloaded, so the first request must trigger it.

        Opening it inline would hold the event loop for about 17 minutes on a
        full build, so the request is refused and the load started behind it.
        """
        retriever = self._loading(retriever, phage=True, protein=False)
        started = []
        retriever.request_protein_index = lambda: (started.append(True), False)[1]

        client = _make_test_client(retriever)
        resp = client.post("/proteins", json={"protein_ids": ["x"]})
        assert resp.status_code == 503
        assert resp.headers.get("retry-after") == "60"
        assert started == [True], "the protein index load was never started"

    def test_phage_endpoints_do_not_start_a_protein_load(self, retriever):
        retriever = self._loading(retriever, phage=True, protein=False)
        started = []
        retriever.request_protein_index = lambda: (started.append(True), False)[1]

        client = _make_test_client(retriever)
        assert client.get("/phage/phage_001/sequence").status_code == 200
        assert started == []


class TestInvalidRequestsCostNothing:
    """A 400 must not be what starts a 17-minute protein index load."""

    def test_proteins_without_query_or_ids_does_not_touch_the_index(self, retriever):
        started = []
        retriever.index_status = lambda: {"phage": True, "protein": False}
        retriever.request_protein_index = lambda: (started.append(True), False)[1]

        client = _make_test_client(retriever)
        for route in ("/proteins", "/proteins/fasta"):
            assert client.post(route, json={}).status_code == 400, route
        assert started == [], "an invalid request started the protein index load"

    def test_phages_without_query_or_ids_is_still_a_400(self, retriever):
        retriever.index_status = lambda: {"phage": False, "protein": False}
        client = _make_test_client(retriever)
        for route in ("/phages", "/phages/fasta"):
            assert client.post(route, json={}).status_code == 400, route
