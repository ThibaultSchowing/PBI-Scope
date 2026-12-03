"""Every script run through a Snakemake ``script:`` directive must survive the preamble.

Snakemake does not execute the file as written: it copies it to
``.snakemake/scripts/tmp*.py`` with its own preamble (imports and the pickled
``snakemake`` object) inserted at the top. A ``from __future__ import ...`` in
such a script is then no longer the first statement, and Python refuses to
compile the file — a ``SyntaxError`` that unit tests importing the module
directly never see. This broke ``reconcile_host_provenance`` on its first real
run, so the check covers every script any rule references.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RULES = sorted((REPO_ROOT / "workflow" / "rules").glob("*.smk")) + [
    REPO_ROOT / "workflow" / "Snakefile",
    REPO_ROOT / "workflow" / "Snakefile.ci",
]
SCRIPT_RE = re.compile(r"""^\s*script:\s*\n?\s*["']([^"']+\.py)["']""", re.MULTILINE)

# What Snakemake puts in front of the script body (abridged; any statement will do).
PREAMBLE = "\n######## snakemake preamble start (automatically inserted, do not edit) ########\nimport sys\n"


def _scripts():
    found = set()
    for rule_file in RULES:
        if not rule_file.exists():
            continue
        for match in SCRIPT_RE.finditer(rule_file.read_text(encoding="utf-8")):
            path = (rule_file.parent / match.group(1)).resolve()
            found.add(path)
    return sorted(found)


SCRIPTS = _scripts()


def test_scripts_were_found():
    """Guard the regex: if it stops matching, the real test silently checks nothing."""
    names = {p.name for p in SCRIPTS}
    assert len(SCRIPTS) >= 20
    assert {"reconcile_host_provenance.py", "fetch_host_provenance.py", "create_duckdb.py"} <= names


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_script_compiles_after_the_snakemake_preamble(script):
    assert script.exists(), f"rule references a missing script: {script}"
    source = script.read_text(encoding="utf-8")
    try:
        compile(PREAMBLE + source, str(script), "exec")
    except SyntaxError as exc:  # pragma: no cover - the failure path is the point
        pytest.fail(
            f"{script.name} does not compile once Snakemake's preamble is prepended "
            f"({exc.msg}, line {exc.lineno}). A `from __future__` import is the usual cause; "
            "use typing.Optional/List instead."
        )
