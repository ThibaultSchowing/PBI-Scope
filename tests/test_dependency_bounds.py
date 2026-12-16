"""Every dependency that can break the build must carry an upper bound.

Why this test exists: ``setup.py`` shipped ``duckdb>=0.9.0`` with no upper
bound, so a fresh ``pip install -e .`` resolved to DuckDB 2.0.1, whose wheels
require AVX2. On a CPU that has only AVX, ``import duckdb`` aborts with SIGILL
before a single test runs, and the failure looks like a broken installation
rather than a resolver picking a release the project was never tested against.

The conda environments under ``workflow/envs/`` had the same looseness, so a
fresh ``docker compose build`` would have pulled DuckDB 2.x into the containers
too, with a database-format change nobody had tested.

The rule enforced here is deliberately narrow: the packages that read or write
the data product, or that a released database depends on, must be capped below
their next major release, wherever they are declared. Tooling that only affects
developer convenience is left alone.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SETUP_PY = REPO / "setup.py"
API_REQUIREMENTS = REPO / "api" / "requirements.txt"
ENV_DIR = REPO / "workflow" / "envs"

#: Packages whose major version changes the data product or the ability to read
#: it. Every declaration of one of these, in any file below, needs an upper
#: bound. Add to this list rather than removing a bound.
MUST_BE_BOUNDED = {
    "duckdb",
    "pandas",
    "numpy",
    "pyfaidx",
    "biopython",
    "pyyaml",
    "aiohttp",
    "aiofiles",
    "requests",
    "scikit-learn",
    "ydata-profiling",
}

#: DuckDB is the one that has already bitten us, and the bound is specific: the
#: released databases were written by 1.5.x and 2.x is both an AVX2 wheel and a
#: storage-format change.
DUCKDB_CEILING = "<2.0.0"

# "name>=1.2,<3.0" / "name >=1.2,<3.0" / "name==1.2.3" / "name"
SPEC = re.compile(r"^\s*(?P<name>[A-Za-z0-9_.\-]+)\s*(?P<constraints>.*)$")


def _parse(spec: str) -> tuple[str, str]:
    """Split a requirement into its name (lowercased) and its constraints."""
    spec = spec.split("#", 1)[0].strip()
    # Drop any extras marker, e.g. uvicorn[standard]==0.24.0
    spec = re.sub(r"\[[^\]]*\]", "", spec)
    match = SPEC.match(spec)
    assert match, f"unparseable requirement: {spec!r}"
    return match.group("name").lower(), match.group("constraints").replace(" ", "")


def _has_upper_bound(constraints: str) -> bool:
    """True if the constraints cannot resolve to an arbitrarily new release."""
    return bool(re.search(r"(<|==|~=)", constraints))


def _setup_py_requirements() -> list[tuple[str, str]]:
    """Every string inside install_requires and extras_require."""
    text = SETUP_PY.read_text(encoding="utf-8")
    blocks = []
    for key in ("install_requires", "extras_require"):
        start = text.index(key)
        depth = 0
        for index in range(start, len(text)):
            char = text[index]
            if char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
                if depth == 0:
                    blocks.append(text[start : index + 1])
                    break
    assert len(blocks) == 2, "could not locate both requirement blocks in setup.py"
    specs = []
    for block in blocks:
        # Only the requirement strings, not the extras_require keys, which have
        # no version operator and so would parse as unbounded names.
        for raw in re.findall(r'"([^"]+)"', block):
            if any(op in raw for op in ("<", ">", "=", "~")):
                specs.append(raw)
    return [_parse(spec) for spec in specs]


def _requirements_txt(path: Path) -> list[tuple[str, str]]:
    specs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            specs.append(_parse(line))
    return specs


def _conda_env(path: Path) -> list[tuple[str, str]]:
    """Dependency entries of a conda environment file, pip subsection included."""
    specs = []
    in_dependencies = False
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.split("#", 1)[0].rstrip()
        if not stripped:
            continue
        if not stripped.startswith((" ", "\t", "-")):
            in_dependencies = stripped.startswith("dependencies:")
            continue
        if not in_dependencies:
            continue
        entry = stripped.strip()
        if entry.startswith("- ") and not entry.endswith(":"):
            specs.append(_parse(entry[2:]))
    return specs


def _all_sources() -> list[tuple[str, list[tuple[str, str]]]]:
    sources = [
        (str(SETUP_PY.relative_to(REPO)), _setup_py_requirements()),
        (str(API_REQUIREMENTS.relative_to(REPO)), _requirements_txt(API_REQUIREMENTS)),
    ]
    env_files = sorted(ENV_DIR.glob("*.yaml"))
    assert env_files, f"no conda environment files found under {ENV_DIR}"
    for env_file in env_files:
        sources.append((str(env_file.relative_to(REPO)), _conda_env(env_file)))
    return sources


@pytest.mark.parametrize("source,specs", _all_sources(), ids=lambda value: value if isinstance(value, str) else "")
def test_critical_dependencies_are_capped(source: str, specs: list[tuple[str, str]]) -> None:
    """No declaration of a data-critical package may be open-ended."""
    unbounded = [
        name
        for name, constraints in specs
        if name in MUST_BE_BOUNDED and not _has_upper_bound(constraints)
    ]
    assert not unbounded, (
        f"{source} declares {', '.join(sorted(unbounded))} without an upper bound. "
        "An unbounded requirement resolves to whatever is newest, which is how "
        "DuckDB 2.x (AVX2-only wheels) reached a machine that cannot run it."
    )


@pytest.mark.parametrize("source,specs", _all_sources(), ids=lambda value: value if isinstance(value, str) else "")
def test_duckdb_is_pinned_below_2(source: str, specs: list[tuple[str, str]]) -> None:
    """DuckDB is capped at the major version the released databases were built with."""
    for name, constraints in specs:
        if name == "duckdb":
            assert DUCKDB_CEILING in constraints, (
                f"{source} declares duckdb as {constraints!r}; it must carry "
                f"{DUCKDB_CEILING}. DuckDB 2.x wheels need AVX2 and change the "
                "database storage format."
            )


def test_every_pinned_package_name_is_known() -> None:
    """The bounded set is declared somewhere, so a rename cannot silently void it."""
    declared = {name for _, specs in _all_sources() for name, _ in specs}
    missing = MUST_BE_BOUNDED - declared
    assert not missing, (
        f"{', '.join(sorted(missing))} is in MUST_BE_BOUNDED but is declared in no "
        "requirement file. Either the package was dropped (remove it from the list) "
        "or it was renamed (update the list)."
    )
