"""The analysis container's entrypoint must only rewrite ``jupyter lab``.

It replaces the image CMD (``jupyter lab ...``) with a command carrying the
authentication flags. It used to replace *any* command starting with
``jupyter``, so ``docker compose run analysis jupyter nbconvert --execute ...``
silently started a JupyterLab server instead of executing the notebook.

The script is run with a stub ``jupyter`` on ``PATH`` that prints its arguments.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ENTRYPOINT = Path(__file__).resolve().parent.parent / "entrypoint.analysis.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")


def _run(tmp_path, *args, env_extra=None):
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir(exist_ok=True)
    stub = stub_dir / "jupyter"
    stub.write_text('#!/bin/sh\necho "STUB jupyter $*"\n')
    stub.chmod(0o755)
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}", "HOME": str(tmp_path)}
    env.update(env_extra or {})
    result = subprocess.run(["bash", str(ENTRYPOINT), *args], capture_output=True, text=True, env=env, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_jupyter_lab_gets_the_auth_flags(tmp_path):
    out = _run(tmp_path, "jupyter", "lab", "--ip=0.0.0.0")
    assert "STUB jupyter lab" in out
    assert "--IdentityProvider.token=" in out


def test_no_command_starts_jupyter_lab(tmp_path):
    assert "STUB jupyter lab" in _run(tmp_path)


def test_other_jupyter_subcommands_run_as_given(tmp_path):
    out = _run(tmp_path, "jupyter", "nbconvert", "--to", "notebook", "--execute", "x.ipynb")
    assert "STUB jupyter nbconvert --to notebook --execute x.ipynb" in out
    assert "STUB jupyter lab" not in out
    # The Lab banner would otherwise appear in the output of every scripted execution.
    assert "Jupyter Lab" not in out


def test_non_jupyter_commands_run_as_given(tmp_path):
    assert "hello" in _run(tmp_path, "echo", "hello")


def test_token_is_honoured(tmp_path):
    out = _run(tmp_path, env_extra={"JUPYTER_TOKEN": "s3cret"})
    assert "--IdentityProvider.token=s3cret" in out
