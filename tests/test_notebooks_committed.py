"""Checks on the notebooks as committed (they ship with their outputs).

The notebooks are executed against a real build before being committed, so the
outputs readers see are evidence. These checks keep that evidence honest and
safe to publish: the files must parse, no cell may have failed, and no output
may leak an e-mail address (pipeline logs record the NCBI contact address).
"""

import json
import re
from pathlib import Path

import pytest

NOTEBOOKS = sorted((Path(__file__).resolve().parent.parent / "notebooks").glob("[0-9][0-9]_*.ipynb"))
# Committed with a failed cell before these checks existed; to be re-executed against a current
# build. strict=True: once a notebook is fixed the xfail turns into a failure, prompting removal here.
KNOWN_FAILED = {
    # Explores a published release archive; deferred to the next release, when the
    # layout it reads is settled (see docs/future-steps.md).
    "04_data_release_exploration.ipynb": "IOException on the release database path",
}
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[A-Za-z]{2,}")


def _outputs_text(nb):
    for cell in nb["cells"]:
        for out in cell.get("outputs", []):
            if "text" in out:
                yield "".join(out["text"])
            for value in out.get("data", {}).values():
                if isinstance(value, (list, str)):
                    yield "".join(value) if isinstance(value, list) else value


def test_notebooks_found():
    assert len(NOTEBOOKS) >= 10


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda p: p.name)
def test_notebook_parses(path):
    nb = json.loads(path.read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    assert all(c["cell_type"] in {"code", "markdown", "raw"} for c in nb["cells"])


@pytest.mark.parametrize("path", [
    pytest.param(p, marks=pytest.mark.xfail(reason=KNOWN_FAILED[p.name], strict=True))
    if p.name in KNOWN_FAILED else p
    for p in NOTEBOOKS
], ids=lambda p: p.name)
def test_no_failed_cells(path):
    nb = json.loads(path.read_text(encoding="utf-8"))
    errors = [
        (i, out.get("ename"))
        for i, cell in enumerate(nb["cells"])
        for out in cell.get("outputs", [])
        if out.get("output_type") == "error"
    ]
    assert not errors, f"{path.name} was committed with failed cells: {errors}"


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda p: p.name)
def test_no_email_address_in_outputs(path):
    nb = json.loads(path.read_text(encoding="utf-8"))
    leaks = sorted({m for text in _outputs_text(nb) for m in EMAIL_RE.findall(text)
                    if not m.endswith(".png")})
    assert not leaks, f"{path.name} outputs contain e-mail-like strings: {leaks}"
