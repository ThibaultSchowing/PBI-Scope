"""
HTTP client that mirrors the SequenceRetriever interface via the PBI API.

Usage::

    from pbi.api_client import APIClient

    client = APIClient("http://pbi-api:8000")

    # Metadata queries (fast, no local FASTA needed)
    phages = client.get_phage_metadata(where="Source_DB = 'RefSeq'", limit=100)
    hosts = client.get_host_metadata(limit=50)

    # Single sequence retrieval
    seq = client.get_phage_sequence("NC_001330.1")

    # Genome retrieval
    genome = client.get_phage_genome("NC_001330.1", mode="concat")

    # Arbitrary SQL
    result = client.query("SELECT Source_DB, COUNT(*) FROM fact_phages GROUP BY Source_DB")

    client.close()
"""

from __future__ import annotations

import logging
import re
from typing import Optional, Dict, List, Any, Sequence, Union

import pandas as pd
import requests

import os

logger = logging.getLogger(__name__)


class APIClient:
    """Client that provides a SequenceRetriever-like interface over HTTP.

    Parameters
    ----------
    base_url:
        Base URL of the PBI API (e.g. ``"http://pbi-api:8000"``).
    timeout:
        HTTP request timeout in seconds.
    api_key:
        API key for authentication.
    """

    def __init__(self, base_url: str = "http://localhost:8000", timeout: int = 120):
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._session = requests.Session()
        self._session.headers.update({"Content-Type": "application/json"})
        key = os.getenv("PBI_API_KEY")
        if key:
            self._session.headers["X-API-Key"] = key

    # ── Internal helpers ──────────────────────────────────────────────────

    def _get(self, path: str, params: Optional[Dict] = None) -> Dict:
        """Make a GET request and return JSON."""
        url = f"{self._base_url}{path}"
        resp = self._session.get(url, params=params, timeout=self._timeout)
        resp.raise_for_status()
        return resp.json()

    def _post(self, path: str, json_data: Optional[Dict] = None) -> Dict:
        """Make a POST request and return JSON."""
        url = f"{self._base_url}{path}"
        resp = self._session.post(url, json=json_data, timeout=self._timeout)
        resp.raise_for_status()
        return resp.json()

    def _get_text(self, path: str, params: Optional[Dict] = None) -> str:
        """Make a GET request and return plain text."""
        url = f"{self._base_url}{path}"
        resp = self._session.get(url, params=params, timeout=self._timeout)
        resp.raise_for_status()
        return resp.text

    def _records_to_df(self, data: List[Dict]) -> pd.DataFrame:
        """Convert list of dicts to DataFrame."""
        if not data:
            return pd.DataFrame()
        return pd.DataFrame(data)

    # ── Utility methods ───────────────────────────────────────────────────

    def health(self) -> Dict:
        """Check API health."""
        return self._get("/health")

    def get_stats(self) -> Dict:
        """Get database statistics."""
        return self._get("/stats")

    def list_tables(self) -> pd.DataFrame:
        """List all tables and views in the database."""
        result = self._get("/tables")
        return self._records_to_df(result.get("data", []))

    def query(self, sql: str, limit: Optional[int] = 1000) -> pd.DataFrame:
        """Execute a read-only SQL query and return results as a DataFrame.

        Parameters
        ----------
        sql:
            A SELECT statement to execute.
        limit:
            Maximum number of rows to return.
        """
        result = self._post("/query", {"query": sql, "limit": limit})
        return self._records_to_df(result.get("data", []))

    # ── Metadata methods ──────────────────────────────────────────────────

    def get_phage_metadata(
        self,
        where_clause: Optional[str] = None,
        limit: Optional[int] = 1000,
    ) -> pd.DataFrame:
        """Get phage metadata with optional SQL WHERE clause.

        Parameters
        ----------
        where_clause:
            SQL WHERE fragment (without the WHERE keyword).
            Example: ``"Source_DB = 'RefSeq' AND Length > 10000"``
        limit:
            Maximum rows to return.
        """
        params: Dict[str, Any] = {"limit": limit}
        if where_clause:
            params["where"] = where_clause
        result = self._get("/phage-metadata", params)
        return self._records_to_df(result.get("data", []))

    def get_host_metadata(
        self,
        where_clause: Optional[str] = None,
        limit: Optional[int] = 1000,
    ) -> pd.DataFrame:
        """Get host metadata with optional SQL WHERE clause.

        Parameters
        ----------
        where_clause:
            SQL WHERE fragment (without the WHERE keyword).
        limit:
            Maximum rows to return.
        """
        params: Dict[str, Any] = {"limit": limit}
        if where_clause:
            params["where"] = where_clause
        result = self._get("/host-metadata", params)
        return self._records_to_df(result.get("data", []))

    def get_phage_host_metadata(
        self,
        where_clause: Optional[str] = None,
        limit: Optional[int] = 1000,
        host_evidence: Optional[Sequence[str]] = None,
    ) -> pd.DataFrame:
        """Get combined phage-host metadata with optional filtering.

        Parameters
        ----------
        where_clause:
            SQL WHERE fragment (without the WHERE keyword).
        limit:
            Maximum rows to return.
        host_evidence:
            Keep only pairs whose upstream host evidence is in this list, e.g.
            ``["source_provided_unspecified", "private_user_supplied"]`` to
            exclude BLAST/DeepHost predictions. ``None`` keeps every pair.
        """
        params: Dict[str, Any] = {"limit": limit}
        if where_clause:
            params["where"] = where_clause
        if host_evidence:
            params["host_evidence"] = list(host_evidence)
        result = self._get("/phage-host-metadata", params)
        return self._records_to_df(result.get("data", []))

    def get_phage_host_pairs(
        self,
        where_clause: Optional[str] = None,
        limit: Optional[int] = 1000,
        host_contig_mode: str = "concat",
        phage_contig_mode: str = "first",
        host_evidence: Optional[Sequence[str]] = None,
    ) -> pd.DataFrame:
        """Get phage-host pairs with sequences and metadata.

        Parameters
        ----------
        where_clause:
            SQL WHERE fragment.
        limit:
            Maximum rows to return. ``None`` does **not** mean "all": the server then
            uses a ``LIMIT`` written in ``where_clause``, or else its default of 1000.
            Use :meth:`get_phage_host_pairs_iterator` to read more than one page.
        host_contig_mode:
            Host sequence: ``"concat"`` (all contigs joined) or ``"first"``.
        phage_contig_mode:
            Phage sequence: ``"first"`` or ``"concat"``.
        host_evidence:
            Keep only pairs whose upstream host evidence is in this list, e.g.
            ``["source_provided_unspecified", "private_user_supplied"]`` to
            exclude BLAST/DeepHost predictions. ``None`` keeps every pair.
        """
        params: Dict[str, Any] = {
            "limit": limit,
            "host_contig_mode": host_contig_mode,
            "phage_contig_mode": phage_contig_mode,
        }
        if where_clause:
            params["where"] = where_clause
        if host_evidence:
            params["host_evidence"] = list(host_evidence)
        result = self._get("/phage-host-pairs", params)
        return self._records_to_df(result.get("data", []))

    def get_protein_metadata(
        self,
        where_clause: Optional[str] = None,
        limit: Optional[int] = 1000,
    ) -> pd.DataFrame:
        """Get protein metadata with optional filtering.

        Parameters
        ----------
        where_clause:
            SQL WHERE fragment.
        limit:
            Maximum rows to return.
        """
        params: Dict[str, Any] = {"limit": limit}
        if where_clause:
            params["where"] = where_clause
        result = self._get("/protein-metadata", params)
        return self._records_to_df(result.get("data", []))

    # ── Sequence methods ──────────────────────────────────────────────────

    def get_phage_sequence(self, phage_id: str) -> Optional[str]:
        """Get the DNA sequence for a single phage.

        Parameters
        ----------
        phage_id:
            Phage identifier (e.g. ``"NC_001330.1"``).

        Returns
        -------
        str or None
            The DNA sequence, or None if not found.
        """
        try:
            result = self._get(f"/phage/{phage_id}/sequence")
            return result.get("sequence")
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return None
            raise

    def get_phage_sequences(
        self,
        query: str,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Get phage sequences by SQL query.

        Parameters
        ----------
        query:
            SQL query that returns a ``Phage_ID`` column.
        limit:
            Maximum rows.
        """
        result = self._post("/phages", {"query": query, "limit": limit})
        return self._records_to_df(result.get("sequences", []))

    def get_protein_sequences(
        self,
        query: str,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Get protein sequences by SQL query.

        Parameters
        ----------
        query:
            SQL query that returns a ``Protein_ID`` column.
        limit:
            Maximum rows.
        """
        result = self._post("/proteins", {"query": query, "limit": limit})
        return self._records_to_df(result.get("sequences", []))

    # ── Genome methods ────────────────────────────────────────────────────

    def get_phage_genome(
        self,
        phage_id: str,
        mode: str = "concat",
        gap: int = 0,
        order: str = "length_desc",
    ) -> Optional[Union[str, List[str], Dict[str, str]]]:
        """Get full phage genome.

        Parameters
        ----------
        phage_id:
            Phage identifier.
        mode:
            ``"concat"`` — single string with contigs joined by *gap*.
            ``"first"`` — first contig only.
            ``"list"`` — list of contig sequences.
            ``"dict"`` — dict mapping contig name to sequence.
        gap:
            Number of N characters between contigs in concat mode.
        order:
            Contig ordering: ``"length_desc"`` (longest first) or ``"file"`` (as stored).

        Returns
        -------
        str, list, dict, or None
            Genome data in the requested format, or None if not found.
        """
        params = {"mode": mode, "gap": gap, "order": order}
        try:
            result = self._get(f"/phage/{phage_id}/genome", params)
            if mode in ("concat", "first"):
                return result.get("sequence")
            return result.get("contigs")
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return None
            raise

    def get_host_genome(
        self,
        host_id: str,
        mode: str = "concat",
        gap: int = 0,
        order: str = "length_desc",
    ) -> Optional[Union[str, List[str], Dict[str, str]]]:
        """Get full host genome.

        Parameters
        ----------
        host_id:
            Host identifier (e.g. ``"GCF_000005845.1"``).
        mode:
            ``"concat"`` — single string with contigs joined by *gap*.
            ``"first"`` — first contig only.
            ``"list"`` — list of contig sequences.
            ``"dict"`` — dict mapping contig name to sequence.
        gap:
            Number of N characters between contigs in concat mode.
        order:
            Contig ordering: ``"length_desc"`` (longest first) or ``"file"`` (as stored).

        Returns
        -------
        str, list, dict, or None
            Genome data in the requested format, or None if not found.
        """
        params = {"mode": mode, "gap": gap, "order": order}
        try:
            result = self._get(f"/host/{host_id}/genome", params)
            if mode in ("concat", "first"):
                return result.get("sequence")
            return result.get("contigs")
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return None
            raise

    def get_host_genome_stats(self, host_id: str) -> Optional[Dict]:
        """Get contig statistics for a host genome.

        Parameters
        ----------
        host_id:
            Host identifier.

        Returns
        -------
        dict or None
            Statistics dict with contig count, lengths, total, etc.
        """
        try:
            result = self._get(f"/host/{host_id}/genome-stats")
            return result.get("stats")
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return None
            raise

    # ── Compatibility aliases ─────────────────────────────────────────────

    def get_phage_host_pairs_iterator(
        self,
        where_clause: Optional[str] = None,
        batch_size: int = 1000,
        host_contig_mode: str = "first",
        phage_contig_mode: str = "first",
        host_evidence: Optional[Sequence[str]] = None,
    ):
        """Yield batches of phage-host pairs, one API request per batch.

        Pages through the result with a deterministic ``ORDER BY … LIMIT … OFFSET``,
        so memory stays at one batch and every pair is visited once. A batch can
        be shorter than ``batch_size`` when pairs whose sequence is missing were
        skipped; the iteration stops on the server's ``requested`` count, not on
        the batch length.

        ``where_clause`` must hold conditions only — the iterator adds its own
        ``ORDER BY``, ``LIMIT`` and ``OFFSET``.
        """
        conditions = (where_clause or "").strip()
        if re.search(r"\b(ORDER\s+BY|LIMIT|OFFSET)\b", conditions, re.IGNORECASE):
            raise ValueError(
                "where_clause must contain conditions only; the iterator adds its own "
                "ORDER BY / LIMIT / OFFSET"
            )
        order = "ORDER BY pha.Phage_ID, Phage_Source, pha.Host_ID"
        offset = 0
        previous_first = None
        while True:
            params: Dict[str, Any] = {
                "where": f"{conditions} {order} LIMIT {batch_size} OFFSET {offset}".strip(),
                "limit": batch_size,
                "host_contig_mode": host_contig_mode,
                "phage_contig_mode": phage_contig_mode,
            }
            if host_evidence:
                params["host_evidence"] = list(host_evidence)
            result = self._get("/phage-host-pairs", params)
            batch = self._records_to_df(result.get("data", []))
            if len(batch):
                # Servers before 0.8.0 dropped OFFSET whenever a limit was passed, so
                # every page came back as the first one; stop instead of looping.
                first = tuple(batch.iloc[0].get(k) for k in ("Phage_ID", "Phage_Source", "Host_ID"))
                if first == previous_first:
                    raise RuntimeError(
                        "The API returned the same page twice: it ignores OFFSET. "
                        "Upgrade the API service to PBI-Scope 0.8.0 or later."
                    )
                previous_first = first
                yield batch
            requested = result.get("requested", len(batch))
            if requested < batch_size:
                return
            offset += batch_size

    def close(self):
        """Close the HTTP session."""
        self._session.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    # ── BLAST methods ──────────────────────────────────────────────────────

    def blast_search(
        self,
        sequence: str,
        program: str = "blastn",
        db: Optional[str] = None,
        max_hits: int = 10,
        evalue: float = 1e-5,
    ) -> pd.DataFrame:
        """Search a sequence against BLAST databases via the API.

        Parameters
        ----------
        sequence:
            Query sequence (nucleotide or protein depending on *program*).
        program:
            BLAST program: ``"blastn"``, ``"blastp"``, ``"blastx"``,
            ``"tblastn"``, ``"tblastx"``.
        db:
            Database to search: ``"phages"``, ``"proteins"``, ``"hosts"``,
            ``"private"``, ``"combined"``, or ``None`` for auto-selection.
        max_hits:
            Maximum number of hits to return (server caps at 100).
        evalue:
            E-value threshold.

        Returns
        -------
        pd.DataFrame
            BLAST results in tabular format.
        """
        payload = {
            "sequence": sequence,
            "program": program,
            "max_hits": max_hits,
            "evalue": evalue,
        }
        if db is not None:
            payload["db"] = db
        result = self._post("/blast/search", payload)
        return self._records_to_df(result.get("results", []))

    def list_blast_databases(self) -> Dict:
        """List available BLAST databases and their status.

        Returns
        -------
        dict
            Mapping of database name to info dict with keys:
            ``type`` (nucl/prot), ``exists`` (bool), ``path`` (str).
        """
        result = self._get("/blast/databases")
        return result.get("databases", {})

    def blast_status(self) -> Dict:
        """Get BLAST installation and database status.

        Returns
        -------
        dict
            Keys: ``blast_installed``, ``databases_built``,
            ``available_databases``.
        """
        return self._get("/blast/status")
