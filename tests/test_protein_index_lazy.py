"""The protein index must cost nothing until a protein sequence is asked for.

On a full build it holds about 43 GB of RAM and takes about 17 minutes to open —
two orders of magnitude more than the phage index — yet it was opened by the
background preload of every ``SequenceRetriever``, and by ``get_stats()``, which
reads like a one-line overview call. Documenting the figure is not enough: the
cost has to be announced at the moment it is about to be paid, so that whoever
did not mean to pay it can interrupt.
"""

from __future__ import annotations

import logging
import threading
from unittest.mock import MagicMock, patch

import pytest


class TestNotPreloaded:
    def test_background_preload_leaves_the_protein_index_closed(self, tmp_db, tmp_fasta_files):
        from pbi.sequence_retrieval import SequenceRetriever

        retriever = SequenceRetriever(
            db_path=str(tmp_db),
            phage_fasta_path=str(tmp_fasta_files["phage_fasta"]),
            protein_fasta_path=str(tmp_fasta_files["protein_fasta"]),
            host_fasta_path=str(tmp_fasta_files["host_fasta"]),
            preload=True,
        )
        try:
            retriever.wait_until_ready(timeout=30)
            assert retriever.index_status()["phage"] is True
            assert retriever.index_status()["protein"] is False
            assert retriever.protein_index_state() == "closed"
        finally:
            retriever.close()

    def test_preload_proteins_opts_back_in(self, tmp_db, tmp_fasta_files):
        from pbi.sequence_retrieval import SequenceRetriever

        retriever = SequenceRetriever(
            db_path=str(tmp_db),
            phage_fasta_path=str(tmp_fasta_files["phage_fasta"]),
            protein_fasta_path=str(tmp_fasta_files["protein_fasta"]),
            host_fasta_path=str(tmp_fasta_files["host_fasta"]),
            preload=True,
            preload_proteins=True,
        )
        try:
            retriever.wait_until_ready(timeout=30)
            assert retriever.index_status()["protein"] is True
            assert retriever.protein_index_state() == "open"
        finally:
            retriever.close()


class TestTheWarning:
    def test_the_cost_is_announced_before_the_load(self, retriever, caplog):
        """A WARNING, so it reaches stderr even with no logging configured."""
        with caplog.at_level(logging.WARNING):
            _ = retriever.protein_fasta

        warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert warnings, "loading the protein index produced no warning"
        message = warnings[0].getMessage()
        assert "17 minutes" in message
        assert "43 GB" in message
        assert "interrupt" in message.lower()

    def test_the_warning_precedes_the_load(self, retriever, caplog):
        """Warning after the fact is useless: the 17 minutes are already spent."""
        with caplog.at_level(logging.INFO):
            _ = retriever.protein_fasta

        order = [r.getMessage() for r in caplog.records]
        warned = next(i for i, m in enumerate(order) if "expensive one" in m)
        loading = next(i for i, m in enumerate(order) if "Loading protein FASTA" in m)
        assert warned < loading

    def test_it_is_announced_once_only(self, retriever, caplog):
        _ = retriever.protein_fasta
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            _ = retriever.protein_fasta
            _ = retriever.protein_fasta
        assert not [r for r in caplog.records if "expensive one" in r.getMessage()]


class TestNonBlockingRequest:
    def test_request_returns_at_once_and_opens_in_the_background(self, retriever):
        assert retriever.protein_index_state() == "closed"
        assert retriever.request_protein_index() is False
        assert retriever.protein_index_state() in {"loading", "open"}

        for _ in range(200):
            if retriever.protein_index_state() == "open":
                break
            threading.Event().wait(0.05)
        assert retriever.protein_index_state() == "open"
        assert retriever.request_protein_index() is True

    def test_already_open_reports_true(self, retriever):
        _ = retriever.protein_fasta
        assert retriever.request_protein_index() is True

    def test_two_requests_do_not_start_two_loaders(self, retriever, monkeypatch):
        import pbi.sequence_retrieval as module

        calls = []
        real = module.load_protein_fasta
        gate = threading.Event()

        def slow(path):
            calls.append(path)
            gate.wait(timeout=5)
            return real(path)

        monkeypatch.setattr(module, "load_protein_fasta", slow)
        assert retriever.request_protein_index() is False
        assert retriever.request_protein_index() is False
        gate.set()
        retriever._protein_load_thread.join(timeout=10)
        assert len(calls) == 1


class TestGetStats:
    def test_stats_does_not_open_the_protein_index(self, retriever):
        stats = retriever.get_stats()
        assert retriever.protein_index_state() == "closed"
        assert stats["fasta"]["proteins"] is None
        assert stats["fasta"]["protein_index"] == "closed"
        # The count most callers actually want is the database one, always present.
        assert stats["database"]["proteins"] >= 0

    def test_stats_can_be_asked_to_pay_the_cost(self, retriever):
        stats = retriever.get_stats(load_protein_index=True)
        assert retriever.protein_index_state() == "open"
        assert stats["fasta"]["proteins"] == len(retriever.protein_fasta.keys())
        assert stats["fasta"]["protein_index"] == "open"

    def test_stats_reports_the_count_when_the_index_is_already_open(self, retriever):
        _ = retriever.protein_fasta
        stats = retriever.get_stats()
        assert stats["fasta"]["protein_index"] == "open"
        assert stats["fasta"]["proteins"] == len(retriever.protein_fasta.keys())


class TestSequencesStillWork:
    def test_a_protein_sequence_is_still_served(self, retriever):
        keys = list(retriever.protein_fasta.keys())
        assert keys
        sequence = retriever.protein_fasta[keys[0]][:].seq
        assert sequence


class TestClientWaitsOutTheLoad:
    """The API refuses while an index opens, so the client has to wait for it.

    ``_require_index`` answers 503 with ``Retry-After`` rather than blocking the
    event loop, and the protein index is not preloaded — so the *first* protein
    request of any deployment is refused. A client that does not retry would
    fail every time, which is how this was found: the CI smoke test waited on
    ``sequences_ready``, which no longer covers the protein index, and then saw
    a 503 it read as a failure.
    """

    @staticmethod
    def _response(status, *, payload=None, retry_after="60"):
        import requests as _requests
        resp = MagicMock(spec=_requests.Response)
        resp.status_code = status
        resp.headers = {"Retry-After": retry_after} if status == 503 else {}
        resp.json.return_value = payload or (
            {"detail": "The protein sequence index is still loading"} if status == 503 else {})
        resp.text = ""
        resp.raise_for_status = MagicMock()
        if status >= 400:
            resp.raise_for_status.side_effect = _requests.HTTPError(response=resp)
        return resp

    def _client(self, **kwargs):
        from pbi.api_client import APIClient
        return APIClient("http://mock:8000", timeout=5, **kwargs)

    def test_a_503_is_retried_until_the_index_opens(self):
        client = self._client()
        ok = self._response(200, payload={"count": 2, "sequences": []})
        responses = [self._response(503), self._response(503), ok]
        with patch.object(client._session, "post", side_effect=responses) as request, \
                patch("pbi.api_client.time.sleep") as sleep:
            result = client._post("/proteins", {"query": "SELECT 1"})
        assert result == {"count": 2, "sequences": []}
        assert request.call_count == 3
        assert sleep.call_count == 2
        client.close()

    def test_retrying_polls_more_often_than_retry_after_asks(self):
        """60 s is sized for a full build; a CI-sized index opens in under one."""
        client = self._client()
        responses = [self._response(503), self._response(200, payload={})]
        with patch.object(client._session, "post", side_effect=responses), \
                patch("pbi.api_client.time.sleep") as sleep:
            client._post("/proteins", {"query": "SELECT 1"})
        assert sleep.call_args[0][0] <= client._MAX_RETRY_PAUSE
        client.close()

    def test_retrying_can_be_switched_off(self):
        import requests as _requests
        client = self._client(retry_unavailable=0)
        with patch.object(client._session, "post", return_value=self._response(503)) as request:
            with pytest.raises(_requests.HTTPError):
                client._post("/proteins", {"query": "SELECT 1"})
        assert request.call_count == 1
        client.close()

    def test_it_gives_up_rather_than_waiting_for_ever(self):
        import requests as _requests
        client = self._client(retry_unavailable=0.01)
        with patch.object(client._session, "post", return_value=self._response(503)):
            with pytest.raises(_requests.HTTPError):
                client._post("/proteins", {"query": "SELECT 1"})
        client.close()

    def test_other_errors_are_not_retried(self):
        import requests as _requests
        client = self._client()
        with patch.object(client._session, "post",
                          return_value=self._response(400)) as request:
            with pytest.raises(_requests.HTTPError):
                client._post("/proteins", {"query": "nonsense"})
        assert request.call_count == 1
        client.close()

    def test_a_get_is_retried_too(self):
        client = self._client()
        responses = [self._response(503), self._response(200, payload={"rows": 1})]
        with patch.object(client._session, "get", side_effect=responses), \
                patch("pbi.api_client.time.sleep"):
            assert client._get("/protein-metadata") == {"rows": 1}
        client.close()

    def test_the_retry_loop_still_goes_through_session_get_and_post(self):
        """The seam matters: tests and callers replace ``get``/``post``, not ``request``.

        Routing the retry loop through ``Session.request`` instead silently
        bypassed every mock installed on ``Session.get``, so five tests in
        ``test_host_evidence_queries.py`` left the process and tried to resolve
        a hostname that does not exist.
        """
        client = self._client()
        with patch.object(client._session, "get",
                          return_value=self._response(200, payload={"rows": 0})) as get, \
                patch.object(client._session, "post",
                             return_value=self._response(200, payload={"count": 0})) as post, \
                patch.object(client._session, "request") as request:
            client._get("/phage-metadata", {"limit": 1})
            client._post("/query", {"query": "SELECT 1"})
        assert get.call_count == 1 and post.call_count == 1
        assert request.call_count == 0, "Session.request bypasses the mocks callers install"
        client.close()
