#!/usr/bin/env python3
"""Download the public PhageScope host-provenance package and derive its table.

Used when ``host_provenance.source: archive``. The default, ``vendored``, needs
no download: a reduced four-column snapshot ships in
``workflow/resources/host_provenance/``. Archive mode exists for the one thing
the vendored table cannot do — check that each record's host string still
agrees with the snapshot — because only the full package carries host strings.

Steps, each of which fails closed:

1. download the archive (or reuse an existing copy) and verify it against the
   SHA-256 pinned in the config — the URL names a dated snapshot, and the
   checksum guarantees it is the one this configuration was written for;
2. extract it member by member, refusing absolute paths, ``..``, links and
   anything but regular files and directories;
3. verify the package's own ``SHA256SUMS``, then derive the ``full`` profile
   table with ``build_host_provenance_table.derive``;
4. add the archive URL and checksum to the table's sidecar.

    python fetch_host_provenance.py \\
        --url https://phagescope.deepomics.org/public-downloads/host-provenance/phagescope-host-provenance-2026-12-02.tar.gz \\
        --sha256 24dfe9afdecff41c4cefe73781adb3f0340ae0fc696ac89f02bfc55ac8614ab0 \\
        --archive-dir /data/raw/host_provenance \\
        --output /data/intermediate/host_provenance/host_provenance_full.parquet

With ``--profile vendored`` the same command regenerates the snapshot shipped
in ``workflow/resources/host_provenance/``.
"""

# No `from __future__ import annotations` here: Snakemake's `script:` directive
# prepends a preamble, so a __future__ import is no longer the first statement
# and Python refuses to compile the file. Annotations therefore use `typing`
# forms, which also run on the Python 3.8 the pipeline's conda env allows.

import argparse
import hashlib
import json
import logging
import os
import shutil
import ssl
import sys
import tarfile
from pathlib import Path, PurePosixPath
from typing import List, Optional
from urllib.parse import urlparse
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_host_provenance_table as bhpt  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
LOGGER = logging.getLogger(__name__)

CHUNK = 1 << 20


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ssl_context() -> Optional[ssl.SSLContext]:
    """Default verified context, unless PBI_INSECURE_SSL opts out.

    Same escape hatch as the bulk downloads (``download_public_file.py``). It
    is safe here only because the archive is checked against a pinned SHA-256
    afterwards: an unverified connection can deliver the wrong bytes, but it
    cannot deliver wrong bytes that pass the check.
    """
    if os.getenv("PBI_INSECURE_SSL", "").strip().lower() in ("1", "true", "yes", "on"):
        LOGGER.warning("PBI_INSECURE_SSL set — TLS verification disabled; "
                       "relying on the pinned SHA-256 alone")
        return ssl._create_unverified_context()  # noqa: S323
    return None


def download(url: str, sha256: str, archive_dir: Path) -> Path:
    """Return a verified local copy of the archive, downloading if needed."""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise SystemExit(f"Refusing a non-https provenance URL: {url}")
    if len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256.lower()):
        raise SystemExit("host_provenance.archive_sha256 must be a 64-character hex digest")
    sha256 = sha256.lower()

    archive_dir.mkdir(parents=True, exist_ok=True)
    target = archive_dir / PurePosixPath(parsed.path).name
    if target.exists():
        if _sha256(target) == sha256:
            LOGGER.info("✅ Reusing verified %s", target.name)
            return target
        LOGGER.warning("Existing %s does not match the pinned checksum; re-downloading",
                       target.name)
        target.unlink()

    partial = target.with_name(target.name + ".part")
    request = Request(url, headers={"User-Agent": "PBI-public-download/1.0",
                                    "Accept-Encoding": "identity"})
    LOGGER.info("Downloading %s", url)
    context = _ssl_context()
    kwargs = {"timeout": 120}
    if context is not None:
        kwargs["context"] = context
    with urlopen(request, **kwargs) as response, partial.open("wb") as out:  # nosec B310 - https enforced above
        shutil.copyfileobj(response, out, CHUNK)

    actual = _sha256(partial)
    if actual != sha256:
        partial.unlink()
        raise SystemExit(
            f"Checksum mismatch for {url}:\n  expected {sha256}\n  actual   {actual}\n"
            "The archive at this URL is not the snapshot this configuration pins. If "
            "PhageScope has published a new snapshot, update archive_url and "
            "archive_sha256 together, deliberately."
        )
    partial.replace(target)
    LOGGER.info("✅ %s matches the pinned SHA-256", target.name)
    return target


def safe_extract(archive: Path, destination: Path) -> Path:
    """Extract ``archive`` into ``destination`` and return the package directory.

    Python < 3.12 has no ``tarfile`` extraction filter, so members are checked
    by hand: only regular files and directories, only relative paths that stay
    inside the destination. The package is upstream-provided data, so it is
    treated as untrusted even though its checksum is pinned.
    """
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    root = destination.resolve()

    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise SystemExit(f"Unsafe path in archive: {member.name}")
            if not (member.isfile() or member.isdir()):
                raise SystemExit(f"Unsupported member type in archive: {member.name}")
            resolved = (root / Path(*name.parts)).resolve()
            if root != resolved and root not in resolved.parents:
                raise SystemExit(f"Archive member escapes destination: {member.name}")
        for member in members:
            target = root / Path(*PurePosixPath(member.name).parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise SystemExit(f"Could not read archive member: {member.name}")
            with source, target.open("wb") as out:
                shutil.copyfileobj(source, out, CHUNK)

    packages = sorted({p.parent for p in root.rglob(bhpt.MAPPING_GLOB)})
    if len(packages) != 1:
        raise SystemExit(
            f"Expected exactly one provenance package in {archive.name}, found {len(packages)}"
        )
    return packages[0]


def verify_package(package: Path) -> None:
    """Check every file listed in the package's own ``SHA256SUMS``."""
    expected = bhpt._expected_checksums(package)
    if not expected:
        raise SystemExit(f"{package.name} has no SHA256SUMS; refusing an unverifiable package")
    for name, digest in sorted(expected.items()):
        path = package / name
        if not path.is_file():
            raise SystemExit(f"SHA256SUMS lists {name}, which is not in the package")
        if _sha256(path) != digest:
            raise SystemExit(f"SHA256SUMS mismatch for {name}")
    LOGGER.info("✅ %d files match the package's SHA256SUMS", len(expected))


def fetch(url: str, sha256: str, archive_dir: Path, output: Path,
          profile: str = "full") -> dict:
    archive = download(url, sha256, archive_dir)
    package = safe_extract(archive, archive_dir / "extracted")
    verify_package(package)
    sidecar = bhpt.derive(package, output, profile=profile)
    sidecar.update({"archive_url": url, "archive_sha256": sha256.lower(),
                    "archive_name": archive.name})
    sidecar_path = output.with_suffix(output.suffix + ".json")
    sidecar_path.write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")
    return sidecar


def _run_from_snakemake() -> int:
    fetch(
        url=str(snakemake.params.url),                    # noqa: F821
        sha256=str(snakemake.params.sha256),              # noqa: F821
        archive_dir=Path(str(snakemake.params.archive_dir)),  # noqa: F821
        output=Path(str(snakemake.output.table)),         # noqa: F821
    )
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--archive-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--profile", choices=bhpt.PROFILES, default="full",
                        help="full (default, what archive mode uses) or vendored — the "
                             "latter is how workflow/resources/host_provenance/ is made")
    args = parser.parse_args(argv)
    fetch(args.url, args.sha256, args.archive_dir, args.output, profile=args.profile)
    return 0


if "snakemake" in globals():
    _run_from_snakemake()
elif __name__ == "__main__":
    sys.exit(main())
