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
