#!/usr/bin/env python3
"""Compare sampled negatives against laboratory-tested ones, on a real dataset.

No public phage database records which phages do *not* infect a host, so
negatives have to be sampled — and a sampling rule can be learned by the model
it is meant to challenge. If you have a dataset of laboratory-tested pairs
(both outcomes), ingested through the private-data path, this measures how much
your choice of negatives changes the answer.

The positives, the features, the model and the splitting rule are identical
across the strategies; only the negatives differ:

  A  laboratory-verified non-interactions from your own dataset
     (``interaction`` labelled ``no_infection`` or another denial label)
  B  pairs drawn by the GC-difference rule of
     ``NegativeExampleGenerator.generate_gc_based_negatives``
  C  pairs drawn at random

Only the pairs of your dataset are used, so the comparison is within one panel
and the three columns are directly comparable. Features are the GC and length
columns the database already holds, which is deliberately a weak feature set:
the question is not how well one can predict host range, but how much the
measured performance depends on where the negatives came from.

Usage
-----
    python scripts/compare_negative_strategies.py --source-db MyLab
    python scripts/compare_negative_strategies.py --source-db MyLab --json out.json

Reads the database read-only through ``pbi.quick_connect()``; needs
scikit-learn.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from typing import Dict, List, Sequence, Tuple

FEATURES = ["Phage_GC", "Host_GC", "GC_Difference", "GC_Ratio", "Phage_Length", "Host_Length"]
GC_THRESHOLD_SWEEP = (0.0, 1.0, 2.0, 5.0, 10.0, 15.0, 20.0)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source-db", required=True, help="the private Source_DB to evaluate")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--folds", type=int, default=5)
    parser.add_argument(
        "--gc-threshold", type=float, default=20.0,
        help="minimum GC difference for strategy B, in percentage points "
             "(the generator's own default is 20.0)")
    parser.add_argument("--json", help="write the full result to this file as JSON")
    return parser.parse_args(argv)


def load_dataset(conn, source_db: str) -> Tuple[Dict, Dict, List, List]:
    """Return phage stats, host stats, laboratory positives and negatives."""
    phages = {
        row[0]: (int(row[1]), float(row[2]))
        for row in conn.execute(
            "SELECT Phage_ID, Length, GC_content FROM fact_phages "
            "WHERE Source_DB = ? AND Length IS NOT NULL AND GC_content IS NOT NULL",
            [source_db],
        ).fetchall()
    }
    hosts = {
        row[0]: (int(row[1]), float(row[2]))
        for row in conn.execute(
            """
            SELECT DISTINCT h.Host_ID, h.Genome_Length, h.GC_Content
            FROM dim_hosts h
            JOIN private_interactions i ON i.Host_ID = h.Host_ID
            WHERE i.Source_DB = ? AND h.Genome_Length IS NOT NULL AND h.GC_Content IS NOT NULL
            """,
            [source_db],
        ).fetchall()
    }

    rows = conn.execute(
        """
        SELECT DISTINCT i.Phage_ID, i.Host_ID, a.asserts_interaction
        FROM private_interactions i
        LEFT JOIN private_phage_host_associations a
               ON a.Phage_ID = i.Phage_ID AND a.Host_ID = i.Host_ID
              AND a.Source_DB = i.Source_DB
              AND a.interaction IS NOT DISTINCT FROM i.interaction
        WHERE i.Source_DB = ?
        """,
        [source_db],
    ).fetchall()
    positives = sorted({(r[0], r[1]) for r in rows if r[2] is None or r[2]})
    negatives = sorted({(r[0], r[1]) for r in rows if r[2] is False} - set(positives))
    return phages, hosts, positives, negatives


def featurise(pairs, label, phages, hosts):
    import pandas as pd

    rows = []
    for phage_id, host_id in pairs:
        if phage_id not in phages or host_id not in hosts:
            continue
        p_len, p_gc = phages[phage_id]
        h_len, h_gc = hosts[host_id]
        rows.append(
            {
                "Phage_ID": phage_id, "Host_ID": host_id, "Label": label,
                "Phage_GC": p_gc, "Host_GC": h_gc,
                "GC_Difference": abs(p_gc - h_gc),
                "GC_Ratio": p_gc / h_gc if h_gc else None,
                "Phage_Length": p_len, "Host_Length": h_len,
            }
        )
    return pd.DataFrame(rows)


def evaluate(positives_frame, negatives_frame, name, folds, seed):
    import numpy as np
    import pandas as pd
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    from sklearn.model_selection import GroupKFold
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    if negatives_frame.empty:
        return {"negatives": name, "not_measurable": "the strategy produced no candidate pair"}

    data = pd.concat([positives_frame, negatives_frame], ignore_index=True).dropna(subset=FEATURES)
    X, y = data[FEATURES].values, data["Label"].values
    scores = {}
    models = (
        ("logistic_regression", make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000))),
        ("random_forest", RandomForestClassifier(n_estimators=300, random_state=seed, n_jobs=4)),
    )
    # Grouped splits only: a random split lets the same phage or strain appear
    # on both sides and inflates every column equally.
    for model_name, model in models:
        for split_name, groups in (("host_disjoint", data["Host_ID"].values),
                                   ("phage_disjoint", data["Phage_ID"].values)):
            fold_scores = []
            for train_idx, test_idx in GroupKFold(n_splits=folds).split(X, y, groups=groups):
                if len(set(y[test_idx])) < 2:
                    continue
                model.fit(X[train_idx], y[train_idx])
                fold_scores.append(roc_auc_score(y[test_idx], model.predict_proba(X[test_idx])[:, 1]))
            scores[f"{model_name}|{split_name}"] = {
                "roc_auc_mean": round(float(np.mean(fold_scores)), 3),
                "roc_auc_sd": round(float(np.std(fold_scores)), 3),
                "folds": len(fold_scores),
            }
    return {
        "negatives": name,
        "n_positive": int((data["Label"] == 1).sum()),
        "n_negative": int((data["Label"] == 0).sum()),
        "mean_gc_difference_negatives": round(float(negatives_frame["GC_Difference"].mean()), 2),
        "scores": scores,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        import pbi
    except ImportError:
        print("pbi is not importable; install it with `pip install -e .`", file=sys.stderr)
        return 2

    retriever = pbi.quick_connect()
    phages, hosts, positives, lab_negatives = load_dataset(retriever.conn, args.source_db)
    if not positives:
        print(f"No private interactions found for Source_DB '{args.source_db}'.", file=sys.stderr)
        return 1
    if not lab_negatives:
        print(
            f"'{args.source_db}' records no tested non-interactions, so there is nothing to\n"
            "compare against. Label them `no_infection` at ingestion to use this script.",
            file=sys.stderr,
        )
        return 1

    rng = random.Random(args.seed)
    positive_set = set(positives)
    tested = positive_set | set(lab_negatives)
    n = len(positive_set)

    pos_frame = featurise(sorted(positive_set), 1, phages, hosts)
    neg_a = featurise(rng.sample(lab_negatives, min(n, len(lab_negatives))), 0, phages, hosts)

    # Every untested pair within the panel, with its GC difference.
    candidates = [
        (phage_id, host_id, abs(phages[phage_id][1] - hosts[host_id][1]))
        for phage_id in phages
        for host_id in hosts
        if (phage_id, host_id) not in positive_set
    ]
    sweep = {t: sum(1 for *_, diff in candidates if diff >= t) for t in GC_THRESHOLD_SWEEP}
    largest = max((diff for *_, diff in candidates), default=0.0)

    threshold = args.gc_threshold
    pool = [(p, h) for p, h, diff in candidates if diff >= threshold]
    if len(pool) < n:
        usable = [t for t in sorted(sweep, reverse=True) if sweep[t] >= n]
        fallback = usable[0] if usable else None
        print(
            f"note: a GC difference of >= {threshold} points yields {len(pool)} candidate pair(s) "
            f"for {n} positives; the largest difference available in this dataset is "
            f"{largest:.2f} points."
            + (f" Falling back to >= {fallback} points." if fallback is not None else ""),
            file=sys.stderr,
        )
        threshold = fallback
        pool = [] if threshold is None else [(p, h) for p, h, diff in candidates if diff >= threshold]
    rng.shuffle(pool)
    neg_b = featurise(pool[:n], 0, phages, hosts)

    random_pool = [(p, h) for p, h, _ in candidates]
    rng.shuffle(random_pool)
    neg_c = featurise(random_pool[:n], 0, phages, hosts)

    def overlap(frame):
        if frame.empty:
            return {"pairs": 0, "tested_in_the_laboratory": 0, "of_those_actually_interactions": 0}
        pairs = set(map(tuple, frame[["Phage_ID", "Host_ID"]].values))
        in_tested = pairs & tested
        return {
            "pairs": len(pairs),
            "tested_in_the_laboratory": len(in_tested),
            "of_those_actually_interactions": len(in_tested & positive_set),
        }

    result = {
        "source_db": args.source_db,
        "seed": args.seed,
        "dataset": {
            "phages": len(phages),
            "host_strains": len(hosts),
            "tested_pairs": len(tested),
            "laboratory_interactions": len(positive_set),
            "laboratory_non_interactions": len(lab_negatives),
        },
        "gc_rule": {
            "requested_threshold": args.gc_threshold,
            "threshold_used": threshold,
            "candidates_at_each_threshold": {str(k): v for k, v in sweep.items()},
            "largest_gc_difference_available": round(largest, 2),
        },
        "sampled_negatives_that_were_actually_tested": {
            "gc_based": overlap(neg_b),
            "random": overlap(neg_c),
        },
        "experiments": [
            evaluate(pos_frame, neg_a, "A_laboratory_verified", args.folds, args.seed),
            evaluate(pos_frame, neg_b, f"B_gc_sampled_min_difference_{threshold}", args.folds, args.seed),
            evaluate(pos_frame, neg_c, "C_random_sampled", args.folds, args.seed),
        ],
    }

    print(json.dumps(result, indent=2))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
