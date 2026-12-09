"""Tests for ``scripts/compare_negative_strategies.py``.

The script's result is a measurement, so what is pinned here is its contract:
which pairs it treats as positives and negatives, that it refuses a dataset it
cannot measure instead of inventing one, and that the GC rule's threshold
fallback reports rather than hides an empty candidate pool.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "compare_negative_strategies.py"

pytest.importorskip("sklearn", reason="the comparison needs scikit-learn")


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("compare_negative_strategies", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _database(tmp_path, rows, phage_gc=None, host_gc=None):
    """A database holding one private source's interactions and measurements."""
    conn = duckdb.connect(str(tmp_path / "db.duckdb"))
    phages = sorted({r[0] for r in rows})
    hosts = sorted({r[1] for r in rows})
    conn.execute(
        """
        CREATE TABLE fact_phages (Phage_ID VARCHAR, Source_DB VARCHAR,
                                  Length BIGINT, GC_content DOUBLE);
        CREATE TABLE dim_hosts (Host_ID VARCHAR, Genome_Length BIGINT,
                                GC_Content DOUBLE, source_type VARCHAR);
        CREATE TABLE private_interactions (Phage_ID VARCHAR, Host_ID VARCHAR,
                                           Source_DB VARCHAR, interaction VARCHAR);
        CREATE TABLE private_phage_host_associations (Phage_ID VARCHAR, Host_ID VARCHAR,
                                                      Source_DB VARCHAR, interaction VARCHAR,
                                                      asserts_interaction BOOLEAN);
        """
    )
    for index, phage in enumerate(phages):
        gc = (phage_gc or {}).get(phage, 50.0 + index)
        conn.execute("INSERT INTO fact_phages VALUES (?, 'Lab', 50000, ?)", [phage, gc])
    for index, host in enumerate(hosts):
        gc = (host_gc or {}).get(host, 57.0 + index * 0.1)
        conn.execute("INSERT INTO dim_hosts VALUES (?, 5000000, ?, 'private')", [host, gc])
    for phage, host, label in rows:
        asserts = label != "no_infection"
        conn.execute("INSERT INTO private_interactions VALUES (?, ?, 'Lab', ?)", [phage, host, label])
        conn.execute(
            "INSERT INTO private_phage_host_associations VALUES (?, ?, 'Lab', ?, ?)",
            [phage, host, label, asserts],
        )
    return conn


class TestLoadDataset:
    def test_splits_on_the_asserts_flag(self, script, tmp_path):
        conn = _database(
            tmp_path,
            [("P1", "H1", "infection"), ("P1", "H2", "no_infection"), ("P2", "H1", "lysogenic")],
        )
        phages, hosts, positives, negatives = script.load_dataset(conn, "Lab")
        assert positives == [("P1", "H1"), ("P2", "H1")]
        assert negatives == [("P1", "H2")]
        assert set(phages) == {"P1", "P2"} and set(hosts) == {"H1", "H2"}
        conn.close()

    def test_a_pair_tested_both_ways_is_a_positive_only(self, script, tmp_path):
        conn = _database(
            tmp_path, [("P1", "H1", "infection"), ("P1", "H1", "no_infection")]
        )
        _, _, positives, negatives = script.load_dataset(conn, "Lab")
        assert positives == [("P1", "H1")]
        assert negatives == []
        conn.close()

    def test_rows_without_a_measurement_are_left_out(self, script, tmp_path):
        conn = _database(tmp_path, [("P1", "H1", "infection"), ("P2", "H2", "no_infection")])
        conn.execute("UPDATE fact_phages SET GC_content = NULL WHERE Phage_ID = 'P2'")
        phages, _, _, _ = script.load_dataset(conn, "Lab")
        assert set(phages) == {"P1"}
        conn.close()

    def test_another_source_is_not_mixed_in(self, script, tmp_path):
        conn = _database(tmp_path, [("P1", "H1", "infection")])
        conn.execute("INSERT INTO private_interactions VALUES ('X1', 'H9', 'Other', 'infection')")
        _, _, positives, _ = script.load_dataset(conn, "Lab")
        assert positives == [("P1", "H1")]
        conn.close()


class TestFeatures:
    def test_gc_difference_is_absolute_and_pairs_are_labelled(self, script, tmp_path):
        frame = script.featurise(
            [("P1", "H1")], 0, {"P1": (50000, 45.0)}, {"H1": (5000000, 57.0)}
        )
        assert frame.loc[0, "GC_Difference"] == pytest.approx(12.0)
        assert frame.loc[0, "Label"] == 0

    def test_a_pair_without_both_genomes_is_dropped(self, script):
        frame = script.featurise([("P1", "H9")], 1, {"P1": (1, 50.0)}, {})
        assert frame.empty


class TestRefusals:
    def test_a_dataset_with_no_negatives_is_refused(self, script, tmp_path, monkeypatch, capsys):
        conn = _database(tmp_path, [("P1", "H1", "infection"), ("P2", "H2", "infection")])
        monkeypatch.setattr(script, "load_dataset", lambda *_: ({}, {}, [("P1", "H1")], []))
        monkeypatch.setitem(sys.modules, "pbi", _FakePbi(conn))
        assert script.main(["--source-db", "Lab"]) == 1
        assert "records no tested non-interactions" in capsys.readouterr().err
        conn.close()

    def test_an_unknown_source_is_refused(self, script, tmp_path, monkeypatch, capsys):
        conn = _database(tmp_path, [("P1", "H1", "infection")])
        monkeypatch.setitem(sys.modules, "pbi", _FakePbi(conn))
        assert script.main(["--source-db", "NoSuchSource"]) == 1
        assert "No private interactions found" in capsys.readouterr().err
        conn.close()


class _FakePbi:
    """Stand-in for the ``pbi`` package: only ``quick_connect().conn`` is used."""

    def __init__(self, conn):
        self._conn = conn

    def quick_connect(self):
        class _Retriever:
            pass

        retriever = _Retriever()
        retriever.conn = self._conn
        return retriever


class TestEndToEnd:
    def test_it_reports_an_empty_gc_pool_and_falls_back(self, script, tmp_path, monkeypatch, capsys):
        """The default 20-point rule can be unsatisfiable within one genus."""
        rows = []
        for index in range(12):
            rows.append((f"P{index}", f"H{index}", "infection"))
            rows.append((f"P{index}", f"H{(index + 1) % 12}", "no_infection"))
        # Every phage near 50% GC, every host near 57%: no pair 20 points apart.
        conn = _database(
            tmp_path, rows,
            phage_gc={f"P{i}": 49.0 + i * 0.2 for i in range(12)},
            host_gc={f"H{i}": 56.5 + i * 0.1 for i in range(12)},
        )
        monkeypatch.setitem(sys.modules, "pbi", _FakePbi(conn))
        out = tmp_path / "result.json"
        assert script.main(["--source-db", "Lab", "--folds", "2", "--json", str(out)]) == 0

        captured = capsys.readouterr()
        assert "largest difference available" in captured.err
        result = json.loads(out.read_text())
        assert result["gc_rule"]["candidates_at_each_threshold"]["20.0"] == 0
        assert result["gc_rule"]["largest_gc_difference_available"] < 20.0
        names = [e["negatives"] for e in result["experiments"]]
        assert names[0] == "A_laboratory_verified" and names[2] == "C_random_sampled"
        conn.close()

    def test_a_strategy_with_no_candidates_is_reported_not_scored(self, script, tmp_path):
        empty = pd.DataFrame(columns=["GC_Difference"])
        result = script.evaluate(pd.DataFrame(), empty, "B_gc", folds=2, seed=1)
        assert result["not_measurable"]
