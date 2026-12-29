"""Public interaction datasets, one adapter per source.

A published phage--host or phage--antibiotic dataset is never in the layout
PBI-Scope ingests, and every one of them is in a *different* wrong layout. The
machinery that is the same every time -- resolve a download URL, verify a
checksum before anything is written, convert, assert the counts, validate the
result -- lives here; the part that differs is one ``convert`` function per
source.

The design follows the one script that already worked
(``scripts/fetch_klebsiella_panel.py``) rather than inventing a framework around
it: that script is now :mod:`pbi.datasets.klebsiella_panel`, adapter number one,
so the generalisation is demonstrated against working code.

Three rules are enforced here rather than left to each adapter, because each was
paid for once already:

* **The name is the directory and the ``Source_DB``.**
  :func:`pbi.private_data.validate_private_source` derives a source's name from
  its directory and refuses a ``metadata.csv`` that disagrees, so the two cannot
  be chosen independently. ``Dataset.name`` is both.
* **The data DOI is pinned to a version, never to a concept DOI.** A concept DOI
  follows later versions, so every count in the project's own documentation
  would change silently when the depositors publish a revision.
* **Nothing is written under ``DATA_PATH``.** A dataset lands in
  ``PBI_PRIVATE_DATA_DIR``; pipeline outputs are immutable.

⚠️ A downloaded archive is untrusted input. Members are checked for absolute and
``..`` paths before extraction, and nothing is ever executed from a cache
directory.
"""

from __future__ import annotations

import csv
import hashlib
import logging
import os
import posixpath
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: SPDX identifiers whose only obligation is attribution (or none at all).
#: Anything *not* in this set needs explicit acceptance before a fetch, which
#: fails closed: an unrecognised or custom licence is treated as restrictive
#: rather than permissive, because the cost of the two mistakes is not
#: symmetric.
ATTRIBUTION_OR_FREER = frozenset(
    {
        "CC0-1.0",
        "CC-BY-4.0",
        "CC-BY-3.0",
        "MIT",
        "BSD-3-Clause",
        "Apache-2.0",
        "ODbL-1.0",
        "PDDL-1.0",
    }
)

#: What the project's own licence can live beside. A dataset under one of these
#: may be *fetched* by a user but its content may never be vendored into this
#: repository -- which is why no adapter ships data, only the recipe for it.
#: Stated here so that the rule has a single home rather than a comment per
#: adapter.
NEVER_VENDORED = "every dataset is fetched by the user, never redistributed here"


@dataclass(frozen=True)
class FileSpec:
    """One file of a deposit, pinned by size and checksum.

    ``md5`` because that is what Zenodo and Dryad publish; the point is to
    detect a changed deposit or a truncated download, not to resist an
    adversary who has already replaced the archive.
    """

    url: str
    size: int
    md5: str


@dataclass(frozen=True)
class SequenceSpec:
    """A reference genome an adapter needs but its deposit does not ship.

    Plenty of published datasets give measurements and no sequences, while
    ``validate_private_source`` requires a ``phage.fasta``. Those genomes come
    from NCBI, and a wrong accession is a wrong genome that joins confidently --
    the same failure mode as a recalled InChIKey. So the accession is pinned
    **with the length and the checksum of the sequence it must contain**, and a
    mismatch stops the conversion.

    The digest is taken over the uppercased sequence with all whitespace
    removed, not over the downloaded bytes: NCBI's line wrapping, its record
    description and its version suffix are all free to change without the
    genome changing.
    """

    accession: str
    organism: str
    length: int
    md5: str
    #: ``phage`` or ``host``; decides which file it is written into.
    role: str = "phage"


@dataclass(frozen=True)
class ConversionContext:
    """What an adapter's ``convert`` is handed."""

    dataset: "Dataset"
    #: Verified local copies, keyed by the name used in ``Dataset.files``.
    paths: Mapping[str, Path]
    #: The private source directory to write into. Already created.
    out: Path
    #: Equal to ``dataset.name``, passed explicitly so an adapter never has to
    #: reach back through ``out.name`` and get it subtly wrong.
    source_db: str
    #: True when the caller asked for verification and counting only.
    check_only: bool = False


@dataclass(frozen=True)
class Dataset:
    """A public dataset this project knows how to turn into a private source."""

    name: str
    title: str
    #: SPDX identifier. Gates :func:`requires_licence_acceptance`.
    licence: str
    citation: str
    paper_doi: str
    #: ⚠️ A **version** DOI. See the module docstring.
    data_doi: str
    files: Mapping[str, FileSpec]
    #: Counts asserted after conversion, so a changed deposit fails loudly
    #: rather than quietly producing fewer rows.
    expected: Mapping[str, int]
    convert: Callable[[ConversionContext], Dict[str, int]]
    description: str = ""
    #: Reference genomes the deposit does not ship, fetched from NCBI and
    #: verified against the pinned length and checksum. Declared rather than
    #: hidden inside ``convert`` so that ``pbi datasets show`` can state which
    #: genomes a conversion will attribute its measurements to.
    sequences: Mapping[str, SequenceSpec] = field(default_factory=dict)
    #: Optional imports the conversion needs (``openpyxl`` for a workbook).
    #: Checked before anything is downloaded, so a missing dependency is not
    #: discovered after 350 MB.
    needs: Tuple[str, ...] = ()
    #: What the adapter deliberately leaves out, and why. Printed by
    #: ``pbi datasets show``: a reader comparing the row count against the paper
    #: is owed the reason rather than left to wonder.
    omits: Tuple[Tuple[str, str], ...] = ()
    notes: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def total_bytes(self) -> int:
        return sum(spec.size for spec in self.files.values())

    @property
    def requires_licence_acceptance(self) -> bool:
        return self.licence not in ATTRIBUTION_OR_FREER


REGISTRY: Dict[str, Dataset] = {}


def register(dataset: Dataset) -> Dataset:
    """Add a dataset to the registry, refusing a duplicate name.

    A duplicate would mean two adapters writing one directory, and the second
    would silently win.
    """
    if dataset.name in REGISTRY:
        raise ValueError(f"a dataset called {dataset.name!r} is already registered")
    REGISTRY[dataset.name] = dataset
    return dataset


def names() -> List[str]:
    _load_adapters()
    return sorted(REGISTRY)


def get(name: str) -> Dataset:
    _load_adapters()
    try:
        return REGISTRY[name]
    except KeyError:
        raise KeyError(
            f"no dataset called {name!r}; known datasets: {', '.join(sorted(REGISTRY)) or 'none'}"
        ) from None


def _load_adapters() -> None:
    """Import the adapter modules so that they register themselves.

    Done lazily and by explicit name rather than by scanning the directory:
    importing whatever happens to be in a package directory is how a stray file
    becomes an executed one.
    """
    from importlib import import_module

    for module in ("klebsiella_panel", "bulssico_pas"):
        import_module(f"{__name__}.{module}")


# --------------------------------------------------------------------------
# Shared helpers. Every one of these was a local function in the Klebsiella
# script; they are here so adapter two does not reimplement them slightly
# differently.
# --------------------------------------------------------------------------


def md5_of(path: Path) -> str:
    digest = hashlib.md5()  # noqa: S324 - Zenodo and Dryad publish MD5
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(name: str, spec: FileSpec, cache: Path, echo=print) -> Path:
    """Download one file unless a correct copy is already cached.

    The checksum is verified **before** the file is moved into place, so an
    interrupted or corrupted download never becomes a cached copy that later
    runs trust.
    """
    target = cache / name
    if target.exists() and target.stat().st_size == spec.size and md5_of(target) == spec.md5:
        echo(f"  {name}: cached, MD5 verified")
        return target

    if not spec.url.startswith("https://"):
        raise SystemExit(f"{name}: refusing a non-HTTPS URL ({spec.url})")
    echo(f"  {name}: downloading {spec.size / 1e6:.1f} MB ...")
    tmp = target.with_name(target.name + ".part")
    with urllib.request.urlopen(spec.url) as response:  # noqa: S310 - checked https above
        with tmp.open("wb") as handle:
            while block := response.read(1 << 20):
                handle.write(block)
    got = md5_of(tmp)
    if got != spec.md5:
        tmp.unlink(missing_ok=True)
        raise SystemExit(
            f"{name}: MD5 is {got}, expected {spec.md5}.\n"
            "The file does not match the pinned version of the deposit. Nothing was written."
        )
    tmp.replace(target)
    echo(f"  {name}: MD5 verified")
    return target


def fetch_files(dataset: Dataset, cache: Path, echo=print) -> Dict[str, Path]:
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    return {name: download(name, spec, cache, echo) for name, spec in dataset.files.items()}


def safe_members(archive: Path, suffix: str, skip_prefixes: Sequence[str] = ("._",)) -> Dict[str, str]:
    """Map stem -> member name for the genuine ``suffix`` files in a zip.

    Skips directory entries, macOS resource forks and anything that is not the
    wanted suffix -- ``klebsiella_genomes.zip`` ships BLAST index files beside
    its FASTA files, so a naive file count reads 401 hosts instead of 200.
    Refuses any member whose path would escape the archive.
    """
    found: Dict[str, str] = {}
    with zipfile.ZipFile(archive) as handle:
        for member in handle.namelist():
            if member.endswith("/") or "__MACOSX" in member:
                continue
            base = posixpath.basename(member)
            if not base or not base.endswith(suffix):
                continue
            if any(base.startswith(prefix) for prefix in skip_prefixes):
                continue
            if posixpath.isabs(member) or ".." in member.split("/"):
                raise SystemExit(f"{archive.name}: refusing unsafe member {member!r}")
            stem = base[: -len(suffix)]
            if stem in found:
                raise SystemExit(f"{archive.name}: two members share the stem {stem!r}")
            found[stem] = member
    return found


EUTILS_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"


def fetch_sequence(spec: SequenceSpec, cache: Path, echo=print) -> str:
    """Return one pinned genome's sequence, downloading it unless cached.

    ``NCBI_EMAIL`` and ``NCBI_API_KEY`` are passed through when the environment
    sets them, because NCBI asks for contact details from automated clients and
    the pipeline already holds them. They are never printed.
    """
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / f"{spec.accession}.fasta"
    if not target.exists():
        params = {"db": "nuccore", "id": spec.accession, "rettype": "fasta", "retmode": "text"}
        for key, variable in (("email", "NCBI_EMAIL"), ("api_key", "NCBI_API_KEY")):
            value = os.environ.get(variable, "").strip()
            if value:
                params[key] = value
        from urllib.parse import urlencode

        echo(f"  {spec.accession}: fetching {spec.organism} from NCBI ...")
        with urllib.request.urlopen(f"{EUTILS_EFETCH}?{urlencode(params)}") as response:  # noqa: S310
            body = response.read()
        target.write_bytes(body)
    else:
        echo(f"  {spec.accession}: cached")

    text = target.read_text(encoding="ascii", errors="replace")
    records = [line for line in text.splitlines() if line.startswith(">")]
    sequence = "".join(
        line.strip().upper() for line in text.splitlines() if not line.startswith(">")
    )
    problem = None
    if len(records) != 1:
        problem = f"{len(records)} records, expected exactly one"
    elif len(sequence) != spec.length:
        problem = f"{len(sequence):,} bases, expected {spec.length:,}"
    else:
        got = hashlib.md5(sequence.encode("ascii")).hexdigest()  # noqa: S324 - integrity, not secrecy
        if got != spec.md5:
            problem = f"sequence MD5 {got}, expected {spec.md5}"
    if problem:
        target.unlink(missing_ok=True)
        raise SystemExit(
            f"{spec.accession} ({spec.organism}): {problem}. The accession no longer holds the "
            "pinned genome, so nothing was written. The cached copy has been removed."
        )
    return sequence


def write_fasta(path: Path, records: Sequence[Tuple[str, str, str]], width: int = 70) -> int:
    """Write ``(identifier, description, sequence)`` records, newline-terminated.

    The identifier is the first whitespace-separated token, which is what
    ``validate_private_source`` and the FASTA index both key on.
    """
    with path.open("w", encoding="ascii", newline="\n") as handle:
        for identifier, description, sequence in records:
            handle.write(f">{identifier} {description}\n")
            for start in range(0, len(sequence), width):
                handle.write(sequence[start : start + width] + "\n")
    return len(records)


def write_metadata(out: Path, columns: Sequence[str], rows: Iterable[Sequence[object]]) -> int:
    """Write ``metadata.csv``, returning the number of data rows.

    Rows end in ``\\r\\n``, which is what :mod:`csv` writes and what RFC 4180
    specifies; pandas reads it and the panel already shipped uses it.

    ⚠️ ``newline=""`` is what keeps that at one line break. Without it the
    module's own ``\\r\\n`` is translated again on the way out, giving
    ``\\r\\r\\n`` and an invisible carriage return on every value.
    """
    written = 0
    with (out / "metadata.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(list(columns))
        for row in rows:
            writer.writerow(list(row))
            written += 1
    return written


def verdict(dataset: Dataset, counts: Mapping[str, int], echo=print) -> int:
    """0 when every expected count matches, 1 otherwise."""
    wrong = {
        key: (counts[key], want)
        for key, want in dataset.expected.items()
        if key in counts and counts[key] != want
    }
    missing = [key for key in dataset.expected if key not in counts]
    if wrong or missing:
        echo("\nThese counts do not match the pinned version of the deposit:")
        for key, (got, want) in sorted(wrong.items()):
            echo(f"  {key}: {got:,}, expected {want:,}")
        for key in missing:
            echo(f"  {key}: not reported by the conversion, expected {dataset.expected[key]:,}")
        return 1
    echo("\nAll counts match the published dataset.")
    return 0


def default_destination(dataset: Dataset, into: Optional[Path] = None) -> Path:
    """Where a dataset lands.

    ``PBI_PRIVATE_DATA_DIR`` rather than a hardcoded path, and never anything
    under ``DATA_PATH``: pipeline outputs are immutable.
    """
    root = Path(into) if into is not None else Path(os.environ.get("PBI_PRIVATE_DATA_DIR", "private_data"))
    return root / dataset.name


def fetch(
    dataset: Dataset,
    into: Optional[Path] = None,
    cache: Optional[Path] = None,
    accept_licence: bool = False,
    check_only: bool = False,
    echo=print,
) -> Tuple[int, Dict[str, int]]:
    """Download, verify, convert and count one dataset.

    Returns ``(exit code, counts)``. Validation of the written source is the
    caller's to run -- the CLI does it -- so that this function stays usable
    from a test without a database.
    """
    for module in dataset.needs:
        try:
            __import__(module)
        except ImportError:
            raise SystemExit(
                f"{dataset.name} needs the '{module}' package to read its files. "
                f"Install it with:  pip install {module}"
            ) from None

    if dataset.requires_licence_acceptance and not accept_licence:
        raise SystemExit(
            f"{dataset.name} is licensed {dataset.licence}, which carries terms beyond "
            "attribution. Read them, then re-run with --accept-licence.\n"
            f"  {dataset.citation}\n"
            f"  data: https://doi.org/{dataset.data_doi}\n"
            f"⚠️ {NEVER_VENDORED}: this fetches into your own build and nothing is added "
            "to the repository."
        )

    echo(f"{dataset.title}")
    echo(f"  licence {dataset.licence}, data doi:{dataset.data_doi}, paper doi:{dataset.paper_doi}")
    paths = fetch_files(dataset, cache or default_destination(dataset, into).parent / ".dataset-cache", echo)

    out = default_destination(dataset, into)
    if not check_only:
        # Only the source directory. ``hosts/`` is the adapter's to create,
        # because an empty one is not the same as an absent one: once it exists,
        # every owned Host_ID must resolve to a file inside it.
        out.mkdir(parents=True, exist_ok=True)

    counts = dataset.convert(
        ConversionContext(
            dataset=dataset, paths=paths, out=out, source_db=dataset.name, check_only=check_only
        )
    )
    return verdict(dataset, counts, echo), counts
