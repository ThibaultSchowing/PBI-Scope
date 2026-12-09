"""The vendored host-provenance snapshot and the public-archive mode.

Complements ``test_host_provenance.py`` (derivation, reconciliation and the
database view, all on the full seven-column table) with:

* the ``vendored`` four-column profile and the sidecar that restores the two
  columns it drops without loss;
* reconciliation against that profile — identical to the full table except
  that host agreement cannot be checked, which must be reported, not hidden;
* ``fetch_host_provenance.py``: pinned checksum, safe extraction, package
  self-verification, all without network access;
* the files actually shipped in ``workflow/resources/host_provenance/`` and the
  default configuration that points at them.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path

import duckdb
import pandas as pd
import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "workflow" / "scripts" / "preprocessing"))

import build_host_provenance_table as bhpt  # noqa: E402
import fetch_host_provenance as fhp  # noqa: E402
import reconcile_host_provenance as rhp  # noqa: E402

from test_host_provenance import ROWS, SHARED_ID, SNAPSHOT, package  # noqa: E402,F401

RESOURCES = REPO / "workflow" / "resources" / "host_provenance"
VENDORED = RESOURCES / "phagescope_host_provenance_2026-12-02.parquet"
CONFIG = REPO / "workflow" / "config" / "config.yaml"


def _columns(path: Path) -> list[str]:
    return duckdb.sql(f"SELECT * FROM read_parquet('{path.as_posix()}') LIMIT 0").columns


@pytest.fixture
def tables(package, tmp_path):  # noqa: F811 - pytest fixture injection
    full = tmp_path / "full.parquet"
    vendored = tmp_path / "vendored.parquet"
    bhpt.derive(package, full, profile="full")
    bhpt.derive(package, vendored, profile="vendored")
    return full, vendored


def _all_rows_as_metadata() -> list[dict]:
    """Every fixture record, as our metadata would label it."""
    ours = {"IMG_VR": "IMGVR", "TYMEFLIES_Viral": "TYMEFLIES"}
    return [{"Phage_ID": acc, "Source_DB": ours.get(src, src), "Host": host}
            for acc, src, host, *_ in ROWS]


def _reconcile(tmp_path, table, rows, name):
    meta = tmp_path / f"{name}.meta.csv"
    pd.DataFrame(rows).to_csv(meta, index=False)
    out = tmp_path / f"{name}.csv"
    summary = rhp.reconcile(meta, table, out, tmp_path / f"{name}.json")
    return pd.read_csv(out, keep_default_na=False), summary


# ---------------------------------------------------------------------------
# The vendored profile
# ---------------------------------------------------------------------------


def test_vendored_profile_keeps_exactly_the_four_agreed_columns(tables):
    _full, vendored = tables
    assert _columns(vendored) == bhpt.VENDORED_COLUMNS == [
        "Phage_Accession", "Source_Database", "Host_Evidence", "Host_Method",
    ]


def test_vendored_profile_records_how_to_restore_what_it_drops(tables):
    _full, vendored = tables
    sidecar = json.loads(vendored.with_suffix(".parquet.json").read_text())
    assert sidecar["profile"] == "vendored"
    assert sidecar["constant_columns"] == {"Snapshot_Date": SNAPSHOT}
    assert sidecar["determined_columns"]["Experimental_Evidence_Status"] == {
        "by": "Host_Evidence",
        "map": {"missing": "not_applicable", "predicted": "not_recorded",
                "source_provided_unspecified": "not_recorded"},
    }
    assert "host_raw" in sidecar["dropped_upstream_columns"]


def _rewrite_mapping(package, mutate):  # noqa: F811
    """Rewrite the fixture package's mapping and keep its checksum valid."""
    mapping = next(package.glob(bhpt.MAPPING_GLOB))
    with gzip.open(mapping, "rt", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    lines = [lines[0]] + [mutate(i, line) for i, line in enumerate(lines[1:])]
    with gzip.open(mapping, "wt", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    digest = hashlib.sha256(mapping.read_bytes()).hexdigest()
    (package / "SHA256SUMS").write_text(f"{digest}  {mapping.name}\n")


def test_vendored_profile_refuses_a_second_snapshot_date(package, tmp_path):  # noqa: F811
    _rewrite_mapping(package, lambda i, line: line.replace(SNAPSHOT, "2027-01-01")
                     if i == 0 else line)
    with pytest.raises(SystemExit, match="Snapshot_Date is not constant"):
        bhpt.derive(package, tmp_path / "v.parquet", profile="vendored")
    # The full profile keeps the column, so it has nothing to refuse.
    bhpt.derive(package, tmp_path / "f.parquet", profile="full")


def test_vendored_profile_refuses_to_flatten_experimental_evidence(package, tmp_path):  # noqa: F811
    """If a future snapshot records experimental evidence for some records, the
    status stops being a function of Host_Evidence and must not be dropped."""
    _rewrite_mapping(package, lambda i, line: line.replace("not_recorded", "recorded")
                     if i == 0 else line)
    with pytest.raises(SystemExit, match="not determined by Host_Evidence"):
        bhpt.derive(package, tmp_path / "v.parquet", profile="vendored")


# ---------------------------------------------------------------------------
# Reconciling against the vendored table
# ---------------------------------------------------------------------------


def test_vendored_and_full_tables_reconcile_identically(tmp_path, tables):
    """Same statuses, evidence, methods, experimental status and dates."""
    full, vendored = tables
    rows = _all_rows_as_metadata()
    a, sa = _reconcile(tmp_path, full, rows, "full")
    b, sb = _reconcile(tmp_path, vendored, rows, "vendored")
    pd.testing.assert_frame_equal(a, b)
    assert sa["match_status_counts"] == sb["match_status_counts"]
    assert sa["evidence_counts_matched_only"] == sb["evidence_counts_matched_only"]


def test_vendored_table_reports_that_hosts_were_not_checked(tmp_path, tables):
    full, vendored = tables
    rows = [{"Phage_ID": "NC_000001.1", "Source_DB": "RefSeq", "Host": "Wrong host"}]
    a, sa = _reconcile(tmp_path, full, rows, "full")
    b, sb = _reconcile(tmp_path, vendored, rows, "vendored")
    assert a.loc[0, "Provenance_Match_Status"] == "host_mismatch"
    # Without host strings the key match is all there is — and the summary
    # must say so rather than present it as a verified match.
    assert b.loc[0, "Provenance_Match_Status"] == "matched"
    assert sa["host_check"] == "performed"
    assert sb["host_check"] == "not_performed"
    assert sb["provenance_profile"] == "vendored"


def test_vendored_table_still_separates_the_imgvr_metavr_collision(tmp_path, tables):
    _full, vendored = tables
    rows = [{"Phage_ID": SHARED_ID, "Source_DB": "IMGVR", "Host": "x"},
            {"Phage_ID": SHARED_ID, "Source_DB": "MetaVR", "Host": "x"}]
    table, _ = _reconcile(tmp_path, vendored, rows, "v")
    assert dict(zip(table["Source_DB"], table["Host_Evidence"])) == {
        "IMGVR": "source_provided_unspecified", "MetaVR": "predicted",
    }


def test_vendored_table_without_its_sidecar_is_refused(tmp_path, tables):
    """Guessing a snapshot date or an experimental status is never acceptable."""
    _full, vendored = tables
    vendored.with_suffix(".parquet.json").unlink()
    with pytest.raises(SystemExit, match="sidecar gives no way to restore it"):
        _reconcile(tmp_path, vendored, _all_rows_as_metadata(), "v")


# ---------------------------------------------------------------------------
# Archive mode, offline
# ---------------------------------------------------------------------------


def _tarball(package, path: Path) -> Path:  # noqa: F811
    with tarfile.open(path, "w:gz") as tar:
        tar.add(package, arcname=package.name)
    return path


def _add_member(path: Path, info: tarfile.TarInfo, data: bytes = b"") -> None:
    with tarfile.open(path, "w:gz") as tar:
        tar.addfile(info, io.BytesIO(data) if data else None)


@pytest.mark.parametrize("name", ["../escape.txt", "/etc/escape.txt"])
def test_extraction_refuses_paths_outside_the_destination(tmp_path, name):
    archive = tmp_path / "bad.tar.gz"
    info = tarfile.TarInfo(name)
    info.size = 1
    _add_member(archive, info, b"x")
    with pytest.raises(SystemExit, match="Unsafe path"):
        fhp.safe_extract(archive, tmp_path / "out")
    assert not (tmp_path / "escape.txt").exists()


def test_extraction_refuses_links(tmp_path):
    archive = tmp_path / "link.tar.gz"
    info = tarfile.TarInfo("pkg/evil")
    info.type = tarfile.SYMTYPE
    info.linkname = "/etc/passwd"
    _add_member(archive, info)
    with pytest.raises(SystemExit, match="Unsupported member type"):
        fhp.safe_extract(archive, tmp_path / "out")


def test_fetch_reuses_a_verified_archive_without_network(package, tmp_path, monkeypatch):  # noqa: F811
    archive_dir = tmp_path / "raw"
    archive_dir.mkdir()
    archive = _tarball(package, archive_dir / "phagescope-host-provenance-2026-12-02.tar.gz")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()

    def no_network(*_a, **_k):
        raise AssertionError("a verified local archive must not be re-downloaded")

    monkeypatch.setattr(fhp, "urlopen", no_network)
    out = tmp_path / "full.parquet"
    sidecar = fhp.fetch(f"https://example.org/x/{archive.name}", digest, archive_dir, out)

    assert sidecar["profile"] == "full"
    assert sidecar["archive_sha256"] == digest
    assert "Host_Raw" in _columns(out), "archive mode exists to keep host strings"


def test_fetch_rejects_a_download_that_does_not_match_the_pin(package, tmp_path, monkeypatch):  # noqa: F811
    archive = _tarball(package, tmp_path / "served.tar.gz")

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(fhp, "urlopen", lambda *_a, **_k: Response(archive.read_bytes()))
    archive_dir = tmp_path / "raw"
    with pytest.raises(SystemExit, match="Checksum mismatch"):
        fhp.download("https://example.org/x/p.tar.gz", "0" * 64, archive_dir)
    assert not list(archive_dir.iterdir()), "a rejected download must leave nothing behind"


def test_fetch_refuses_plain_http():
    with pytest.raises(SystemExit, match="non-https"):
        fhp.download("http://example.org/p.tar.gz", "0" * 64, Path("/nonexistent"))


def test_package_self_check_catches_a_modified_member(package):  # noqa: F811
    (package / "manifest.json").write_text("{}")
    digest = hashlib.sha256(b"something else").hexdigest()
    with (package / "SHA256SUMS").open("a") as fh:
        fh.write(f"{digest}  manifest.json\n")
    with pytest.raises(SystemExit, match="SHA256SUMS mismatch for manifest.json"):
        fhp.verify_package(package)


# ---------------------------------------------------------------------------
# What actually ships
# ---------------------------------------------------------------------------


def _config() -> dict:
    return yaml.safe_load(CONFIG.read_text())["host_provenance"]


def test_default_configuration_uses_the_vendored_snapshot():
    cfg = _config()
    assert cfg["source"] == "vendored"
    assert not cfg["table"], "an explicit table would silently override `source`"
    assert (REPO / "workflow" / cfg["vendored_table"]) == VENDORED
    assert VENDORED.exists()


def test_archive_pin_is_the_public_catalogue_url():
    cfg = _config()
    assert cfg["archive_url"].startswith(
        "https://phagescope.deepomics.org/public-downloads/host-provenance/")
    assert len(cfg["archive_sha256"]) == 64
    # The pre-publication link was a per-recipient, token-gated path; it must
    # never be what the public configuration points at.
    assert "internal" not in cfg["archive_url"]


def test_shipped_snapshot_matches_its_sidecar_and_the_upstream_manifest():
    sidecar = json.loads(VENDORED.with_suffix(".parquet.json").read_text())
    manifest = json.loads((RESOURCES / "upstream" / "manifest.json").read_text())

    assert _columns(VENDORED) == bhpt.VENDORED_COLUMNS
    assert sidecar["profile"] == "vendored"
    assert sidecar["archive_sha256"] == _config()["archive_sha256"]
    counts = dict(duckdb.sql(
        f"SELECT Host_Evidence, COUNT(*) FROM read_parquet('{VENDORED.as_posix()}') "
        "GROUP BY 1").fetchall())
    assert counts == sidecar["evidence_counts"] == manifest["evidence_counts"]
    assert sum(counts.values()) == manifest["record_count"] == 1_350_636


def test_shipped_snapshot_keys_are_unique():
    """The composite key, not the accession, is unique — as upstream documents."""
    dupes, shared = duckdb.sql(
        f"""
        SELECT
          (SELECT COUNT(*) FROM (SELECT 1 FROM read_parquet('{VENDORED.as_posix()}')
             GROUP BY Phage_Accession, Source_Database HAVING COUNT(*) > 1)),
          (SELECT COUNT(*) FROM (SELECT 1 FROM read_parquet('{VENDORED.as_posix()}')
             GROUP BY Phage_Accession HAVING COUNT(*) > 1))
        """
    ).fetchone()
    assert dupes == 0
    assert shared == 22_720


def test_shipped_upstream_files_are_unchanged():
    upstream = RESOURCES / "upstream"
    expected = bhpt._expected_checksums(upstream)
    shipped = [p.name for p in upstream.iterdir() if p.name != "SHA256SUMS"]
    assert sorted(shipped) == ["README.md", "data_dictionary.tsv", "manifest.json"]
    for name in shipped:
        assert hashlib.sha256((upstream / name).read_bytes()).hexdigest() == expected[name]


def test_shipped_directory_carries_its_own_licence_and_notice():
    licence = (RESOURCES / "LICENSE").read_text()
    notice = (RESOURCES / "NOTICE").read_text()
    assert "Apache License" in licence and "Version 2.0" in licence
    assert "PhageScope" in notice and "Apache" in notice
    # Apache-2.0 s.4(b): modified files must say what was changed.
    assert "derived by PBI-Scope" in notice


def test_root_notice_points_at_the_apache_directory():
    """The repo-level licence is MIT; the exception must be visible from the root."""
    notice = (REPO / "NOTICE").read_text(encoding="utf-8")
    assert "workflow/resources/host_provenance/" in notice
    assert "Apache License, Version 2.0" in notice
    assert (REPO / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
