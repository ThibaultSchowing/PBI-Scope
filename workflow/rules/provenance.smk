# ----------------------------------------
# HOST PROVENANCE
#
# Attaches PhageScope host-evidence provenance to the phage metadata, so that
# computationally predicted host annotations can be told apart from
# source-provided ones and filtered out of machine-learning datasets.
#
# `host_provenance.source` selects the snapshot (see config.yaml):
#   vendored  the reduced four-column snapshot in workflow/resources/ (default)
#   archive   the full public package, downloaded and pinned by SHA-256; adds
#             a host-string agreement check the vendored table cannot do
#   off       no provenance; dim_host_provenance is not created and the
#             evidence columns of phage_host_associations stay NULL
# An explicit `host_provenance.table` path overrides `source`.
#
# See docs/database/host-resolution.md for the evidence categories and the
# important caveat that "source provided" does NOT mean experimentally validated.
# ----------------------------------------

import os
from pathlib import Path

HOST_PROVENANCE_SOURCES = ("vendored", "archive", "off")


def _host_provenance_cfg() -> dict:
    return config.get("host_provenance", {}) or {}


def _host_provenance_source() -> str:
    source = str(_host_provenance_cfg().get("source", "off") or "off").strip().lower()
    if source not in HOST_PROVENANCE_SOURCES:
        raise ValueError(
            f"host_provenance.source must be one of {HOST_PROVENANCE_SOURCES}, "
            f"got {source!r}"
        )
    return source


def _host_provenance_table() -> str:
    """Path of the provenance table the reconciliation should read, or ""."""
    cfg = _host_provenance_cfg()
    explicit = str(cfg.get("table", "") or "")
    if explicit:
        return explicit
    source = _host_provenance_source()
    if source == "vendored":
        table = str(cfg.get("vendored_table", "") or "")
        if not table:
            return ""
        # Relative to workflow/, so the same config works in a clone and in
        # the pipeline image (which copies workflow/ to /app/workflow).
        return table if os.path.isabs(table) else os.path.join(workflow.basedir, table)
    if source == "archive":
        return str(cfg.get("archive_table_output", "") or "")
    return ""


def host_provenance_enabled() -> bool:
    """True when the database build should carry host provenance.

    A vendored table that is configured but absent is an error, not a reason to
    quietly build without provenance: the file ships with the repository, so
    its absence means a broken checkout or image.
    """
    table = _host_provenance_table()
    if not table:
        return False
    if _host_provenance_produced_here():
        return True  # fetch_host_provenance_archive creates it
    if not Path(table).exists():
        raise FileNotFoundError(
            f"Host-provenance table not found: {table}. It ships with the repository "
            "under workflow/resources/host_provenance/; restore it, or set "
            "host_provenance.source: off to build without provenance."
        )
    return True


def _host_provenance_produced_here() -> bool:
    """True when the table is an output of this workflow (archive mode)."""
    cfg = _host_provenance_cfg()
    return not cfg.get("table") and _host_provenance_source() == "archive"


def _host_provenance_sidecar() -> list:
    """The table's derivation sidecar, as an input when it exists or will.

    The reconciler restores the vendored profile's dropped columns from it, so a
    change to the sidecar must re-run the reconciliation like a change to the
    table would.
    """
    table = _host_provenance_table()
    if not table:
        return []
    sidecar = table + ".json"
    if _host_provenance_produced_here() or Path(sidecar).exists():
        return [sidecar]
    return []


def host_provenance_dependency(wildcards=None):
    """Reconciliation CSV as an optional dependency for create_duckdb.

    Returns an empty list when provenance is off, which keeps the database rule
    working on installations that opt out.
    """
    if not host_provenance_enabled():
        return []
    return [_host_provenance_cfg()["reconciliation_csv_output"]]


rule fetch_host_provenance_archive:
    """Download the full public provenance package and derive its table.

    Only used with `host_provenance.source: archive`. The archive is checked
    against the SHA-256 pinned in the config before anything is extracted.
    """
    output:
        table=_host_provenance_cfg().get(
            "archive_table_output",
            "/data/intermediate/host_provenance/host_provenance_full.parquet",
        ),
        sidecar=_host_provenance_cfg().get(
            "archive_table_output",
            "/data/intermediate/host_provenance/host_provenance_full.parquet",
        ) + ".json",
    params:
        url=_host_provenance_cfg().get("archive_url", ""),
        sha256=_host_provenance_cfg().get("archive_sha256", ""),
        archive_dir=_host_provenance_cfg().get("archive_dir", "/data/raw/host_provenance"),
    conda:
        "../envs/base_env.yaml"
    benchmark:
        bench("fetch_host_provenance_archive")
    script:
        "../scripts/preprocessing/fetch_host_provenance.py"


rule reconcile_host_provenance:
    """Join the phage metadata to the host-provenance snapshot.

    Emits one row per input record with a Provenance_Match_Status, plus a
    summary JSON. Fails loudly if a source label in the metadata cannot be
    mapped onto the snapshot's source databases — a missing alias is a bug, and
    letting it pass would silently depress the match rate instead.
    """
    input:
        phage_data=config["phage_metadata_merged_output"],
        provenance=_host_provenance_table() or [],
        provenance_sidecar=_host_provenance_sidecar(),
    output:
        reconciliation=_host_provenance_cfg().get(
            "reconciliation_csv_output",
            "/pipeline-logs/csv/host_provenance_reconciliation.csv",
        ),
        summary=_host_provenance_cfg().get(
            "reconciliation_summary_output",
            "/pipeline-logs/csv/host_provenance_reconciliation.summary.json",
        ),
    conda:
        "../envs/base_env.yaml"
    benchmark:
        bench("reconcile_host_provenance")
    script:
        "../scripts/preprocessing/reconcile_host_provenance.py"


rule all_host_provenance:
    """Target rule: reconcile provenance unless it is switched off."""
    input:
        host_provenance_dependency,
