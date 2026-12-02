#!/usr/bin/env python3
"""Derive the compact host-provenance table from a PhageScope provenance package.

The PhageScope team distributes host provenance as a dated package containing a
199 MB TSV (22 MB gzipped). PBI-Scope only needs five of its ten columns, and a
parquet file sorted by ``(Source_Database, Phage_Accession)`` compresses that to
roughly 7 MB — small enough to ship, and read natively by DuckDB.

This script performs that derivation and nothing else. It does not reconcile
against PBI-Scope metadata (see ``reconcile_host_provenance.py`` in the workflow
scripts for that) and it does not interpret the evidence labels.

Provenance is preserved in three ways so that the derived file can always be
audited back to the upstream package:

* the upstream file's SHA-256 is verified against the package's ``SHA256SUMS``
  before anything is read, and recorded in the sidecar;
* the row count and per-evidence counts are recorded and compared against the
  package's ``manifest.json`` when one is present;
* the sidecar names this script and the upstream snapshot date.

Usage::

    python build_host_provenance_table.py \\
        --package  /path/to/phagescope-host-provenance-YYYY-MM-DD \\
        --output   workflow/data/host_provenance/host_provenance.parquet

Upstream column semantics are documented in the package's ``data_dictionary.tsv``.
Importantly, ``source_provided_unspecified`` does **not** mean experimentally
validated: the package records no per-association experimental evidence, so that
distinction cannot be made. See ``docs/database/host-resolution.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import duckdb

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
LOGGER = logging.getLogger(__name__)

#: Upstream column -> derived column. Deliberately drops ``phagescope_record_id``
#: (a database surrogate key of no use to us) and the screened ``host`` column
#: (``host_raw`` is what the package's own reconciler matches on).
COLUMN_MAP = {
    "phage_accession": "Phage_Accession",
    "source_database": "Source_Database",
    "host_raw": "Host_Raw",
    "host_evidence": "Host_Evidence",
    "host_method": "Host_Method",
    "experimental_evidence_status": "Experimental_Evidence_Status",
    "snapshot_date": "Snapshot_Date",
}

MAPPING_GLOB = "phagescope_host_provenance_*.tsv.gz"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expected_checksums(package: Path) -> dict[str, str]:
    """Parse ``SHA256SUMS`` (``<hex>  <bare filename>`` per line)."""
    sums_file = package / "SHA256SUMS"
    if not sums_file.exists():
        return {}
    expected: dict[str, str] = {}
    for line in sums_file.read_text(encoding="utf-8").splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            expected[parts[1].strip().lstrip("*")] = parts[0].strip()
    return expected


def _verify(mapping: Path, package: Path) -> str:
    """Return the mapping file's SHA-256, checking it against ``SHA256SUMS``.

    A package that ships no checksum file is accepted with a warning: the digest
    is still recorded, so the derived file remains traceable.
    """
    actual = _sha256(mapping)
    expected = _expected_checksums(package).get(mapping.name)
    if expected is None:
        LOGGER.warning(
            "No SHA256SUMS entry for %s — recording the digest without verifying it",
            mapping.name,
        )
    elif expected != actual:
        raise SystemExit(
            f"Checksum mismatch for {mapping.name}:\n"
            f"  expected {expected}\n  actual   {actual}\n"
            "Refusing to derive from a package that does not match its own manifest."
        )
    else:
        LOGGER.info("✅ %s matches SHA256SUMS", mapping.name)
    return actual


def _find_mapping(package: Path) -> Path:
    matches = sorted(package.glob(MAPPING_GLOB))
    if not matches:
        raise SystemExit(f"No {MAPPING_GLOB} found in {package}")
    if len(matches) > 1:
        raise SystemExit(
            f"Several mapping files in {package}: {[m.name for m in matches]}. "
            "Point --package at a single snapshot."
        )
    return matches[0]


def derive(package: Path, output: Path) -> dict:
    """Write the derived parquet and return the sidecar metadata."""
    mapping = _find_mapping(package)
    digest = _verify(mapping, package)

    select = ",\n        ".join(
        f'"{src}" AS {dst}' for src, dst in COLUMN_MAP.items()
    )
    output.parent.mkdir(parents=True, exist_ok=True)

    conn = duckdb.connect(":memory:")
    # all_varchar: every identifier stays text. Accessions such as "1e5" would
    # otherwise be sniffed as numbers and silently mangled.
    source = (
        f"read_csv('{mapping.as_posix()}', delim='\\t', header=true, all_varchar=true)"
    )
    LOGGER.info("Deriving %s -> %s", mapping.name, output.name)
    conn.execute(
        f"""
        COPY (
            SELECT
                {select}
            FROM {source}
            ORDER BY Source_Database, Phage_Accession
        ) TO '{output.as_posix()}'
        (FORMAT parquet, COMPRESSION zstd, COMPRESSION_LEVEL 19)
        """
    )

    rows = conn.execute(
        f"SELECT COUNT(*) FROM read_parquet('{output.as_posix()}')"
    ).fetchone()[0]
    evidence = dict(
        conn.execute(
            f"""
            SELECT Host_Evidence, COUNT(*)
            FROM read_parquet('{output.as_posix()}')
            GROUP BY Host_Evidence ORDER BY Host_Evidence
            """
        ).fetchall()
    )
    snapshots = [
        r[0]
        for r in conn.execute(
            f"SELECT DISTINCT Snapshot_Date FROM read_parquet('{output.as_posix()}')"
        ).fetchall()
    ]
    conn.close()

    sidecar = {
        "derived_at_utc": datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "derived_by": "workflow/scripts/preprocessing/build_host_provenance_table.py",
        "upstream_package": package.name,
        "upstream_mapping_file": mapping.name,
        "upstream_sha256": digest,
        "upstream_checksum_verified": bool(
            _expected_checksums(package).get(mapping.name)
        ),
        "snapshot_dates": sorted(str(s) for s in snapshots),
        "columns": list(COLUMN_MAP.values()),
        "dropped_upstream_columns": ["phagescope_record_id", "host"],
        "row_count": rows,
        "evidence_counts": evidence,
        "output_bytes": output.stat().st_size,
    }

    # Cross-check against the upstream manifest where available.
    manifest_path = package / "manifest.json"
    if manifest_path.exists():
        upstream = json.loads(manifest_path.read_text(encoding="utf-8"))
        mismatches = []
        if upstream.get("record_count") not in (None, rows):
            mismatches.append(
                f"row count {rows} != manifest {upstream['record_count']}"
            )
        upstream_counts = upstream.get("evidence_counts") or {}
        if upstream_counts and upstream_counts != evidence:
            mismatches.append(
                f"evidence counts {evidence} != manifest {upstream_counts}"
            )
        if mismatches:
            raise SystemExit(
                "Derived table disagrees with the upstream manifest: "
                + "; ".join(mismatches)
            )
        sidecar["upstream_manifest_reconciled"] = True
        LOGGER.info("✅ row and evidence counts reconcile with manifest.json")
    else:
        sidecar["upstream_manifest_reconciled"] = False
        LOGGER.warning("No manifest.json in %s — counts not cross-checked", package)

    sidecar_path = output.with_suffix(output.suffix + ".json")
    sidecar_path.write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")
    LOGGER.info(
        "✅ %s rows -> %s (%.1f MB) + %s",
        f"{rows:,}",
        output.name,
        output.stat().st_size / 1e6,
        sidecar_path.name,
    )
    return sidecar


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--package",
        required=True,
        type=Path,
        help="Directory of an unpacked PhageScope host-provenance package",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Destination .parquet path (a .parquet.json sidecar is written beside it)",
    )
    args = parser.parse_args(argv)

    if not args.package.is_dir():
        raise SystemExit(f"Not a directory: {args.package}")
    derive(args.package, args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
