#!/usr/bin/env python3
"""Attach PhageScope host provenance to PBI-Scope phage metadata.

Replicates the matching semantics documented by the upstream provenance package:

1. trim surrounding whitespace from the accession and the host annotation;
2. casefold the source database and apply :data:`SOURCE_ALIASES`;
3. match on ``(accession, source database)`` — never on accession alone, because
   IMGVR and MetaVR share ``IMGVR_UViG_*`` identifiers and disagree on evidence;
4. require the host annotation to agree with the snapshot's ``host_raw``;
5. transfer provenance only for ``matched`` rows.

Every input row produces exactly one output row carrying a
``Provenance_Match_Status``. Unmatched rows keep empty provenance fields and
**must not** be counted as predicted, source-provided or missing.

The upstream package ships its own reference reconciler, which uses a disk-backed
SQLite index and expects a user's exported TSV. This script does the same join in
DuckDB against the derived parquet so it runs inside the pipeline container in
seconds with no scratch space. The two are expected to agree; the upstream script
is kept in the provenance package as an independent cross-check.

Note:
    ``source_provided_unspecified`` does not mean experimentally validated. The
    snapshot records no per-association experimental evidence, so an
    experiment-only subset cannot be derived. See ``docs/database/host-resolution.md``.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import duckdb

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
LOGGER = logging.getLogger(__name__)

#: PBI-Scope source label (casefolded) -> upstream ``source_database``.
#:
#: Both divergences are produced by our own ``_normalize_source_db()`` in
#: ``download_public_file.py``, which derives labels from our config keys — they
#: are not upstream inconsistencies. The upstream package documents the IMGVR
#: alias only, and its reference reconciler handles only that one, so a run
#: against our labels would silently report every TYMEFLIES record as
#: ``not_found``. Hence :func:`check_source_coverage`, which fails loudly instead.
SOURCE_ALIASES = {
    "imgvr": "IMG_VR",
    "tymeflies": "TYMEFLIES_Viral",
}

OUTPUT_COLUMNS = [
    "Phage_ID",
    "Source_DB",
    "Host_Evidence",
    "Host_Method",
    "Experimental_Evidence_Status",
    "Provenance_Match_Status",
    "Provenance_Snapshot_Date",
]

MATCH_STATUSES = (
    "matched",
    "host_mismatch",
    "not_found",
    "ambiguous_key",
    "missing_key",
)


def _alias_case_expr(column: str) -> str:
    """SQL mapping our source label to the upstream spelling."""
    whens = "\n                ".join(
        f"WHEN lower(trim({column})) = '{ours}' THEN '{theirs}'"
        for ours, theirs in sorted(SOURCE_ALIASES.items())
    )
    return f"CASE\n                {whens}\n                ELSE trim({column})\n            END"


def check_source_coverage(
    conn: duckdb.DuckDBPyConnection,
    allow_absent: set[str],
) -> dict:
    """Fail unless every source label in the metadata exists in the snapshot.

    Without this, a label our normalization renames (TYMEFLIES, IMGVR) degrades
    into a uniformly ``not_found`` source and the run still looks successful,
    just with a lower match rate. A missing alias is a bug, not a data gap, so
    it should stop the pipeline.
    """
    rows = conn.execute(
        """
        SELECT m.Source_DB AS ours, m.Upstream_Source AS mapped,
               p.Source_Database IS NOT NULL AS present,
               COUNT(*) AS n
        FROM metadata m
        LEFT JOIN (SELECT DISTINCT Source_Database FROM provenance) p
               ON p.Source_Database = m.Upstream_Source
        GROUP BY ALL
        ORDER BY ours
        """
    ).fetchall()

    missing = {
        ours: n
        for ours, _mapped, present, n in rows
        if not present and (ours or "") .strip() and ours not in allow_absent
    }
    coverage = {ours: {"upstream": mapped, "present": bool(present), "rows": n}
                for ours, mapped, present, n in rows}

    if missing:
        detail = ", ".join(f"{k} ({v:,} rows)" for k, v in sorted(missing.items()))
        raise SystemExit(
            "These PBI-Scope source labels do not exist in the provenance snapshot: "
            f"{detail}.\nAdd the mapping to SOURCE_ALIASES in "
            "workflow/scripts/preprocessing/reconcile_host_provenance.py, or pass "
            "--allow-absent-source for a source the snapshot genuinely does not cover."
        )
    return coverage


def reconcile(
    metadata_csv: Path,
    provenance_parquet: Path,
    output_csv: Path,
    summary_json: Path | None = None,
    allow_absent: set[str] | None = None,
) -> dict:
    """Join metadata to provenance and write the reconciliation table."""
    allow_absent = allow_absent or set()
    conn = duckdb.connect(":memory:")

    conn.execute(
        f"""
        CREATE VIEW metadata AS
        SELECT
            -- COALESCE every key field: read_csv(all_varchar) yields NULL for an
            -- empty field, and NULL = '' is NULL, so without this an empty
            -- identifier falls through the missing_key test into not_found.
            COALESCE(trim(Phage_ID), '') AS Phage_ID,
            COALESCE(trim(Source_DB), '') AS Source_DB,
            {_alias_case_expr('Source_DB')} AS Upstream_Source,
            COALESCE(trim(Host), '') AS Host
        FROM read_csv('{metadata_csv.as_posix()}', header=true, all_varchar=true,
                      ignore_errors=true, null_padding=true)
        """
    )
    conn.execute(
        f"""
        CREATE VIEW provenance AS
        SELECT * FROM read_parquet('{provenance_parquet.as_posix()}')
        """
    )

    coverage = check_source_coverage(conn, allow_absent)

    # Keys appearing more than once upstream cannot be resolved: the package is
    # explicit that no record may be chosen arbitrarily.
    conn.execute(
        """
        CREATE VIEW provenance_keyed AS
        SELECT Phage_Accession, Source_Database,
               ANY_VALUE(Host_Raw)                     AS Host_Raw,
               ANY_VALUE(Host_Evidence)                AS Host_Evidence,
               ANY_VALUE(Host_Method)                  AS Host_Method,
               ANY_VALUE(Experimental_Evidence_Status) AS Experimental_Evidence_Status,
               ANY_VALUE(Snapshot_Date)                AS Snapshot_Date,
               COUNT(*)                                AS n_records
        FROM provenance
        GROUP BY Phage_Accession, Source_Database
        """
    )

    conn.execute(
        """
        CREATE VIEW reconciled AS
        WITH joined AS (
            SELECT
                m.Phage_ID,
                m.Source_DB,
                m.Host,
                p.Phage_Accession,
                p.Host_Raw,
                p.Host_Evidence,
                p.Host_Method,
                p.Experimental_Evidence_Status,
                p.Snapshot_Date,
                p.n_records
            FROM metadata m
            LEFT JOIN provenance_keyed p
                   ON p.Phage_Accession = m.Phage_ID
                  AND p.Source_Database = m.Upstream_Source
        ),
        classified AS (
            SELECT *,
                CASE
                    WHEN Phage_ID = '' OR Source_DB = ''   THEN 'missing_key'
                    WHEN Phage_Accession IS NULL           THEN 'not_found'
                    WHEN n_records <> 1                    THEN 'ambiguous_key'
                    WHEN trim(Host) <> trim(Host_Raw)      THEN 'host_mismatch'
                    ELSE 'matched'
                END AS status
            FROM joined
        )
        SELECT
            Phage_ID,
            Source_DB,
            CASE WHEN status = 'matched' THEN Host_Evidence ELSE '' END AS Host_Evidence,
            CASE WHEN status = 'matched' THEN Host_Method ELSE '' END AS Host_Method,
            CASE WHEN status = 'matched' THEN Experimental_Evidence_Status ELSE '' END
                AS Experimental_Evidence_Status,
            status AS Provenance_Match_Status,
            CASE WHEN status = 'matched' THEN Snapshot_Date ELSE '' END
                AS Provenance_Snapshot_Date
        FROM classified
        """
    )

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    conn.execute(
        f"""
        COPY (
            SELECT {', '.join(OUTPUT_COLUMNS)}
            FROM reconciled
            ORDER BY Phage_ID, Source_DB
        ) TO '{output_csv.as_posix()}' (HEADER, DELIMITER ',')
        """
    )

    status_counts = dict(
        conn.execute(
            "SELECT Provenance_Match_Status, COUNT(*) FROM reconciled "
            "GROUP BY 1 ORDER BY 1"
        ).fetchall()
    )
    # Evidence counts are over matched rows only, mirroring the upstream summary.
    evidence_counts = dict(
        conn.execute(
            "SELECT Host_Evidence, COUNT(*) FROM reconciled "
            "WHERE Provenance_Match_Status = 'matched' GROUP BY 1 ORDER BY 1"
        ).fetchall()
    )
    snapshots = sorted(
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT Provenance_Snapshot_Date FROM reconciled "
            "WHERE Provenance_Match_Status = 'matched'"
        ).fetchall()
    )
    total = sum(status_counts.values())
    matched = status_counts.get("matched", 0)
    conn.close()

    summary = {
        "input_rows": total,
        "match_status_counts": {s: status_counts.get(s, 0) for s in MATCH_STATUSES},
        "matched_rows": matched,
        "match_rate": round(matched / total, 6) if total else 0.0,
        "evidence_counts_matched_only": evidence_counts,
        "snapshot_dates": snapshots,
        "source_coverage": coverage,
        "aliases_applied": SOURCE_ALIASES,
        "provenance_table": provenance_parquet.name,
    }

    LOGGER.info(
        "✅ %s / %s rows matched (%.2f%%)",
        f"{matched:,}", f"{total:,}", 100 * summary["match_rate"],
    )
    for status in MATCH_STATUSES:
        if status != "matched" and status_counts.get(status):
            LOGGER.warning("   %s: %s rows", status, f"{status_counts[status]:,}")

    if summary_json:
        summary_json.parent.mkdir(parents=True, exist_ok=True)
        summary_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def _run_from_snakemake() -> int:
    """Entry point when invoked through a Snakemake ``script:`` directive."""
    cfg = snakemake.config.get("host_provenance", {}) or {}  # noqa: F821
    reconcile(
        metadata_csv=Path(str(snakemake.input.phage_data)),       # noqa: F821
        provenance_parquet=Path(str(snakemake.input.provenance)),  # noqa: F821
        output_csv=Path(str(snakemake.output.reconciliation)),     # noqa: F821
        summary_json=Path(str(snakemake.output.summary)),          # noqa: F821
        allow_absent=set(cfg.get("allow_absent_sources") or []),
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--metadata", required=True, type=Path,
                        help="Merged phage metadata CSV (Phage_ID, Source_DB, Host)")
    parser.add_argument("--provenance", required=True, type=Path,
                        help="Derived host-provenance parquet")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--summary", type=Path, default=None)
    parser.add_argument("--allow-absent-source", action="append", default=[],
                        metavar="SOURCE_DB",
                        help="A source label the snapshot genuinely does not cover; "
                             "repeatable. Use only for real gaps, never for a missing alias.")
    args = parser.parse_args(argv)

    for path in (args.metadata, args.provenance):
        if not path.exists():
            raise SystemExit(f"Missing input: {path}")

    reconcile(
        metadata_csv=args.metadata,
        provenance_parquet=args.provenance,
        output_csv=args.output,
        summary_json=args.summary,
        allow_absent=set(args.allow_absent_source),
    )
    return 0


if "snakemake" in globals():
    _run_from_snakemake()
elif __name__ == "__main__":
    sys.exit(main())
