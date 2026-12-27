#!/usr/bin/env python3
"""Fetch a published laboratory host-range panel and convert it to a private source.

This builds a *real* private source, from public data, so the private-data path
can be exercised on something other than the synthetic ``test_private`` example:
the *Klebsiella* phage-host panel of Boeckaerts et al. (2024), which records both
outcomes of a laboratory assay -- interactions **and** tested non-interactions.
No public phage database records the second kind, which is what makes this panel
worth having.

    Boeckaerts, D., Stock, M., Ferriol-Gonzalez, C., Oteo-Iglesias, J.,
    Sanjuan, R., Domingo-Calap, P., De Baets, B., & Briers, Y. (2024).
    Prediction of Klebsiella phage-host specificity at the strain level.
    Nature Communications, 15, 4355. doi:10.1038/s41467-024-48675-6

    Data: "PhageHostLearn - training and test data", Zenodo,
    doi:10.5281/zenodo.11061100 (version), 10.5281/zenodo.8095913 (concept),
    CC BY 4.0.

**Nothing is redistributed here.** The data stay with their authors; this script
downloads them from Zenodo, verifies each file against a pinned MD5, and writes
the layout documented in ``docs/guides/private-data-ingestion.md``. The pinned
version DOI is what makes the result reproducible: the concept DOI would follow
later versions and silently change the counts below.

    python3 scripts/fetch_klebsiella_panel.py              # ~357 MB download
    python3 scripts/fetch_klebsiella_panel.py --out /tmp/panel --source-db KpPanel
    python3 scripts/fetch_klebsiella_panel.py --check-only # verify, convert nothing

The result, which the script asserts rather than hopes for:

    10,006 pairs (333 interactions, 9,673 tested non-interactions)
    105 phages, 200 host strains, 18,764 host contigs

The matrix holds 215 strains x 132 phages = 28,380 cells, of which 12,970 were
tested; 2,964 tested pairs are dropped because one side has no genome in the
distribution. Those are the numbers to quote, and the script prints them.

Three conversions are required, and each is a property of the format rather than
an accident of this dataset:

1.  **A host file's identifiers must be the Host_ID.** The validator requires the
    first token of the first header to be the ``Host_ID`` and forbids repeated
    identifiers within a file. These assemblies are headed ``>1_length=...``,
    which repeats in all 200 files, so contigs are renamed ``<Host_ID>``,
    ``<Host_ID>_c2``, ...
2.  **Records must be newline-terminated.** 56 of the 105 phage files do not end
    in a newline, so concatenating them as given glues one record's last sequence
    line onto the next header and loses those 56 phages. The script terminates
    every record and then counts them.
3.  **Outcomes must be labelled.** ``1.0`` and ``0.0`` become ``infection`` and
    ``no_infection``; only the second is in ``NON_INTERACTION_LABELS``, so a
    tested non-interaction is stored as a denial rather than served as a link.

Two traps in the archives themselves: ``klebsiella_genomes.zip`` carries BLAST
index files (``.ndb``, ``.ntf``, ``.nto``, ``.not``) beside the 200 ``.fasta``
files, so matching on ``.fasta`` matters; and both archives carry macOS
``__MACOSX``/``._*`` resource forks. Host FASTA files also contain bytes that are
not valid UTF-8, so everything here is handled as bytes.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import os
import posixpath
import statistics
import sys
import urllib.request
import zipfile
from pathlib import Path

ZENODO_RECORD = "11061100"
ZENODO_DOI = "10.5281/zenodo.11061100"
PAPER_DOI = "10.1038/s41467-024-48675-6"

# name -> (size in bytes, md5) exactly as the Zenodo record reports them.
FILES = {
    "phage_host_interactions.csv": (70303, "e4f7f15779f698f3b0f76164c9d44f22"),
    "phages_genomes.zip": (1785630, "f43159fd3473e2d22a56fec27e8d443c"),
    "klebsiella_genomes.zip": (341431818, "9393f4953bb4de87ed15c7b286adf2f4"),
}

# What a correct conversion of this pinned version produces.
EXPECTED = {
    "cells": 28380,
    "tested": 12970,
    "pairs": 10006,
    "interactions": 333,
    "non_interactions": 9673,
    "phages": 105,
    "hosts": 200,
    "contigs": 18764,
}

HOST_SPECIES = "Klebsiella pneumoniae"


def url_for(name: str) -> str:
    return f"https://zenodo.org/api/records/{ZENODO_RECORD}/files/{name}/content"


def md5_of(path: Path) -> str:
    digest = hashlib.md5()  # noqa: S324 - Zenodo publishes MD5, not SHA-256
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(name: str, cache: Path) -> Path:
    """Download one file unless a correct copy is already cached."""
    size, want = FILES[name]
    target = cache / name
    if target.exists() and target.stat().st_size == size and md5_of(target) == want:
        print(f"  {name}: cached, MD5 verified")
        return target

    print(f"  {name}: downloading {size / 1e6:.1f} MB ...", flush=True)
    tmp = target.with_suffix(target.suffix + ".part")
    with urllib.request.urlopen(url_for(name)) as response:  # noqa: S310 - fixed https URL
        with tmp.open("wb") as handle:
            while block := response.read(1 << 20):
                handle.write(block)
    got = md5_of(tmp)
    if got != want:
        tmp.unlink(missing_ok=True)
        raise SystemExit(
            f"{name}: MD5 is {got}, expected {want}.\n"
            "The file does not match the pinned version of the Zenodo record. "
            "Nothing was written."
        )
    tmp.replace(target)
    print(f"  {name}: MD5 verified")
    return target


def fasta_members(archive: Path) -> dict[str, str]:
    """Map stem -> member name for the genuine .fasta files in an archive.

    Skips macOS resource forks, directory entries and the BLAST index files that
    sit beside the FASTA files in ``klebsiella_genomes.zip``. Rejects any member
    whose path would escape the archive.
    """
    found: dict[str, str] = {}
    with zipfile.ZipFile(archive) as zf:
        for member in zf.namelist():
            if member.endswith("/") or "__MACOSX" in member:
                continue
            base = posixpath.basename(member)
            if not base or base.startswith("._") or not base.endswith(".fasta"):
                continue
            if posixpath.isabs(member) or ".." in member.split("/"):
                raise SystemExit(f"{archive.name}: refusing unsafe member {member!r}")
            stem = base[: -len(".fasta")]
            if stem in found:
                raise SystemExit(f"{archive.name}: two members share the stem {stem!r}")
            found[stem] = member
    return found


def read_matrix(path: Path) -> tuple[list[str], list[str], dict[tuple[str, str], str]]:
    """Return (phage ids, host ids, {(phage, host): label}) for tested cells only."""
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    phages = rows[0][1:]
    hosts = [row[0] for row in rows[1:]]
    outcomes: dict[tuple[str, str], str] = {}
    for row in rows[1:]:
        host = row[0]
        for phage, value in zip(phages, row[1:]):
            if value == "":
                continue
            outcomes[(phage, host)] = "infection" if float(value) == 1.0 else "no_infection"
    return phages, hosts, outcomes


def write_phage_fasta(archive: Path, members: dict[str, str], keep: set[str],
                      out: Path, source_db: str) -> int:
    """Concatenate the kept phage genomes, terminating every record."""
    written = 0
    with zipfile.ZipFile(archive) as zf, out.open("wb") as handle:
        for phage in sorted(keep):
            raw = zf.read(members[phage])
            if raw.count(b">") != 1:
                raise SystemExit(f"{phage}: expected one record, found {raw.count(b'>')}")
            body = raw.split(b"\n", 1)[1] if b"\n" in raw else b""
            header = f">{phage} Klebsiella phage {phage} | Source: {source_db}\n"
            handle.write(header.encode("ascii"))
            handle.write(body if body.endswith(b"\n") else body + b"\n")
            written += 1
    return written


def write_host_fasta(archive: Path, members: dict[str, str], keep: set[str],
                     out_dir: Path, source_db: str) -> tuple[int, list[int]]:
    """Write one file per host, renaming contigs to <Host_ID>, <Host_ID>_c2, ..."""
    total = 0
    per_host: list[int] = []
    with zipfile.ZipFile(archive) as zf:
        for host in sorted(keep):
            raw = zf.read(members[host])
            contigs = 0
            with (out_dir / f"{host}.fna").open("wb") as handle:
                for line in io.BytesIO(raw):
                    if line.startswith(b">"):
                        contigs += 1
                        name = host if contigs == 1 else f"{host}_c{contigs}"
                        label = f">{name} {HOST_SPECIES} {host} | Source: {source_db}\n"
                        handle.write(label.encode("ascii"))
                    else:
                        handle.write(line if line.endswith(b"\n") else line + b"\n")
            per_host.append(contigs)
            total += contigs
    return total, per_host


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    repo = Path(__file__).resolve().parents[1]
    parser.add_argument("--out", type=Path, default=repo / "private_data/klebsiella_panel",
                        help="private source directory to create")
    parser.add_argument("--source-db", default=None,
                        help="the Source_DB written into metadata.csv; it must equal the "
                             "output directory's name, which is what it defaults to")
    parser.add_argument("--cache-dir", type=Path, default=None,
                        help="where downloads are kept (default: <out>/../.zenodo-cache)")
    parser.add_argument("--check-only", action="store_true",
                        help="download and verify, report the counts, convert nothing")
    args = parser.parse_args(argv)

    # validate_private_source() derives the source name from the directory name
    # (``source_db = source_dir.name``) and rejects a metadata.csv whose
    # Source_DB says anything else, so the two cannot be chosen independently.
    if args.source_db is None:
        args.source_db = args.out.name
    elif args.source_db != args.out.name:
        raise SystemExit(
            f"--source-db {args.source_db!r} does not match the output directory "
            f"{args.out.name!r}. PBI-Scope reads a private source's name from its "
            "directory, so the two must agree: either drop --source-db, or point "
            f"--out at a directory called {args.source_db!r}."
        )

    cache = args.cache_dir or args.out.parent / ".zenodo-cache"
    cache.mkdir(parents=True, exist_ok=True)

    print(f"Zenodo {ZENODO_DOI} (CC BY 4.0), paper doi:{PAPER_DOI}")
    paths = {name: download(name, cache) for name in FILES}

    phages, hosts, outcomes = read_matrix(paths["phage_host_interactions.csv"])
    phage_members = fasta_members(paths["phages_genomes.zip"])
    host_members = fasta_members(paths["klebsiella_genomes.zip"])

    pairs = {(p, h): label for (p, h), label in outcomes.items()
             if p in phage_members and h in host_members}
    keep_phages = {p for p, _ in pairs}
    keep_hosts = {h for _, h in pairs}

    counts = {
        "cells": len(phages) * len(hosts),
        "tested": len(outcomes),
        "pairs": len(pairs),
        "interactions": sum(1 for v in pairs.values() if v == "infection"),
        "non_interactions": sum(1 for v in pairs.values() if v == "no_infection"),
        "phages": len(keep_phages),
        "hosts": len(keep_hosts),
    }

    if args.check_only:
        with zipfile.ZipFile(paths["klebsiella_genomes.zip"]) as zf:
            counts["contigs"] = sum(zf.read(host_members[h]).count(b">") for h in keep_hosts)
        report(counts, None)
        return verdict(counts)

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "hosts").mkdir(exist_ok=True)

    written = write_phage_fasta(paths["phages_genomes.zip"], phage_members, keep_phages,
                               args.out / "phage.fasta", args.source_db)
    if written != counts["phages"]:
        raise SystemExit(f"wrote {written} phage records, expected {counts['phages']}")
    counts["contigs"], per_host = write_host_fasta(
        paths["klebsiella_genomes.zip"], host_members, keep_hosts,
        args.out / "hosts", args.source_db)

    with (args.out / "metadata.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Phage_ID", "Host_ID", "Host_name", "Source_DB", "interaction",
                         "Description", "Year_Isolated"])
        for (phage, host), label in sorted(pairs.items()):
            writer.writerow([phage, host, f"{HOST_SPECIES} {host}", args.source_db, label,
                             "Laboratory-tested pair, Boeckaerts et al. 2024", "2024"])

    (args.out / "SOURCE.md").write_text(
        f"""# {args.source_db} - a laboratory host-range panel, as a private source

Built by `scripts/fetch_klebsiella_panel.py` from public data. **Not redistributed
here**: the script downloads it, so this directory is reproducible but not a copy
of anybody's archive.

| | |
|---|---|
| Data | "PhageHostLearn - training and test data", Zenodo, doi:{ZENODO_DOI} |
| Licence | CC BY 4.0 |
| Paper | Boeckaerts, D., Stock, M., Ferriol-Gonzalez, C., Oteo-Iglesias, J., Sanjuan, R., Domingo-Calap, P., De Baets, B., & Briers, Y. (2024). Prediction of Klebsiella phage-host specificity at the strain level. *Nature Communications*, 15, 4355. doi:{PAPER_DOI} |
| Pairs | {counts['pairs']:,} ({counts['interactions']} interactions, {counts['non_interactions']:,} tested non-interactions) |
| Genomes | {counts['phages']} phages, {counts['hosts']} host strains ({counts['contigs']:,} contigs) |

Rebuild: `python3 scripts/fetch_klebsiella_panel.py --out {args.out}`
""", encoding="utf-8")

    report(counts, per_host)
    print(f"\nwrote {args.out}/  (metadata.csv, phage.fasta, hosts/, SOURCE.md)")
    print("Validate it with:  python3 -c \"from pbi.private_data import validate_private_source; "
          f"print(validate_private_source('{args.out}'))\"")
    return verdict(counts)


def report(counts: dict[str, int], per_host: list[int] | None) -> None:
    print(f"\n  matrix                  {counts['cells']:,} cells, "
          f"{counts['tested']:,} tested in the laboratory")
    print(f"  with a genome both sides {counts['pairs']:,} pairs "
          f"({counts['tested'] - counts['pairs']:,} dropped)")
    print(f"  outcomes                {counts['interactions']} interactions, "
          f"{counts['non_interactions']:,} tested non-interactions")
    print(f"  genomes                 {counts['phages']} phages, {counts['hosts']} host strains, "
          f"{counts['contigs']:,} contigs")
    if per_host:
        print(f"  contigs per host        median {statistics.median(per_host)}, "
              f"range {min(per_host)}-{max(per_host)}, "
              f"{sum(1 for c in per_host if c == 1)} single-record")


def verdict(counts: dict[str, int]) -> int:
    wrong = {k: (counts[k], v) for k, v in EXPECTED.items() if k in counts and counts[k] != v}
    if wrong:
        print("\nThese counts do not match the pinned version of the dataset:", file=sys.stderr)
        for key, (got, want) in wrong.items():
            print(f"  {key}: {got:,}, expected {want:,}", file=sys.stderr)
        return 1
    print("\nAll counts match the published panel.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
