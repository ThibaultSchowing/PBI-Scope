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
import time
from typing import Optional, Dict, List, Any, Sequence, Union

import pandas as pd
import requests

import os

logger = logging.getLogger(__name__)


def _detail(resp: "requests.Response") -> str:
    """The API's own explanation for a refusal, when it sent one."""
    try:
        return str(resp.json().get("detail", resp.text))[:300]
    except ValueError:
        return resp.text[:300]


class APIClient:
    """Client that provides a SequenceRetriever-like interface over HTTP.

    Parameters
    ----------
    base_url:
        Base URL of the PBI API (e.g. ``"http://pbi-api:8000"``).
    timeout:
        HTTP request timeout in seconds, per request.
    retry_unavailable:
        How long, in total seconds, to keep retrying a route that answers ``503``
        because a sequence index is still being opened. The API refuses rather
        than blocking its event loop, so a client that does not retry sees the
        first protein sequence request of a deployment fail outright. ``0``
        disables retrying and raises on the first ``503``.

    The API key is read from the ``PBI_API_KEY`` environment variable; there is
    no constructor argument for it.
    """

    #: Longest single pause between retries, whatever ``Retry-After`` suggests.
    #: The header is a hint and the server sends a figure sized for a full
    #: build's protein index; a small build opens in under a second, so polling
    #: more often costs nothing and saves a minute of waiting on nothing.
    _MAX_RETRY_PAUSE = 10.0

    def __init__(self, base_url: str = "http://localhost:8000", timeout: int = 120,
                 retry_unavailable: float = 1200.0):
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._retry_unavailable = max(0.0, float(retry_unavailable))
        self._session = requests.Session()
        self._session.headers.update({"Content-Type": "application/json"})
        key = os.getenv("PBI_API_KEY")
        if key:
            self._session.headers["X-API-Key"] = key

    # ── Internal helpers ──────────────────────────────────────────────────

    @staticmethod
    def _retry_after(resp: "requests.Response") -> float:
        """Seconds to wait before retrying, from the ``Retry-After`` header."""
        try:
            return max(1.0, float(resp.headers.get("Retry-After", 5)))
        except (TypeError, ValueError):
            # An HTTP-date is legal in that header but no PBI route sends one.
            return 5.0

    def _request(self, method: str, path: str, *, params: Optional[Dict] = None,
                 json_data: Optional[Dict] = None) -> "requests.Response":
        """Send one request, retrying while the server reports 503.

        A ``503`` from this API means an index the route needs is still being
        opened — the protein index takes about 17 minutes on a full build, and
        is not opened until something asks for a protein sequence. The server
        answers rather than blocking, so waiting is the client's job.

        Each attempt goes through ``Session.get`` / ``Session.post`` with the
        same arguments a single un-retried call used, rather than through
        ``Session.request``: those two are the seam the tests replace, and one
        indirection further down is invisible to them.
        """
        url = f"{self._base_url}{path}"
        if method == "GET":
            def send():
                return self._session.get(url, params=params, timeout=self._timeout)
        else:
            def send():
                return self._session.post(url, json=json_data, timeout=self._timeout)
        deadline = time.monotonic() + self._retry_unavailable
        announced = False
        while True:
            resp = send()
            if resp.status_code != 503 or self._retry_unavailable <= 0:
                resp.raise_for_status()
                return resp
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.error("%s %s still unavailable after %.0fs: %s", method, path,
                             self._retry_unavailable, _detail(resp))
                resp.raise_for_status()
                return resp
            if not announced:
                budget = (f"{self._retry_unavailable / 60:.0f} min"
                          if self._retry_unavailable >= 60 else
                          f"{self._retry_unavailable:.0f}s")
                logger.warning(
                    "⏳ %s %s answered 503 — %s Waiting up to %s for it; "
                    "pass retry_unavailable=0 to fail immediately instead.",
                    method, path, _detail(resp), budget)
                announced = True
            time.sleep(min(self._retry_after(resp), self._MAX_RETRY_PAUSE, remaining))

    def _get(self, path: str, params: Optional[Dict] = None) -> Dict:
        """Make a GET request and return JSON."""
        return self._request("GET", path, params=params).json()

    def _post(self, path: str, json_data: Optional[Dict] = None) -> Dict:
        """Make a POST request and return JSON."""
        return self._request("POST", path, json_data=json_data).json()

    def _get_text(self, path: str, params: Optional[Dict] = None) -> str:
        """Make a GET request and return plain text."""
        return self._request("GET", path, params=params).text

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
        phage_contig_mode: str = "concat",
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

    # ── Interactions, conditions, measurements, compounds (0.10.0) ─────────
    #
    # These mirror the retriever's accessors of the same names, so code can
    # move between a local build and a served one by swapping the object. One
    # difference is deliberate and visible: the retriever returns an empty
    # frame on a database older than 0.10.0, while the API answers **400**, so
    # these raise. A remote client cannot inspect the schema, and an empty
    # result would be indistinguishable from "nothing was recorded".

    def get_private_interactions(
        self,
        source_db: Optional[str] = None,
        interaction: Optional[str] = None,
        asserts_interaction: Optional[bool] = None,
        has_condition: Optional[bool] = None,
        limit: Optional[int] = 1000,
    ) -> pd.DataFrame:
        """Private interaction rows with their own labels and identities.

        ``phage_host_associations`` holds asserted, condition-free interactions
        only, so a tested non-infection, or a pair tested only under an
        antibiotic, is not there. This is how to reach those.

        Parameters
        ----------
        source_db:
            Keep one private source only.
        interaction:
            Keep one label only, compared case-insensitively.
        asserts_interaction:
            True for asserted interactions, False for tested non-interactions,
            None for both.
        has_condition:
            True for observations made under a perturbation, False for plain
            phage-host tests, None for both.
        limit:
            Maximum rows to return.
        """
        params: Dict[str, Any] = {"limit": limit}
        if source_db:
            params["source_db"] = source_db
        if interaction is not None:
            params["interaction"] = interaction
        if asserts_interaction is not None:
            params["asserts_interaction"] = asserts_interaction
        if has_condition is not None:
            params["has_condition"] = has_condition
        result = self._get("/interactions", params)
        return self._records_to_df(result.get("data", []))

    def get_interaction_conditions(
        self,
        interaction_id: Optional[str] = None,
        source_db: Optional[str] = None,
        agent: Optional[str] = None,
        compound: Optional[str] = None,
        condition_type: Optional[str] = None,
        where_clause: Optional[str] = None,
        limit: Optional[int] = 1000,
    ) -> pd.DataFrame:
        """What was applied to the bacterium, per interaction.

        The compound's name, InChIKey and molecular weight come back with the
        dose, so reading a concentration does not need a second request.

        Parameters
        ----------
        interaction_id:
            One interaction only.
        source_db:
            One private source only.
        agent:
            The agent as written, matched case-insensitively.
        compound:
            A ``Compound_Key``. Matches the *resolved* molecule, so it finds
            rows whatever spelling of the name they used.
        condition_type:
            ``compound``, ``genetic``, ``physical`` or ``none``.
        where_clause:
            SQL WHERE fragment.
        limit:
            Maximum rows to return.
        """
        params: Dict[str, Any] = {"limit": limit}
        for key, value in (
            ("interaction_id", interaction_id),
            ("source_db", source_db),
            ("agent", agent),
            ("compound", compound),
            ("condition_type", condition_type),
            ("where", where_clause),
        ):
            if value is not None:
                params[key] = value
        result = self._get("/interaction-conditions", params)
        return self._records_to_df(result.get("data", []))

    def get_interaction_measurements(
        self,
        interaction_id: Optional[str] = None,
        source_db: Optional[str] = None,
        metric: Optional[str] = None,
        call: Optional[str] = None,
        summary_only: bool = False,
        where_clause: Optional[str] = None,
        limit: Optional[int] = 1000,
    ) -> pd.DataFrame:
        """What was measured, per interaction.

        One interaction can have several rows: a plaque radius and a cell length
        from one assay are two measurements of one observation.

        Parameters
        ----------
        interaction_id:
            One interaction only.
        source_db:
            One private source only.
        metric:
            ``plaque_radius_mm``, ``MIC``, ``FICI``, ... An open vocabulary.
        call:
            ``synergy``, ``additive``, ``indifferent``, ``antagonistic``. The
            thresholds that produced it are returned beside it, because
            published work does not agree on the cutoffs.
        summary_only:
            Drop rows carrying an ``Observation_Index``, keeping summary rows
            only. Without it, averaging ``Value`` mixes a mean into the
            population it summarises.
        where_clause:
            SQL WHERE fragment.
        limit:
            Maximum rows to return.
        """
        params: Dict[str, Any] = {"limit": limit, "summary_only": summary_only}
        for key, value in (
            ("interaction_id", interaction_id),
            ("source_db", source_db),
            ("metric", metric),
            ("call", call),
            ("where", where_clause),
        ):
            if value is not None:
                params[key] = value
        result = self._get("/interaction-measurements", params)
        return self._records_to_df(result.get("data", []))

    def get_interaction_attributes(
        self,
        interaction_id: Optional[str] = None,
        source_db: Optional[str] = None,
        attribute_key: Optional[str] = None,
        numeric_only: bool = False,
        where_clause: Optional[str] = None,
        limit: Optional[int] = 1000,
    ) -> pd.DataFrame:
        """Columns a dataset carried that PBI-Scope does not model.

        ``attribute_value`` is the text as written; ``attribute_value_num`` holds
        the number where it parsed as one.

        Parameters
        ----------
        interaction_id:
            One interaction only.
        source_db:
            One private source only.
        attribute_key:
            One column name only, matched case-insensitively.
        numeric_only:
            Keep only values that parsed as a number.
        where_clause:
            SQL WHERE fragment.
        limit:
            Maximum rows to return.
        """
        params: Dict[str, Any] = {"limit": limit, "numeric_only": numeric_only}
        for key, value in (
            ("interaction_id", interaction_id),
            ("source_db", source_db),
            ("attribute_key", attribute_key),
            ("where", where_clause),
        ):
            if value is not None:
                params[key] = value
        result = self._get("/interaction-attributes", params)
        return self._records_to_df(result.get("data", []))

    def get_compounds(
        self,
        compound: Optional[str] = None,
        name: Optional[str] = None,
        key_type: Optional[str] = None,
        used_only: bool = False,
        where_clause: Optional[str] = None,
        limit: Optional[int] = 1000,
    ) -> pd.DataFrame:
        """The compound dimension.

        Shared rather than private: a compound is not confidential, only a
        measurement made with it is.

        Parameters
        ----------
        compound:
            One ``Compound_Key``.
        name:
            Match the name, case-insensitively.
        key_type:
            ``inchikey`` or ``name``. Passing ``name`` is the quickest way to
            see what a build failed to resolve to a structure.
        used_only:
            Keep only compounds some condition refers to.
        where_clause:
            SQL WHERE fragment.
        limit:
            Maximum rows to return.
        """
        params: Dict[str, Any] = {"limit": limit, "used_only": used_only}
        for key, value in (
            ("compound", compound),
            ("name", name),
            ("key_type", key_type),
            ("where", where_clause),
        ):
            if value is not None:
                params[key] = value
        result = self._get("/compounds", params)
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
        host_contig_mode: str = "concat",
        phage_contig_mode: str = "concat",
        host_evidence: Optional[Sequence[str]] = None,
    ):
        """Yield batches of phage-host pairs, one API request per batch.

        ``host_contig_mode`` defaults to ``"concat"``, matching
        ``get_phage_host_pairs`` here, both methods on ``SequenceRetriever``, and
        the ``/phage-host-pairs`` endpoint's own default. It used to be
        ``"first"``, which overrode that endpoint default and returned the longest
        contig of a draft assembly instead of its genome — so swapping
        ``SequenceRetriever`` for ``APIClient`` silently changed the sequences.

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
