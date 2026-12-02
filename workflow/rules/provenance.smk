# ----------------------------------------
# HOST PROVENANCE (OPTIONAL)
#
# Attaches PhageScope host-evidence provenance to the phage metadata, so that
# computationally predicted host annotations can be told apart from
# source-provided ones and filtered out of machine-learning datasets.
#
# The stage is OFF unless `host_provenance.table` names an existing file. The
# provenance snapshot is distributed separately from the bulk downloads, so a
# clone of this repository does not necessarily carry it; when it is absent the
# pipeline builds exactly as before and `dim_host_provenance` is not created.
#
# See docs/database/host-resolution.md for the evidence categories and the
# important caveat that "source provided" does NOT mean experimentally validated.
# ----------------------------------------

from pathlib import Path


def _host_provenance_table() -> str:
    """Configured path to the derived provenance parquet, or "" when unset."""
    return str((config.get("host_provenance", {}) or {}).get("table", "") or "")


def host_provenance_enabled() -> bool:
    """True when a provenance table is configured and present on disk."""
    table = _host_provenance_table()
    return bool(table) and Path(table).exists()


def host_provenance_dependency(wildcards=None):
    """Reconciliation CSV as an optional dependency for create_duckdb.

    Returns an empty list when provenance is not configured, which keeps the
    database rule working on installations without the snapshot.
    """
    if not host_provenance_enabled():
        return []
    return [(config["host_provenance"])["reconciliation_csv_output"]]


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
    output:
        reconciliation=config.get("host_provenance", {}).get(
            "reconciliation_csv_output",
            "/pipeline-logs/csv/host_provenance_reconciliation.csv",
        ),
        summary=config.get("host_provenance", {}).get(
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
    """Target rule: reconcile provenance if configured, otherwise do nothing."""
    input:
        host_provenance_dependency,
