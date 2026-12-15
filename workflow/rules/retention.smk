# ----------------------------------------
# RUN EVIDENCE RETENTION (F.10)
#
# Snakemake deletes a rule's outputs before re-running that rule, and several
# files under pipeline_logs/ are rule outputs (host_metadata.csv,
# assembly_metadata.csv, phage_host_links.csv, the host status report, the
# validation reports). A rebuild therefore destroys the previous run's evidence
# before writing the new one, and some of those files need a full ~17 h run to
# regenerate. Backing the directory up was a human convention, which is how part
# of one run's evidence was lost.
#
# protected() is the wrong tool: it makes Snakemake refuse to re-run the rule,
# blocking the rebuild rather than preserving its predecessor. The copy has to
# happen before the first job starts, which is what onstart is for. onstart runs
# after the DAG is built, before any job executes, and does not run under
# --dry-run, so a dry run copies nothing.
#
# Configure with the log_retention block in config/config.yaml, or with
# PBI_LOGS_RETENTION_DIR / PBI_LOGS_RETENTION_KEEP / PBI_LOGS_RETENTION=off.
#
# See docs/developer/benchmarking.md#retaining-run-evidence.
# ----------------------------------------

import os
import sys


def _log_retention_config() -> dict:
    return config.get("log_retention", {}) or {}


def _retention_enabled() -> bool:
    override = os.getenv("PBI_LOGS_RETENTION")
    if override is not None:
        return override.strip().lower() not in {"0", "off", "false", "no"}
    return bool(_log_retention_config().get("enabled", True))


def _retention_root() -> str:
    return (
        os.getenv("PBI_LOGS_RETENTION_DIR")
        or _log_retention_config().get("directory")
        or os.path.join(BASE_LOGS_DIR, "retained")
    )


def _retention_keep() -> int:
    raw = os.getenv("PBI_LOGS_RETENTION_KEEP") or _log_retention_config().get("keep", 5)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 5


onstart:
    if not _retention_enabled():
        print("📦 Run evidence retention is switched off (log_retention.enabled)")
    else:
        _retention_module_dir = os.path.join(workflow.basedir, "scripts", "retention")
        if _retention_module_dir not in sys.path:
            sys.path.insert(0, _retention_module_dir)
        try:
            from retain_logs import retain_logs
        except ImportError as _error:
            # Never fail the run over the backup of the previous one.
            print(f"⚠️  Could not import the log retention helper: {_error}")
        else:
            print(f"📦 Retaining the previous run's evidence from {BASE_LOGS_DIR}")
            retain_logs(
                BASE_LOGS_DIR,
                retention_root=_retention_root(),
                keep=_retention_keep(),
            )
