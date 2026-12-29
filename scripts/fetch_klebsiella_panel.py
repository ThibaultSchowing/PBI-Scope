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
import sys
from pathlib import Path

# The conversion itself now lives in the package, as adapter #1 of
# ``pbi.datasets``, so that a second public dataset reuses the download,
# checksum, archive-safety and count-assertion machinery instead of
# reimplementing it slightly differently. This script stays because its exact
# path is cited in material that has already been written, and because
# ``python3 scripts/...`` works in a checkout with nothing installed.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pbi import datasets as ds  # noqa: E402
from pbi.datasets import klebsiella_panel  # noqa: E402,F401  (registers the adapter)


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

    dataset = ds.get(klebsiella_panel.DATASET.name)

    # validate_private_source() derives the source name from the directory name
    # (``source_db = source_dir.name``) and rejects a metadata.csv whose
    # Source_DB says anything else, so the two cannot be chosen independently.
    wanted = args.source_db or args.out.name
    if wanted != args.out.name:
        raise SystemExit(
            f"--source-db {args.source_db!r} does not match the output directory "
            f"{args.out.name!r}. PBI-Scope reads a private source's name from its "
            "directory, so the two must agree: either drop --source-db, or point "
            f"--out at a directory called {args.source_db!r}."
        )
    if wanted != dataset.name:
        raise SystemExit(
            f"this adapter writes the source {dataset.name!r}, so --out must name a "
            f"directory called {dataset.name!r}, not {wanted!r}. Rename the directory "
            "after the fetch if you need a different name, remembering that Source_DB "
            "in metadata.csv must be renamed with it."
        )

    code, _counts = ds.fetch(
        dataset,
        into=args.out.parent,
        cache=args.cache_dir or args.out.parent / ".zenodo-cache",
        accept_licence=True,  # CC BY 4.0: attribution only, and the citation is printed
        check_only=args.check_only,
    )
    if code == 0 and not args.check_only:
        print(f"\nwrote {args.out}/  (metadata.csv, phage.fasta, hosts/, SOURCE.md)")
        print("Validate it with:  pbi validate-private")
    return code


if __name__ == "__main__":
    sys.exit(main())
