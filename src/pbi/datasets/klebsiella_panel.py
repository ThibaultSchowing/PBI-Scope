"""Adapter #1: a laboratory host-range panel of *Klebsiella* phages.

105 phages against 200 clinical strains, 10,006 pairs with a genome on both
sides, and -- the property that makes it worth shipping a recipe for -- **9,673
tested non-interactions**. No public phage aggregation records those: PhageScope
holds interactions, observed or predicted, with no category for a pair that was
tested and did not interact, so this is the only way to check negative sampling
against real negatives.

This module is the former ``scripts/fetch_klebsiella_panel.py`` retrofitted as
an adapter. The script still exists and still works: it is cited by that exact
path in material that has already been written, so its command line must keep
meaning what it meant.

⚠️ **The data are not redistributed here.** 357 MB does not belong in a git
repository, and a copy would drift from the archive. The *version* DOI is
pinned, not the concept DOI, which follows later versions.
"""

from __future__ import annotations

import io
import statistics
import zipfile
from pathlib import Path
from typing import Dict, List, Set, Tuple

from . import ConversionContext, Dataset, FileSpec, register, safe_members, write_metadata

HOST_SPECIES = "Klebsiella pneumoniae"
ZENODO_RECORD = "11061100"


def _url(name: str) -> str:
    return f"https://zenodo.org/api/records/{ZENODO_RECORD}/files/{name}/content"


def read_matrix(path: Path) -> Tuple[List[str], List[str], Dict[Tuple[str, str], str]]:
    """Return (phage ids, host ids, {(phage, host): label}) for tested cells only.

    An empty cell is **not tested**, which is a third state the matrix carries
    and the schema does not: it is dropped rather than recorded as either
    outcome.
    """
    import csv

    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    phages = rows[0][1:]
    hosts = [row[0] for row in rows[1:]]
    outcomes: Dict[Tuple[str, str], str] = {}
    for row in rows[1:]:
        host = row[0]
        for phage, value in zip(phages, row[1:]):
            if value == "":
                continue
            outcomes[(phage, host)] = "infection" if float(value) == 1.0 else "no_infection"
    return phages, hosts, outcomes


def write_phage_fasta(
    archive: Path, members: Dict[str, str], keep: Set[str], out: Path, source_db: str
) -> int:
    """Concatenate the kept phage genomes, terminating every record.

    ⚠️ 56 of the 105 phage files are **not newline-terminated**, so a naive
    concatenation fuses each of them onto the next record's header and silently
    loses that phage.
    """
    written = 0
    with zipfile.ZipFile(archive) as handle, out.open("wb") as target:
        for phage in sorted(keep):
            raw = handle.read(members[phage])
            if raw.count(b">") != 1:
                raise SystemExit(f"{phage}: expected one record, found {raw.count(b'>')}")
            body = raw.split(b"\n", 1)[1] if b"\n" in raw else b""
            target.write(f">{phage} Klebsiella phage {phage} | Source: {source_db}\n".encode("ascii"))
            target.write(body if body.endswith(b"\n") else body + b"\n")
            written += 1
    return written


def write_host_fasta(
    archive: Path, members: Dict[str, str], keep: Set[str], out_dir: Path, source_db: str
) -> Tuple[int, List[int]]:
    """One file per host, contigs renamed ``<Host_ID>``, ``<Host_ID>_c2``, ...

    The first contig takes the bare ``Host_ID`` because that is what
    ``validate_private_source`` looks for in the file.
    """
    total = 0
    per_host: List[int] = []
    with zipfile.ZipFile(archive) as handle:
        for host in sorted(keep):
            raw = handle.read(members[host])
            contigs = 0
            with (out_dir / f"{host}.fna").open("wb") as target:
                for line in io.BytesIO(raw):
                    if line.startswith(b">"):
                        contigs += 1
                        name = host if contigs == 1 else f"{host}_c{contigs}"
                        target.write(
                            f">{name} {HOST_SPECIES} {host} | Source: {source_db}\n".encode("ascii")
                        )
                    else:
                        target.write(line if line.endswith(b"\n") else line + b"\n")
            per_host.append(contigs)
            total += contigs
    return total, per_host


def convert(ctx: ConversionContext) -> Dict[str, int]:
    phages, hosts, outcomes = read_matrix(ctx.paths["phage_host_interactions.csv"])
    phage_members = safe_members(ctx.paths["phages_genomes.zip"], ".fasta")
    host_members = safe_members(ctx.paths["klebsiella_genomes.zip"], ".fasta")

    pairs = {
        (phage, host): label
        for (phage, host), label in outcomes.items()
        if phage in phage_members and host in host_members
    }
    keep_phages = {phage for phage, _ in pairs}
    keep_hosts = {host for _, host in pairs}

    counts = {
        "cells": len(phages) * len(hosts),
        "tested": len(outcomes),
        "pairs": len(pairs),
        "interactions": sum(1 for label in pairs.values() if label == "infection"),
        "non_interactions": sum(1 for label in pairs.values() if label == "no_infection"),
        "phages": len(keep_phages),
        "hosts": len(keep_hosts),
    }

    if ctx.check_only:
        with zipfile.ZipFile(ctx.paths["klebsiella_genomes.zip"]) as handle:
            counts["contigs"] = sum(handle.read(host_members[h]).count(b">") for h in keep_hosts)
        _report(counts, None)
        return counts

    (ctx.out / "hosts").mkdir(parents=True, exist_ok=True)
    written = write_phage_fasta(
        ctx.paths["phages_genomes.zip"], phage_members, keep_phages,
        ctx.out / "phage.fasta", ctx.source_db,
    )
    if written != counts["phages"]:
        raise SystemExit(f"wrote {written} phage records, expected {counts['phages']}")
    counts["contigs"], per_host = write_host_fasta(
        ctx.paths["klebsiella_genomes.zip"], host_members, keep_hosts,
        ctx.out / "hosts", ctx.source_db,
    )

    counts["rows"] = write_metadata(
        ctx.out,
        ["Phage_ID", "Host_ID", "Host_name", "Source_DB", "interaction",
         "assay", "model_system", "Description", "Year_Isolated"],
        (
            [phage, host, f"{HOST_SPECIES} {host}", ctx.source_db, label,
             "plaque_assay", "in_vitro",
             "Laboratory-tested pair, Boeckaerts et al. 2024", "2024"]
            for (phage, host), label in sorted(pairs.items())
        ),
    )

    (ctx.out / "SOURCE.md").write_text(
        f"""# {ctx.source_db} - a laboratory host-range panel, as a private source

Built by `pbi datasets fetch {ctx.source_db}` (or the equivalent
`scripts/fetch_klebsiella_panel.py`) from public data. **Not redistributed
here**: the command downloads it, so this directory is reproducible but not a
copy of anybody's archive.

| | |
|---|---|
| Data | "PhageHostLearn - training and test data", Zenodo, doi:{DATASET.data_doi} |
| Licence | {DATASET.licence} |
| Paper | {DATASET.citation} |
| Pairs | {counts['pairs']:,} ({counts['interactions']} interactions, {counts['non_interactions']:,} tested non-interactions) |
| Genomes | {counts['phages']} phages, {counts['hosts']} host strains ({counts['contigs']:,} contigs) |

Rebuild: `pbi datasets fetch {ctx.source_db} --into {ctx.out.parent}`
""",
        encoding="utf-8",
    )
    _report(counts, per_host)
    return counts


def _report(counts: Dict[str, int], per_host: List[int] | None) -> None:
    print(
        f"\n  matrix                  {counts['cells']:,} cells, "
        f"{counts['tested']:,} tested in the laboratory"
    )
    print(
        f"  with a genome both sides {counts['pairs']:,} pairs "
        f"({counts['tested'] - counts['pairs']:,} dropped)"
    )
    print(
        f"  outcomes                {counts['interactions']} interactions, "
        f"{counts['non_interactions']:,} tested non-interactions"
    )
    print(
        f"  genomes                 {counts['phages']} phages, {counts['hosts']} host strains, "
        f"{counts.get('contigs', 0):,} contigs"
    )
    if per_host:
        print(
            f"  contigs per host        median {statistics.median(per_host)}, "
            f"range {min(per_host)}-{max(per_host)}, "
            f"{sum(1 for c in per_host if c == 1)} single-record"
        )


DATASET = register(
    Dataset(
        name="klebsiella_panel",
        title="Klebsiella phage-host specificity panel (Boeckaerts et al. 2024)",
        licence="CC-BY-4.0",
        citation=(
            "Boeckaerts, D., Stock, M., Ferriol-Gonzalez, C., Oteo-Iglesias, J., "
            "Sanjuan, R., Domingo-Calap, P., De Baets, B., & Briers, Y. (2024). "
            "Prediction of Klebsiella phage-host specificity at the strain level. "
            "Nature Communications, 15, 4355."
        ),
        paper_doi="10.1038/s41467-024-48675-6",
        data_doi="10.5281/zenodo.11061100",
        files={
            "phage_host_interactions.csv": FileSpec(
                _url("phage_host_interactions.csv"), 70303, "e4f7f15779f698f3b0f76164c9d44f22"
            ),
            "phages_genomes.zip": FileSpec(
                _url("phages_genomes.zip"), 1785630, "f43159fd3473e2d22a56fec27e8d443c"
            ),
            "klebsiella_genomes.zip": FileSpec(
                _url("klebsiella_genomes.zip"), 341431818, "9393f4953bb4de87ed15c7b286adf2f4"
            ),
        },
        expected={
            "cells": 28380,
            "tested": 12970,
            "pairs": 10006,
            "interactions": 333,
            "non_interactions": 9673,
            "phages": 105,
            "hosts": 200,
            "contigs": 18764,
        },
        description=(
            "105 phages x 200 clinical Klebsiella pneumoniae strains, 12,970 pairs tested "
            "in the laboratory. Draft assemblies, a median of 93.5 contigs per host."
        ),
        convert=convert,
        omits=(
            (
                "untested pairs",
                "2,964 of the 12,970 tested pairs lack a genome on one side and are dropped; "
                "the 15,410 untested cells of the matrix are a third state the schema does not "
                "carry and are not recorded as either outcome",
            ),
        ),
        notes=(
            "56 of the 105 phage FASTA files are not newline-terminated; concatenating them "
            "naively fuses each onto the next header and loses that phage.",
            "klebsiella_genomes.zip ships BLAST index files beside the FASTA files, so a naive "
            "file count reads 401 hosts instead of 200.",
        ),
    )
)
