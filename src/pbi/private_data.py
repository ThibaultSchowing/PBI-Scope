from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

import pandas as pd

from .compounds import (
    CompoundKeyError,
    compound_key,
    is_inchikey,
    normalise_dose,
    slugify_compound_name,
)
from .interaction_id import (
    InteractionKeyError,
    compute_interaction_id,
    partially_populated_key_fields,
)

if TYPE_CHECKING:
    import duckdb


MANDATORY_COLUMNS = ["Phage_ID", "Host_ID", "Host_name", "Source_DB", "interaction"]

# Columns that describe the *identity* of an observation rather than an
# arbitrary extra field. All optional: a five-column ``metadata.csv`` is still
# valid, and because every one of these defaults to empty (or, for the two
# source columns, to the row's own ``Source_DB``) such a file produces exactly
# the identifiers it would have produced had these columns never existed.
#
# ``Phage_Source_DB`` / ``Host_Source_DB`` complete the composite key
# ``(Phage_ID, Source_DB)`` for the entities an observation points at. They
# matter only once an interaction references a phage or host owned by another
# source; until then they equal the row's own source. See
# :mod:`pbi.interaction_id`.
IDENTITY_COLUMNS = ["Interaction_ID", "Phage_Source_DB", "Host_Source_DB"]

# Columns that distinguish two observations of the same pair: the same phage and
# host assayed two ways, in two model systems or at two timepoints are two
# results, not one. They take part in the interaction's identity, which is why
# they are stored as columns rather than swept into ``private_entity_attributes``
# - an identifier a reader cannot re-derive from the database is not much of an
# identifier.
OBSERVATION_COLUMNS = ["assay", "model_system", "host_state", "replicate", "MOI", "Timepoint_h"]

# Of those, the ones stored as DOUBLE. A value that is not a number is kept
# verbatim in the identity but cannot be stored in the column, so validation
# warns rather than letting it vanish.
NUMERIC_OBSERVATION_COLUMNS = ["MOI", "Timepoint_h"]

# Columns that describe the observation without identifying it. Two rows that
# agree on every identity column but disagree here are the *same* interaction
# described twice, so only one of them can be stored - validation says so rather
# than dropping a value in silence.
#
# ``effect`` is deliberately not in the key. The rule the key follows is that a
# different model system is a different experiment while a different readout is
# a different measurement of the same one, and ``effect`` names what the readout
# was taken to show. Adding it would also change every identifier already
# issued, which is a release with a migration attached, not an edit.
DESCRIPTIVE_COLUMNS = ["effect", "Phage_Titre_PFU_mL", "Cocktail_ID"]

NUMERIC_DESCRIPTIVE_COLUMNS = ["Phage_Titre_PFU_mL"]

# The perturbation applied to the bacterium. Not compound-only: a host induced
# to filament by anhydrotetracycline against an ``mreB`` construct is perturbed
# genetically, and a link table called "compounds" would have had nowhere to put
# it. ``Condition_Type`` says which kind a row is.
#
# Every one of these except ``Dose_mg_L`` takes part in the interaction's
# identity (:data:`pbi.interaction_id.CONDITION_KEY_FIELDS`): two doses of one
# antibiotic are two interactions, because what was done to the bacterium
# differs. ``Dose_mg_L`` is derived from ``Dose_Value`` and ``Dose_Unit``, and
# an identifier that depended on it would depend on whether a molecular weight
# happened to be known when the row was ingested.
CONDITION_COLUMNS = [
    "Condition_Type",
    "Agent",
    "Compound_Key",
    "Target",
    "Dose_Value",
    "Dose_Unit",
    "Dose_Qualifier",
    "Role",
]

NUMERIC_CONDITION_COLUMNS = ["Dose_Value"]

# The readout. Long rather than wide, so a new metric is a new row instead of a
# migration: one table holds an MIC, a FICI and a plaque radius, and holds both
# a summary row (``N`` = 414 plaques, ``Dispersion`` = 0.26) and the raw
# per-plaque rows behind it.
#
# None of these is in the identity, which is the point: two rows that differ
# only in their metric are two measurements of one interaction - a plaque
# radius and a cell length from the same assay - and both are kept.
MEASUREMENT_COLUMNS = [
    "Metric",
    "Metric_Definition",
    "Value",
    "Value_Text",
    "Unit",
    "Dispersion",
    "Dispersion_Type",
    "N",
    "Observation_Index",
    "Applies_To",
    "Call",
    "Threshold_Synergy",
    "Threshold_Antagonism",
    "Readout",
]

NUMERIC_MEASUREMENT_COLUMNS = [
    "Value",
    "Dispersion",
    "N",
    "Threshold_Synergy",
    "Threshold_Antagonism",
]

#: Tables whose private rows are replaced wholesale when a source is ingested
#: again or disappears. Listed once rather than at each call site: forgetting a
#: new table here leaves its rows behind after the source that wrote them is
#: removed, which is a leak no error reports.
PRIVATE_SOURCE_TABLES = [
    "fact_phages",
    "private_interactions",
    "private_entity_attributes",
    "private_interaction_conditions",
    "private_interaction_measurements",
]

#: ``Condition_Type`` values that mean "nothing was applied". A row carrying one
#: of these is treated as condition-free, so a user can write an explicit
#: control row rather than leaving the columns blank and wondering whether the
#: blank meant "no condition" or "not recorded".
NO_CONDITION_TYPES = frozenset({"", "none", "no", "control", "untreated", "-"})

# Everything else in a ``metadata.csv`` is an extra attribute.
RECOGNIZED_COLUMNS = (
    MANDATORY_COLUMNS
    + IDENTITY_COLUMNS
    + OBSERVATION_COLUMNS
    + DESCRIPTIVE_COLUMNS
    + CONDITION_COLUMNS
    + MEASUREMENT_COLUMNS
)

# ``interaction`` is free-form on purpose: users label pairs in their own
# vocabulary (``virulent``, ``lysogenic``, ``plaque_assay`` ...). But a label
# that *denies* an interaction must not be served as one, or a laboratory-tested
# non-infection would arrive in training data as a positive pair and would also
# be excluded from sampled negatives as a "known interaction".
#
# Only these labels are read as a denial. Anything else — including an empty
# label — is read as an asserted interaction, so an existing dataset's rows keep
# the meaning they had before this set existed. Compared after
# ``lower()``/``strip()`` and with ``-``/spaces folded to ``_``.
NON_INTERACTION_LABELS = frozenset(
    {
        "no_infection",
        "no_interaction",
        "non_host",
        "not_host",
        "no_lysis",
        "no_plaque",
        "no_growth",
        "negative",
        "resistant",
        "not_infective",
        "not_susceptible",
        "no",
        "false",
        "0",
    }
)
MAX_ERROR_EXAMPLES = 20

#: Optional per-source file declaring the sources a source resolves against.
#:
#: A host-range panel arrives first and the synergy work follows months later,
#: against the same strains. Without this, the second source has to carry a copy
#: of every sequence the first one already holds.
#:
#: Declared rather than inferred from ``metadata.csv`` for three reasons: the
#: dependency graph can be built without parsing every CSV, which is what makes
#: ordering cheap; a declaration can be checked both ways (declared-but-unused,
#: used-but-undeclared); and validation knows what to load before it reads a row.
SOURCE_CONFIG_FILENAME = "source.yaml"
#: ``public_references`` is a separate list on purpose. A public ``Source_DB``
#: cannot be resolved against the private root, so folding the two together
#: would make "I meant RefSeq" and "I misspelt my colleague's directory name"
#: the same declaration.
SOURCE_CONFIG_KEYS = frozenset({"references", "public_references"})
#: ``Host_Source_DB: none`` says the host was tested but is **not deposited
#: anywhere**. It answers "nowhere", where a reference answers "in that source"
#: and the default answers "here".
#:
#: It is deliberately not ``Host_ID = "unknown"``, which says something else:
#: "I did not record which strain". A laboratory that knows it tested
#: *E. coli* TD2158 should not have to forget that to be ingested, and two
#: undeposited strains must stay distinguishable from each other.
#:
#: Spelt in the *source* column rather than the identifier because an identifier
#: carrying a second meaning is the mistake this whole key already avoids once
#: (``entity_id = Phage_ID + "|" + Host_ID``).
UNSEQUENCED_SOURCE_DB = "none"
# Extension precedence for per-host files. ``.fna`` comes first because it is
# the canonical extension emitted by the host-download workflow; when multiple
# files exist for the same Host_ID, the first extension in this tuple wins.
HOST_FASTA_EXTENSIONS = (".fna", ".fasta", ".fa")

logger = logging.getLogger(__name__)


@dataclass
class PrivateSourceValidation:
    source_dir: Path
    source_db: str
    errors: List[str]
    warnings: List[str]
    stats: Dict[str, int]
    metadata_df: Optional[pd.DataFrame] = None
    extra_columns: Optional[List[str]] = None
    #: The identifiers this source supplies *locally*, for another source to
    #: resolve against. Not the identifiers it uses: a referencing source uses
    #: identifiers it provides none of.
    provides_phages: Set[str] = field(default_factory=set)
    provides_hosts: Set[str] = field(default_factory=set)

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


@dataclass
class SourceReferences:
    """What a source declares about the sources it resolves against."""

    source_db: str
    references: List[str] = field(default_factory=list)
    public_references: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def declares_anything(self) -> bool:
        return bool(self.references or self.public_references)

    def owns(self, source_db: str) -> bool:
        """True when ``source_db`` is this source itself."""
        return source_db == self.source_db

    def resolves(self, source_db: str) -> bool:
        """True when a row may point at ``source_db``."""
        return (
            self.owns(source_db)
            or source_db in self.references
            or source_db in self.public_references
        )


def is_unsequenced(source_db: object) -> bool:
    """True when a ``*_Source_DB`` value declares "not deposited anywhere".

    Compared case-insensitively because ``none``, ``None`` and ``NONE`` are the
    same statement to anyone typing a spreadsheet, and a capital letter
    silently turning a declaration into a dangling pointer would be a cruel way
    to learn the convention.
    """
    return isinstance(source_db, str) and source_db.strip().lower() == UNSEQUENCED_SOURCE_DB


def _reference_name_problem(name: object, source_db: str, key: str) -> Optional[str]:
    """Why ``name`` is not usable as a reference, or None."""
    if not isinstance(name, str) or not name.strip():
        return f"'{key}' contains an entry that is not a source name: {name!r}"
    cleaned = name.strip()
    # A reference names a sibling directory, exactly as ``Source_DB`` does.
    # Accepting a path would let a source reach outside the private root, and
    # would make the name no longer equal to the ``Source_DB`` it stands for.
    if cleaned in {".", ".."} or "/" in cleaned or "\\" in cleaned:
        return (
            f"'{key}' entry '{cleaned}' is not a source name; a reference names a "
            "sibling directory inside the private root, not a path"
        )
    if cleaned == source_db:
        return f"'{key}' declares that '{source_db}' references itself"
    if is_unsequenced(cleaned):
        return (
            f"'{key}' entry '{cleaned}' is the reserved value for a host that is not "
            "deposited anywhere; it is written in Host_Source_DB on the rows it "
            "applies to, not declared as a source to resolve against"
        )
    return None


def read_source_references(source_dir: Path) -> SourceReferences:
    """Read ``source.yaml``, if there is one.

    A source without the file declares nothing, which is every source that
    exists today. Anything wrong with the file is an **error** rather than a
    silently ignored line: a misspelt ``reference:`` would leave the source
    resolving against nothing, and the error a reader would then see is about a
    missing ``phage.fasta``, which is true and useless.
    """
    source_dir = Path(source_dir)
    declared = SourceReferences(source_db=source_dir.name)
    path = source_dir / SOURCE_CONFIG_FILENAME
    if not path.exists():
        return declared

    try:
        import yaml

        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - any parse failure is one message
        declared.errors.append(f"{SOURCE_CONFIG_FILENAME} cannot be parsed: {exc}")
        return declared

    if raw is None:
        return declared
    if not isinstance(raw, dict):
        declared.errors.append(
            f"{SOURCE_CONFIG_FILENAME} must be a mapping of "
            f"{sorted(SOURCE_CONFIG_KEYS)} to lists of source names"
        )
        return declared

    unknown = sorted(str(key) for key in raw if key not in SOURCE_CONFIG_KEYS)
    if unknown:
        declared.errors.append(
            f"{SOURCE_CONFIG_FILENAME} has unrecognised key(s) {unknown}; expected "
            f"{sorted(SOURCE_CONFIG_KEYS)}. A misspelt key would leave this source "
            "resolving against nothing, so it is reported rather than ignored"
        )

    for key, target in (
        ("references", declared.references),
        ("public_references", declared.public_references),
    ):
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(value, str) or not isinstance(value, (list, tuple)):
            declared.errors.append(
                f"{SOURCE_CONFIG_FILENAME} '{key}' must be a list of source names, "
                f"not {type(value).__name__}"
            )
            continue
        for name in value:
            problem = _reference_name_problem(name, declared.source_db, key)
            if problem:
                declared.errors.append(f"{SOURCE_CONFIG_FILENAME} {problem}")
                continue
            cleaned = name.strip()
            if cleaned not in target:
                target.append(cleaned)

    if declared.errors:
        # A declaration that is partly wrong is not partly used: acting on half
        # of it would resolve some rows and leave others dangling, which is the
        # failure this file exists to make impossible.
        declared.references.clear()
        declared.public_references.clear()
    return declared


def measure_fasta(fasta_path: Path, per_record: bool = True) -> Dict[str, Tuple[int, float, int]]:
    """Measure length, GC content and record count of a FASTA file.

    Reads line by line, so an assembly is never held in memory.

    Args:
        fasta_path: File to read.
        per_record: True for one entry per record, keyed on the first token of
            its header (record count is always 1). False pools every record
            into one entry keyed on the file's stem — what a draft assembly's
            contigs are: one genome, with the count of contigs.

    Returns:
        ``{identifier: (length, gc_percent, records)}``. Length counts every
        base, ambiguous ones included; GC is ``(G + C) / length * 100``, the
        convention PhageScope's ``GC_content`` uses, so private and public rows
        are comparable. An entry of length zero is skipped.
    """
    measurements: Dict[str, Tuple[int, float, int]] = {}
    name: Optional[str] = None if per_record else fasta_path.stem
    length = gc = 0
    records = 0

    def flush() -> None:
        if name is not None and length:
            measurements[name] = (length, round(100.0 * gc / length, 4), records)

    with open(fasta_path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if line.startswith(">"):
                if per_record:
                    flush()
                    name = _extract_fasta_identifier(line) or None
                    length = gc = 0
                records = 1 if per_record else records + 1
                continue
            sequence = line.strip().upper()
            length += len(sequence)
            gc += sequence.count("G") + sequence.count("C")
    flush()
    return measurements


def normalize_interaction_label(label: object) -> str:
    """Fold an ``interaction`` label to the form compared against the label sets."""
    if label is None:
        return ""
    text = str(label).strip().lower()
    if text in {"nan", "none"}:
        return ""
    for char in (" ", "-", "/"):
        text = text.replace(char, "_")
    while "__" in text:
        text = text.replace("__", "_")
    return text.strip("_")


def is_non_interaction_label(label: object) -> bool:
    """True when the label denies an interaction (see ``NON_INTERACTION_LABELS``)."""
    return normalize_interaction_label(label) in NON_INTERACTION_LABELS


def _text(value: object) -> str:
    """Normalise one CSV cell to a stripped string, treating missing as empty."""
    if value is None:
        return ""
    if isinstance(value, float) and value != value:  # NaN
        return ""
    try:
        if value is pd.NA:
            return ""
    except TypeError:  # pragma: no cover - pd.NA comparison is total, but be safe
        pass
    return str(value).strip()


def row_condition(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return the condition a ``metadata.csv`` row records, or None.

    Path A puts one condition on the interaction's own row, so a row either
    perturbs the bacterium or does not. A row perturbs it when any condition
    column carries a value **and** ``Condition_Type`` does not say otherwise:
    ``none``, ``control`` and ``untreated`` are read as "nothing applied", so a
    user can write an explicit control row instead of leaving the columns blank
    and leaving a reader to guess whether blank meant "no condition" or "not
    recorded".

    ``Agent`` alone is enough. Requiring ``Condition_Type`` would make the
    commonest row - an antibiotic and a dose - fail for want of a word the
    schema can infer, and ``Condition_Type`` is then defaulted to ``compound``
    only when the agent resolves to a molecule, never guessed from the name.
    """
    declared = _text(row.get("Condition_Type")).lower()
    if declared and declared in NO_CONDITION_TYPES:
        return None

    condition = {field: _text(row.get(field)) for field in CONDITION_COLUMNS}
    if not any(condition.values()):
        return None
    return condition


def row_has_condition(row: Dict[str, Any]) -> bool:
    """True when the row records a perturbation (see :func:`row_condition`)."""
    return row_condition(row) is not None


def condition_identity_view(condition: Dict[str, Any]) -> Dict[str, Any]:
    """The part of a condition that takes part in the interaction's identity.

    ``Compound_Key`` is dropped, which is the point of this function.

    It is in :data:`pbi.interaction_id.CONDITION_KEY_FIELDS` because a source
    that identifies a molecule by key rather than by name must still be
    distinguishable. But the key *stored* in
    ``private_interaction_conditions`` is **resolved** - a name is looked up in
    ``dim_compound``, so ``ciprofloxacin`` becomes an InChIKey - and a resolved
    value must not reach the identity, for the same two reasons ``Dose_mg_L``
    does not:

    * it would make an id depend on whether the seed table happened to contain
      the compound when the row was ingested, so extending the seed would
      silently reissue identifiers;
    * a laboratory writing ``Agent=ciprofloxacin`` and one writing the agent
      *and* its InChIKey would get two ids for one experiment.

    ``Agent`` is stored verbatim, so a reader holding a stored condition row can
    still re-derive its interaction's id - which is the property the whole
    identity design rests on.
    """
    return {
        field: value
        for field, value in condition.items()
        if field != "Compound_Key"
    }


def _column_or_null(frame: pd.DataFrame, column: str, numeric: bool = False) -> pd.Series:
    """Return one column as a typed Series, or an all-null one if it is absent.

    Every column added in 0.10.0 is optional, so the insert needs a column of
    the right dtype whether the file supplied one or not. An empty string is
    stored as NULL rather than as ``''``: a reader filtering on ``IS NULL``
    should not have to know which of the two a particular exporter wrote.
    """
    if column not in frame.columns:
        return pd.Series(
            pd.NA,
            index=frame.index,
            dtype="Float64" if numeric else "string",
        )
    text = frame[column].astype("string").str.strip()
    if numeric:
        return pd.to_numeric(text, errors="coerce")
    return text.where(text.str.len() > 0, pd.NA)


def _extract_fasta_identifier(header_line: str) -> str:
    if not header_line.startswith(">"):
        raise ValueError("FASTA header must start with '>'")
    header = header_line[1:].strip()
    # Empty identifiers are ignored by callers to keep error messages actionable elsewhere.
    return header.split()[0] if header else ""


def parse_fasta_ids(fasta_path: Path) -> tuple[Set[str], Set[str]]:
    """
    Parse FASTA identifiers using the first token of each header line.

    Args:
        fasta_path: Path to FASTA file.

    Returns:
        Tuple (all_ids, duplicate_ids), where both items are sets of IDs.
    """
    ids: Set[str] = set()
    duplicates: Set[str] = set()

    with fasta_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.startswith(">"):
                continue
            seq_id = _extract_fasta_identifier(line)
            if not seq_id:
                continue
            if seq_id in ids:
                duplicates.add(seq_id)
            ids.add(seq_id)

    return ids, duplicates


def _entity_owner_column(frame: pd.DataFrame, column: str, source_db: str) -> pd.Series:
    """The source each row says an entity lives in, defaulting to its own.

    ⚠️ Not a prefixed identifier such as ``lab_panel:P1``. That would make the
    identifier non-atomic, break any id containing a colon, and smuggle a second
    field into the key column - the same mistake as ``entity_id = Phage_ID + "|"
    + Host_ID``, in the same place.
    """
    if column not in frame.columns:
        return pd.Series([source_db] * len(frame), index=frame.index, dtype=object)
    values = frame[column].astype(str).str.strip()
    return values.where(values.str.len() > 0, source_db)


def _unresolvable_pointers(
    frame: pd.DataFrame,
    owners: pd.Series,
    id_column: str,
    owner_column: str,
    declared: "SourceReferences",
    known_entities: Optional[Mapping[str, Mapping[str, Set[str]]]],
) -> List[str]:
    """Rows whose entity cannot be found where they say it lives."""
    kind = "phages" if id_column == "Phage_ID" else "hosts"
    messages: List[str] = []
    undeclared: Dict[str, Set[str]] = {}
    absent: Dict[str, Set[str]] = {}
    unsequenced: Set[str] = set()
    for owner, identifier in zip(owners.tolist(), frame[id_column].astype(str).tolist()):
        if declared.owns(owner):
            continue  # resolved locally, below
        if is_unsequenced(owner):
            # "Not deposited anywhere" is a real answer for a host, and no
            # answer at all for a phage: a phage with no sequence is a row with
            # nothing in it, not a recorded experiment.
            if kind == "hosts":
                continue
            unsequenced.add(identifier)
            continue
        if not declared.resolves(owner):
            undeclared.setdefault(owner, set()).add(identifier)
            continue
        if owner in declared.public_references:
            # Nothing here can check a public source: the database does not
            # exist yet when the manifest is built. Ingestion checks it.
            continue
        provided = (known_entities or {}).get(owner, {}).get(kind, set())
        if identifier not in provided:
            absent.setdefault(owner, set()).add(identifier)

    if unsequenced:
        messages.append(
            f"{owner_column} is '{UNSEQUENCED_SOURCE_DB}' for "
            f"{sorted(unsequenced)[:MAX_ERROR_EXAMPLES]}, which is only meaningful for a "
            "host: a phage's sequence is what a private source supplies. Remove the "
            "rows, or supply the phage in phage.fasta"
        )
    for owner in sorted(undeclared):
        messages.append(
            f"{owner_column} '{owner}' is neither this source nor a declared "
            f"reference (for {sorted(undeclared[owner])[:MAX_ERROR_EXAMPLES]}); add it "
            f"to 'references' in {SOURCE_CONFIG_FILENAME} for a private source, or to "
            "'public_references' for a public Source_DB"
        )
    for owner in sorted(absent):
        messages.append(
            f"{id_column} not found in referenced source '{owner}': "
            f"{sorted(absent[owner])[:MAX_ERROR_EXAMPLES]}"
        )
    return messages


def _required_files(source_dir: Path) -> Dict[str, Path]:
    return {
        "metadata.csv": source_dir / "metadata.csv",
        "phage.fasta": source_dir / "phage.fasta",
    }


def _host_candidates(host_dir: Path, host_id: str) -> List[Path]:
    """Return all candidate per-host FASTA paths for supported extensions."""
    return [host_dir / f"{host_id}{ext}" for ext in HOST_FASTA_EXTENSIONS]


def _resolve_host_file(host_dir: Path, host_id: str) -> Optional[Path]:
    """Return the first existing per-host FASTA path, or None when absent."""
    for candidate in _host_candidates(host_dir, host_id):
        if candidate.exists():
            return candidate
    return None


def validate_private_source(
    source_dir: Path,
    include_dataframe: bool = False,
    known_entities: Optional[Mapping[str, Mapping[str, Set[str]]]] = None,
) -> PrivateSourceValidation:
    """Validate one private source.

    ``known_entities`` maps a source name to the identifiers it provides
    (``{"phages": {...}, "hosts": {...}}``) and is supplied by
    :func:`validate_private_sources`. Without it a source that declares
    references cannot be judged, and this says so rather than reporting the
    ``phage.fasta`` it is missing on purpose.
    """
    source_dir = Path(source_dir)
    source_db = source_dir.name
    errors: List[str] = []
    warnings: List[str] = []
    stats: Dict[str, int] = {
        "rows": 0,
        "unique_phages": 0,
        "unique_hosts": 0,
        "unique_interactions": 0,
        "conditions": 0,
        "measurements": 0,
        "extra_attributes": 0,
        "unsequenced_hosts": 0,
    }

    if is_unsequenced(source_db):
        # Fatal and worth stopping on: with a source actually called "none",
        # ``Host_Source_DB: none`` would mean either "not deposited anywhere" or
        # "held by that source", and nothing could tell the two apart.
        errors.append(
            f"A private source may not be named '{source_db}': that value is reserved "
            "for Host_Source_DB, where it means the host is not deposited anywhere. "
            "Rename the directory"
        )
        return PrivateSourceValidation(source_dir, source_db, errors, warnings, stats)

    declared = read_source_references(source_dir)
    errors.extend(declared.errors)
    warnings.extend(declared.warnings)
    if declared.declares_anything and known_entities is None:
        errors.append(
            f"{source_db} declares references in {SOURCE_CONFIG_FILENAME}, so it "
            "cannot be validated on its own: validate the private root instead "
            "(validate_private_roots, or validate_private_sources with every "
            "source it resolves against)"
        )
        return PrivateSourceValidation(source_dir, source_db, errors, warnings, stats)
    if declared.errors:
        return PrivateSourceValidation(source_dir, source_db, errors, warnings, stats)

    required = _required_files(source_dir)
    if not required["metadata.csv"].exists():
        errors.append("Missing required files: metadata.csv")
        return PrivateSourceValidation(source_dir, source_db, errors, warnings, stats)
    # ``phage.fasta`` is required *unless every Phage_ID resolves elsewhere*,
    # which is only knowable once the rows have been read. Its absence is held
    # here and reported below, beside the identifiers that needed it, so a
    # referencing source is not told off for a file it is right not to have.
    phage_fasta_missing = not required["phage.fasta"].exists()

    try:
        df = pd.read_csv(required["metadata.csv"], dtype=str, keep_default_na=False)
    except Exception as exc:
        errors.append(f"metadata.csv cannot be parsed: {exc}")
        return PrivateSourceValidation(source_dir, source_db, errors, warnings, stats)

    missing_columns = [col for col in MANDATORY_COLUMNS if col not in df.columns]
    if missing_columns:
        errors.append(f"metadata.csv missing required columns: {missing_columns}")
        return PrivateSourceValidation(source_dir, source_db, errors, warnings, stats)

    df = df.copy()
    for col in df.select_dtypes(include=["object", "string"]).columns:
        df[col] = df[col].str.strip()

    stats["rows"] = len(df)
    if len(df) == 0:
        errors.append("metadata.csv is empty")

    for col in MANDATORY_COLUMNS:
        invalid_rows = df.index[df[col].astype(str).str.len() == 0].tolist()
        if invalid_rows:
            errors.append(
                f"metadata.csv column '{col}' has empty values at rows "
                f"{[row + 2 for row in invalid_rows[:MAX_ERROR_EXAMPLES]]}"
            )

    unique_sources = sorted(set(v for v in df["Source_DB"].astype(str).tolist() if v))
    if unique_sources != [source_db]:
        errors.append(
            f"Source_DB mismatch: expected only '{source_db}', found {unique_sources or ['<empty>']}"
        )

    normalized_interactions = df["interaction"].astype(str).str.lower()
    df["interaction"] = normalized_interactions

    if phage_fasta_missing:
        phage_ids: Set[str] = set()
    else:
        phage_ids, phage_duplicates = parse_fasta_ids(required["phage.fasta"])
        if phage_duplicates:
            errors.append(
                f"Duplicate FASTA identifiers in phage.fasta: "
                f"{sorted(phage_duplicates)[:MAX_ERROR_EXAMPLES]}"
            )

    # Which source each row says the entity lives in. Both default to the row's
    # own ``Source_DB``, so every source that owns its entities - which is every
    # source that existed before this column - is unchanged in meaning.
    phage_owners = _entity_owner_column(df, "Phage_Source_DB", source_db)
    host_owners = _entity_owner_column(df, "Host_Source_DB", source_db)
    csv_phage_ids = set(df["Phage_ID"].tolist())
    csv_host_ids = set(df["Host_ID"].tolist())
    own_phage_ids = set(df.loc[phage_owners == source_db, "Phage_ID"].tolist())
    own_host_ids = set(df.loc[host_owners == source_db, "Host_ID"].tolist())
    # Counted, because "how much of this panel has no host genome" is the first
    # thing a reader wants to know about such a source and the hardest thing to
    # see from the CSV.
    unsequenced_mask = host_owners.map(is_unsequenced)
    stats["unsequenced_hosts"] = int(df.loc[unsequenced_mask, "Host_ID"].nunique())

    errors.extend(
        _unresolvable_pointers(
            df, phage_owners, "Phage_ID", "Phage_Source_DB", declared, known_entities,
        )
    )
    errors.extend(
        _unresolvable_pointers(
            df, host_owners, "Host_ID", "Host_Source_DB", declared, known_entities,
        )
    )

    if phage_fasta_missing and not declared.declares_anything:
        # Nothing is declared, so nothing can resolve elsewhere and the file is
        # required as it always was - including for a source with no rows at
        # all, where no pointer exists to infer anything from.
        errors.append("Missing required files: phage.fasta")
    elif phage_fasta_missing and own_phage_ids:
        errors.append(
            "Missing required files: phage.fasta (needed for "
            f"{sorted(own_phage_ids)[:MAX_ERROR_EXAMPLES]}, which no reference "
            "accounts for)"
        )
    missing_phages = sorted(own_phage_ids - phage_ids) if not phage_fasta_missing else []
    if missing_phages:
        errors.append(f"Phage_ID not found in phage.fasta: {missing_phages[:MAX_ERROR_EXAMPLES]}")

    host_dir = source_dir / "hosts"
    local_host_ids: Set[str] = set()
    if host_dir.exists() and host_dir.is_dir():
        missing_hosts = []
        invalid_host_files = []
        for host_id in sorted(own_host_ids):
            host_file = _resolve_host_file(host_dir, host_id)
            if host_file is None:
                missing_hosts.append(host_id)
                continue
            file_host_ids, host_duplicates = parse_fasta_ids(host_file)
            if host_duplicates:
                errors.append(
                    f"Duplicate FASTA identifiers in hosts/{host_file.name}: "
                    f"{sorted(host_duplicates)[:MAX_ERROR_EXAMPLES]}"
                )
            if host_id not in file_host_ids:
                invalid_host_files.append(f"{host_id} -> {host_file.name}")
            else:
                local_host_ids.add(host_id)
        if missing_hosts:
            errors.append(
                "Host_ID missing corresponding FASTA file in hosts/: "
                f"{missing_hosts[:MAX_ERROR_EXAMPLES]}"
            )
        if invalid_host_files:
            errors.append(
                "Host FASTA files in hosts/ do not contain expected Host_ID headers "
                "(expected Host_ID -> file): "
                f"{invalid_host_files[:MAX_ERROR_EXAMPLES]}"
            )
    elif own_host_ids:
        # hosts/ directory absent — only valid if every Host_ID this source owns
        # is "unknown". Hosts that resolve through a reference are not this
        # source's to supply and do not reach here.
        unknown_only = all(hid == "unknown" for hid in own_host_ids)
        if not unknown_only:
            errors.append(
                "Missing required host sequences: provide a hosts/<Host_ID>.fna file for "
                f"each Host_ID, or set Host_Source_DB to '{UNSEQUENCED_SOURCE_DB}' on the rows "
                "whose strain is not deposited anywhere"
            )
        else:
            warnings.append(
                "No hosts/ directory found; all Host_ID values are 'unknown'. "
                "Host sequences will not be available for these phages."
            )

    # Checkable both ways, and the two are not equally serious: a declaration
    # nothing uses is untidy, a pointer nothing declares is a dangling row.
    used_sources = set(phage_owners.tolist()) | set(host_owners.tolist())
    unused = sorted(
        name
        for name in declared.references + declared.public_references
        if name not in used_sources
    )
    if unused:
        warnings.append(
            f"{SOURCE_CONFIG_FILENAME} declares {unused}, which no row points at; "
            "remove the declaration or check Phage_Source_DB / Host_Source_DB"
        )

    # A numeric observation column that is not numeric would reach the database
    # as NULL while still taking part in the identity, so say so rather than
    # losing it quietly.
    for col in NUMERIC_OBSERVATION_COLUMNS + NUMERIC_CONDITION_COLUMNS:
        if col not in df.columns:
            continue
        text = df[col].astype(str).str.strip()
        numeric = pd.to_numeric(text, errors="coerce")
        unparseable = sorted(set(text[(text.str.len() > 0) & numeric.isna()].tolist()))
        if unparseable:
            warnings.append(
                f"metadata.csv column '{col}' has values that are not numbers and will be "
                f"stored empty (they still distinguish the rows they are on): "
                f"{unparseable[:MAX_ERROR_EXAMPLES]}"
            )

    # The same for the columns that do *not* take part in the identity. Here an
    # unparseable value is simply lost, so the wording differs.
    for col in NUMERIC_DESCRIPTIVE_COLUMNS + NUMERIC_MEASUREMENT_COLUMNS:
        if col not in df.columns:
            continue
        text = df[col].astype(str).str.strip()
        numeric = pd.to_numeric(text, errors="coerce")
        unparseable = sorted(set(text[(text.str.len() > 0) & numeric.isna()].tolist()))
        if unparseable:
            hint = (
                " Put a non-numeric outcome such as 'yes'/'no' in Value_Text."
                if col == "Value"
                else ""
            )
            warnings.append(
                f"metadata.csv column '{col}' has values that are not numbers and will be "
                f"stored empty: {unparseable[:MAX_ERROR_EXAMPLES]}.{hint}"
            )

    # A key column populated on some rows and empty on others silently splits one
    # source across two identity spaces, with no error anywhere.
    records = df.to_dict("records")
    # Condition columns are deliberately *not* checked here even though they are
    # key fields. A control row legitimately has no agent and no dose, so an
    # "empty on some rows" warning would fire on every correct dataset that
    # includes its own controls - which is the layout the guide recommends.
    split_fields = partially_populated_key_fields(
        records,
        fields=[col for col in OBSERVATION_COLUMNS if col in df.columns],
    )
    if split_fields:
        warnings.append(
            "metadata.csv sets these columns on some rows and leaves them empty on others, "
            f"which puts those rows in different identity spaces: {split_fields}. "
            "Fill them on every row, or on none - unless the rows genuinely describe "
            "different experiments, as a mean over one subpopulation does beside a mean "
            "over the whole population."
        )

    # Identify every observation. Skipped when a mandatory value is missing: the
    # error is already recorded and the source will not be ingested, and the key
    # cannot be formed without Phage_ID and Source_DB.
    # A dose with no unit cannot be compared with anything, and a unit with no
    # dose says nothing at all. Both are recoverable mistakes a reader of the
    # file would spot, so they are warnings, not errors.
    if "Dose_Value" in df.columns or "Dose_Unit" in df.columns:
        dose_value = (
            df["Dose_Value"].astype(str).str.strip()
            if "Dose_Value" in df.columns
            else pd.Series("", index=df.index)
        )
        dose_unit = (
            df["Dose_Unit"].astype(str).str.strip()
            if "Dose_Unit" in df.columns
            else pd.Series("", index=df.index)
        )
        unitless = df.index[(dose_value.str.len() > 0) & (dose_unit.str.len() == 0)].tolist()
        if unitless:
            warnings.append(
                "metadata.csv gives a Dose_Value with no Dose_Unit at rows "
                f"{[row + 2 for row in unitless[:MAX_ERROR_EXAMPLES]]}; the dose cannot be "
                "normalised or compared. Use Dose_Qualifier for a relative dose such as "
                "'1/2 MIC'."
            )
        doseless = df.index[(dose_unit.str.len() > 0) & (dose_value.str.len() == 0)].tolist()
        if doseless:
            warnings.append(
                "metadata.csv gives a Dose_Unit with no Dose_Value at rows "
                f"{[row + 2 for row in doseless[:MAX_ERROR_EXAMPLES]]}."
            )

    if not errors:
        try:
            df["Interaction_ID"] = [
                compute_interaction_id(
                    row,
                    conditions=(
                        [condition_identity_view(c)]
                        if (c := row_condition(row)) is not None
                        else None
                    ),
                )
                for row in records
            ]
        except InteractionKeyError as exc:
            errors.append(f"metadata.csv row cannot be identified: {exc}")

    if "Interaction_ID" in df.columns:
        # Two rows sharing an identity are the same observation. That is the
        # designed case for measurements - a plaque radius and a cell length
        # come from one assay and both are kept - so it is only reported
        # when the rows disagree about something that can be stored once.
        describing = [
            col for col in DESCRIPTIVE_COLUMNS if col in df.columns
        ]
        if describing:
            conflicting = (
                df.groupby("Interaction_ID")[describing]
                .nunique(dropna=True)
                .max(axis=1)
            )
            conflicts = conflicting.index[conflicting > 1].tolist()
            if conflicts:
                warnings.append(
                    f"{len(conflicts)} interaction(s) have rows that disagree on "
                    f"{describing}, which are stored once per interaction, so one value "
                    "will be kept and the rest dropped. These columns do not distinguish "
                    "an observation; if the rows are different experiments, give them a "
                    "'replicate', 'assay' or 'model_system' value. Example: "
                    f"{conflicts[:MAX_ERROR_EXAMPLES]}"
                )

        measurement_columns = [col for col in MEASUREMENT_COLUMNS if col in df.columns]
        if measurement_columns:
            has_measurement = (
                df[measurement_columns].astype(str).apply(lambda s: s.str.len() > 0).any(axis=1)
            )
        else:
            has_measurement = pd.Series(False, index=df.index)
        # Without a measurement to tell them apart, two rows sharing an identity
        # really are indistinguishable and one is simply lost.
        indistinguishable = int(df.duplicated(subset=["Interaction_ID"])[~has_measurement].sum())
        if indistinguishable:
            warnings.append(
                f"Found {indistinguishable} row(s) indistinguishable from an earlier row "
                "(same phage, host, source, label and conditions, and no measurement to "
                "tell them apart); they will be deduplicated. If they are repeated "
                "measurements, give them a 'replicate' value."
            )

        # A pair tested only under a perturbation never reaches
        # ``phage_host_associations`` (see ``ingest_private_sources_into_db``),
        # so a source submitting treated conditions alone would see no pairs at
        # all. Saying so here is cheaper than the user discovering it later.
        conditioned = pd.Series([row_has_condition(row) for row in records], index=df.index)
        if conditioned.any():
            pairs = df[["Phage_ID", "Host_ID"]].apply(tuple, axis=1)
            orphaned = sorted(set(pairs[conditioned]) - set(pairs[~conditioned]))
            if orphaned:
                warnings.append(
                    f"{len(orphaned)} phage-host pair(s) are recorded only under a condition "
                    "and never without one, so they will not appear in "
                    "phage_host_associations: a pair that clears infection only under a "
                    "perturbation has not been shown to interact on its own. Add the "
                    "untreated control row for each pair if you measured one. Example: "
                    f"{orphaned[:MAX_ERROR_EXAMPLES]}"
                )

    stats["unique_phages"] = int(df["Phage_ID"].nunique())
    stats["unique_hosts"] = int(df["Host_ID"].nunique())
    if "Interaction_ID" in df.columns:
        stats["unique_interactions"] = int(df["Interaction_ID"].nunique())
        # Counted as interactions, not as rows: every condition field is part of
        # the identity, so rows sharing an identity carry one condition between
        # them and that is what reaches the table.
        stats["conditions"] = int(
            df.loc[[row_has_condition(row) for row in records], "Interaction_ID"].nunique()
        )
        stats["measurements"] = (
            int(
                df[[col for col in MEASUREMENT_COLUMNS if col in df.columns]]
                .astype(str)
                .apply(lambda s: s.str.len() > 0)
                .any(axis=1)
                .sum()
            )
            if any(col in df.columns for col in MEASUREMENT_COLUMNS)
            else 0
        )
    extra_columns = [col for col in df.columns if col not in RECOGNIZED_COLUMNS]
    stats["extra_attributes"] = int((df[extra_columns] != "").sum().sum()) if extra_columns else 0

    return PrivateSourceValidation(
        source_dir=source_dir,
        source_db=source_db,
        errors=errors,
        warnings=warnings,
        stats=stats,
        metadata_df=df if include_dataframe else None,
        extra_columns=extra_columns,
        # What a later source may resolve against: the identifiers this one
        # supplies locally, verified against the files rather than taken from
        # the CSV, so a reference cannot resolve to a row with no sequence.
        provides_phages=set(phage_ids) & own_phage_ids,
        provides_hosts=set(local_host_ids),
    )


def _normalize_excluded_source_dirs(excluded_source_dirs: Optional[Iterable[str | Path]]) -> Set[Path]:
    if not excluded_source_dirs:
        return set()
    normalized: Set[Path] = set()
    for excluded in excluded_source_dirs:
        try:
            normalized.add(Path(excluded).expanduser().resolve())
        except OSError:
            continue
    return normalized


def discover_private_sources(
    roots: Iterable[str],
    excluded_source_dirs: Optional[Iterable[str | Path]] = None,
) -> List[Path]:
    discovered: List[Path] = []
    seen: Set[Path] = set()
    excluded_dirs = _normalize_excluded_source_dirs(excluded_source_dirs)
    for root in roots:
        root_path = Path(root).expanduser()
        if not root_path.exists() or not root_path.is_dir():
            continue
        for child in sorted(root_path.iterdir()):
            if not child.is_dir():
                continue
            resolved_child = child.resolve()
            if resolved_child in excluded_dirs:
                continue
            if resolved_child not in seen:
                discovered.append(child)
                seen.add(resolved_child)
    return discovered


def order_private_sources(
    sources: Iterable[str | Path],
) -> Tuple[List[Path], List[str]]:
    """Order sources so that each comes after the ones it resolves against.

    Alphabetical order is not broken today, it is **lucky**: ``lab_hostrange``
    happens to sort before ``lab_pas``, so the obvious naming works by accident,
    while ``aaa_synergy`` referencing ``zzz_hostrange`` would not.

    Ties break alphabetically, so the order is deterministic and not merely
    topological - the same rule as the ``default_order=`` every query carries.

    Returns ``(ordered, errors)``. Every error begins ``"<source_db>: "`` so it
    can be attributed to a source; a cycle produces one message per source
    involved, naming them all.
    """
    paths = [Path(source) for source in sources]
    by_name: Dict[str, Path] = {}
    for path in paths:
        by_name.setdefault(path.name, path)

    errors: List[str] = []
    dependencies: Dict[str, Set[str]] = {}
    for path in paths:
        declared = read_source_references(path)
        errors.extend(f"{path.name}: {message}" for message in declared.errors)
        wanted: Set[str] = set()
        for name in declared.references:
            if name not in by_name:
                errors.append(
                    f"{path.name}: declares a reference to '{name}', which is not "
                    "present among the private sources being read; add that "
                    f"directory to the private root or remove it from "
                    f"{SOURCE_CONFIG_FILENAME}"
                )
                continue
            wanted.add(name)
        dependencies[path.name] = wanted

    remaining = {name: set(deps) for name, deps in dependencies.items()}
    ordered: List[Path] = []
    while remaining:
        ready = sorted(name for name, deps in remaining.items() if not deps)
        if not ready:
            cycle = sorted(remaining)
            for name in cycle:
                errors.append(
                    f"{name}: reference cycle among private sources "
                    f"({', '.join(cycle)}); a source cannot resolve against one "
                    "that resolves against it"
                )
            # Still return them, in a deterministic order, so the caller can
            # report every source rather than losing the ones in the cycle.
            ordered.extend(by_name[name] for name in cycle)
            break
        for name in ready:
            ordered.append(by_name[name])
            del remaining[name]
        for deps in remaining.values():
            deps.difference_update(ready)
    return ordered, errors


def validate_private_sources(
    source_dirs: Iterable[str | Path],
    include_dataframe: bool = False,
) -> List[PrivateSourceValidation]:
    """Validate a set of sources together, resolving references between them.

    Two phases, which is what a reference costs: order by dependency, then
    validate each source knowing what the ones before it provide. A referencing
    source cannot be judged on its own, which is why
    :func:`validate_private_source` refuses to try.

    Results come back in dependency order, not in the order they were given.
    """
    ordered, order_errors = order_private_sources(source_dirs)
    known: Dict[str, Dict[str, Set[str]]] = {}
    results: List[PrivateSourceValidation] = []
    for path in ordered:
        result = validate_private_source(
            path, include_dataframe=include_dataframe, known_entities=known
        )
        known[result.source_db] = {
            "phages": result.provides_phages,
            "hosts": result.provides_hosts,
        }
        results.append(result)

    by_name = {result.source_db: result for result in results}
    for message in order_errors:
        name, _, detail = message.partition(": ")
        target = by_name.get(name)
        if target is not None:
            target.errors.append(detail or message)
        else:  # pragma: no cover - every message names a source that was read
            for result in results:
                result.errors.append(message)
    return results


def validate_private_roots(
    roots: Iterable[str],
    include_dataframe: bool = False,
    excluded_source_dirs: Optional[Iterable[str | Path]] = None,
) -> Dict:
    sources = discover_private_sources(roots, excluded_source_dirs=excluded_source_dirs)
    duplicate_names = {}
    for src in sources:
        duplicate_names[src.name] = duplicate_names.get(src.name, 0) + 1

    validations = validate_private_sources(sources, include_dataframe=include_dataframe)
    for result in validations:
        if duplicate_names.get(result.source_dir.name, 0) > 1:
            result.errors.append(
                f"Duplicate source directory name '{result.source_dir.name}' across roots is not allowed"
            )

    return {
        "roots": [str(Path(r).expanduser()) for r in roots],
        "sources_found": len(sources),
        "sources_valid": sum(1 for v in validations if v.is_valid),
        "sources_invalid": sum(1 for v in validations if not v.is_valid),
        "sources": validations,
    }


def _source_fingerprint(source_dir: Path) -> str:
    hasher = hashlib.sha256()
    for file_name in ("metadata.csv", "phage.fasta"):
        path = source_dir / file_name
        if not path.exists():
            continue
        hasher.update(file_name.encode("utf-8"))
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
    hosts_dir = source_dir / "hosts"
    if hosts_dir.is_dir():
        for host_file in sorted(hosts_dir.iterdir()):
            if host_file.is_file():
                hasher.update(host_file.name.encode("utf-8"))
                with host_file.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        hasher.update(chunk)
    return hasher.hexdigest()


def build_private_manifest(
    roots: Iterable[str],
    excluded_source_dirs: Optional[Iterable[str | Path]] = None,
) -> Dict:
    summary = validate_private_roots(
        roots,
        include_dataframe=False,
        excluded_source_dirs=excluded_source_dirs,
    )
    # ``_source_fingerprint`` hashes one directory, so changing a referenced
    # source would leave its referrer reported fresh while its resolved rows are
    # stale. Fold each referenced source's fingerprint into the referrer's.
    # ``summary["sources"]`` is in dependency order, so a reference is always
    # folded before the source that needs it; the ``.get`` fallback covers a
    # cycle, which is reported as an error anyway.
    own_fingerprints: Dict[str, str] = {}
    folded_fingerprints: Dict[str, str] = {}
    manifest_sources = []
    for src in summary["sources"]:
        own = _source_fingerprint(src.source_dir)
        own_fingerprints[src.source_db] = own
        declared = read_source_references(src.source_dir)
        if declared.references:
            hasher = hashlib.sha256()
            hasher.update(own.encode("utf-8"))
            for name in declared.references:
                hasher.update(name.encode("utf-8"))
                hasher.update(
                    folded_fingerprints.get(name, own_fingerprints.get(name, "")).encode("utf-8")
                )
            fingerprint = hasher.hexdigest()
        else:
            fingerprint = own
        folded_fingerprints[src.source_db] = fingerprint
        manifest_sources.append(
            {
                "source_db": src.source_db,
                "source_dir": str(src.source_dir),
                "is_valid": src.is_valid,
                "errors": src.errors,
                "warnings": src.warnings,
                "stats": src.stats,
                "fingerprint": fingerprint,
                "references": declared.references,
                "public_references": declared.public_references,
            }
        )

    return {
        "roots": summary["roots"],
        "sources_found": summary["sources_found"],
        "sources_valid": summary["sources_valid"],
        "sources_invalid": summary["sources_invalid"],
        "sources": manifest_sources,
    }


def write_private_manifest(manifest: Dict, output_path: Path) -> None:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")


def _ensure_duplicate_columns(conn: "duckdb.DuckDBPyConnection") -> None:
    """Add duplicate detection columns to fact_phages if they don't exist."""
    try:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(fact_phages)").fetchall()
        }
        cols_to_add = []
        if "is_duplicate_of_public" not in columns:
            cols_to_add.append(("is_duplicate_of_public", "BOOLEAN DEFAULT FALSE"))
        if "duplicate_public_id" not in columns:
            cols_to_add.append(("duplicate_public_id", "VARCHAR"))
        if "duplicate_pident" not in columns:
            cols_to_add.append(("duplicate_pident", "DOUBLE"))
        if "duplicate_qcovs" not in columns:
            cols_to_add.append(("duplicate_qcovs", "DOUBLE"))

        for col_name, col_type in cols_to_add:
            conn.execute(f"ALTER TABLE fact_phages ADD COLUMN {col_name} {col_type}")
    except Exception:
        # Columns may already exist or table not yet created - non-critical
        pass


def _ensure_interaction_columns(conn: "duckdb.DuckDBPyConnection") -> None:
    """Add the identity and observation columns to an existing database.

    A database built before 0.10.0 has the six original ``private_interactions``
    columns and no identity. The columns are added rather than the table
    rebuilt, so an existing build keeps its rows and a reader on an older
    ``pbi`` keeps working: every consumer names the columns it selects.

    ⚠️ ``ALTER TABLE ... ADD COLUMN`` appends, so a migrated table's column
    order differs from a freshly created one's. That is exactly why every insert
    below is ``BY NAME``. Unlike :func:`_ensure_duplicate_columns` this does not
    swallow failures: the table is created immediately above, so the only way an
    ``ALTER`` can fail here is a genuine problem, and continuing would write
    rows with no identity at all.
    """
    specs = {
        "private_interactions": [
            ("Interaction_ID", "VARCHAR"),
            ("Phage_Source_DB", "VARCHAR"),
            ("Host_Source_DB", "VARCHAR"),
            ("assay", "VARCHAR"),
            ("model_system", "VARCHAR"),
            ("host_state", "VARCHAR"),
            ("replicate", "VARCHAR"),
            ("MOI", "DOUBLE"),
            ("Timepoint_h", "DOUBLE"),
            ("effect", "VARCHAR"),
            ("Phage_Titre_PFU_mL", "DOUBLE"),
            ("Cocktail_ID", "VARCHAR"),
            # Derived, and stored rather than recomputed: every view refresh
            # would otherwise need an EXISTS subquery against the conditions
            # table, and "is this a plain phage-host interaction?" is the
            # commonest question asked of the table.
            ("has_condition", "BOOLEAN"),
            # Promoted from the association table so that a reader of one
            # interaction can see whether it asserts an interaction without
            # re-deriving the label vocabulary.
            ("asserts_interaction", "BOOLEAN"),
        ],
        "private_entity_attributes": [
            ("attribute_value_num", "DOUBLE"),
        ],
    }
    for table, columns in specs.items():
        existing = {
            row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for name, sql_type in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")


#: Columns of ``dim_compound``, in order, with their SQL types.
#:
#: ``Compound_Class`` and ``Mechanism_Group`` exist and stay empty on purpose:
#: chemical databases disagree about class membership, so a class taken from one
#: source would be an assertion rather than a fact. ``Class_Source`` records who
#: said so when a user does fill them.
COMPOUND_COLUMNS: List[Tuple[str, str]] = [
    ("Compound_Key", "VARCHAR"),
    ("Key_Type", "VARCHAR"),
    ("Name", "VARCHAR"),
    ("InChIKey", "VARCHAR"),
    ("InChI", "VARCHAR"),
    ("SMILES", "VARCHAR"),
    ("Molecular_Weight", "DOUBLE"),
    ("PubChem_CID", "VARCHAR"),
    ("DrugBank_ID", "VARCHAR"),
    ("ChEBI_ID", "VARCHAR"),
    ("ATC_Code", "VARCHAR"),
    ("CAS_Number", "VARCHAR"),
    ("ChEMBL_ID", "VARCHAR"),
    ("UNII", "VARCHAR"),
    ("Compound_Class", "VARCHAR"),
    ("Mechanism_Group", "VARCHAR"),
    ("Class_Source", "VARCHAR"),
    ("First_Seen_Source_DB", "VARCHAR"),
]

#: Where the vendored seed table lives, relative to the repository root.
#:
#: Resolved by walking up from this file, which works in a checkout and in the
#: containers (both copy ``workflow/``). An installed wheel ships no ``workflow``
#: directory, so the seed is simply absent there - which is why it is loaded as a
#: convenience and never as a requirement.
COMPOUND_SEED_RELATIVE = Path("workflow") / "resources" / "compounds" / "compound_seed.tsv"


def default_compound_seed_path() -> Optional[Path]:
    """Return the vendored seed table, or None when it is not on disk."""
    candidate = Path(__file__).resolve().parents[2] / COMPOUND_SEED_RELATIVE
    return candidate if candidate.exists() else None


def ensure_compound_dimension(
    conn: "duckdb.DuckDBPyConnection",
    seed_path: Path | str | None = None,
) -> Dict[str, int]:
    """Create ``dim_compound`` and load the seed rows it does not already hold.

    A compound is **shared, not private**: ciprofloxacin is ciprofloxacin, and
    what a laboratory measured with it is the confidential part. So this table
    carries no ``source_type``; the provenance of a measurement sits on the rows
    that link a compound to an interaction. The corollary is worth stating
    because it is easy to assume otherwise: ``dim_compound`` is the one table in
    the private layer that a user can hand to a colleague, since it contains no
    measurements.

    Seed rows are inserted only for keys the table does not already have, and no
    existing row is ever updated from the seed. A user who corrected a compound
    by hand keeps their correction; a later re-run does not quietly restore
    PubChem's version of it.

    Args:
        conn: Open DuckDB connection.
        seed_path: The seed table to load. Defaults to the vendored one, and
            loading is skipped when it is absent.

    Returns:
        ``{"seeded": n, "existing": n}`` - rows inserted, and rows already
        present that were therefore left alone.
    """
    columns_sql = ",\n            ".join(f"{name} {sql_type}" for name, sql_type in COMPOUND_COLUMNS)
    conn.execute(f"CREATE TABLE IF NOT EXISTS dim_compound (\n            {columns_sql}\n        )")

    path = Path(seed_path) if seed_path is not None else default_compound_seed_path()
    if path is None or not Path(path).exists():
        logger.info("   No compound seed table found; compounds will be created as datasets use them")
        return {"seeded": 0, "existing": 0}

    seed = pd.read_csv(path, sep="\t", dtype=str, keep_default_na=False)
    if seed.empty:
        return {"seeded": 0, "existing": 0}

    known = {
        row[0]
        for row in conn.execute("SELECT Compound_Key FROM dim_compound").fetchall()
    }
    fresh = seed[~seed["Compound_Key"].isin(known)].copy()
    existing = len(seed) - len(fresh)
    if fresh.empty:
        return {"seeded": 0, "existing": existing}

    for name, sql_type in COMPOUND_COLUMNS:
        if name not in fresh.columns:
            fresh[name] = pd.NA
        elif sql_type == "DOUBLE":
            fresh[name] = pd.to_numeric(fresh[name], errors="coerce")
        else:
            text = fresh[name].astype("string").str.strip()
            fresh[name] = text.where(text.str.len() > 0, pd.NA)
    # Columns the seed carries for provenance but the table does not model
    # (Retrieved_At, Query_Name) are dropped here: the README beside the TSV is
    # where the retrieval date belongs, and duplicating it per row would imply
    # the table is a snapshot when it is a working dimension users add to.
    fresh = fresh[[name for name, _ in COMPOUND_COLUMNS]]
    conn.register("compound_seed_df", fresh)
    conn.execute("INSERT INTO dim_compound BY NAME SELECT * FROM compound_seed_df")
    conn.unregister("compound_seed_df")
    logger.info("   Seeded %s compound(s) from %s", f"{len(fresh):,}", Path(path).name)
    return {"seeded": int(len(fresh)), "existing": int(existing)}


def resolve_compound(
    conn: "duckdb.DuckDBPyConnection",
    name: Any = None,
    inchikey: Any = None,
    source_db: Optional[str] = None,
    **fields: Any,
) -> str:
    """Return the ``Compound_Key`` for a compound, creating the row if needed.

    An unknown compound is created rather than rejected: a laboratory's data
    must not be refused because its antibiotic is not in a table we shipped.
    What differs is the key - a compound with an InChIKey joins across
    laboratories, one identified by name alone joins only with rows that spelled
    the name the same way, and :func:`pbi.compounds.joins_across_sources` answers
    which a given key is.

    An existing row is **enriched, never overwritten**: a field is filled only
    where the stored value is empty. So a dataset supplying a SMILES string adds
    it to a name-keyed row, and a dataset supplying a different name for a
    compound already keyed by InChIKey does not rename it.

    Args:
        conn: Open DuckDB connection, with ``dim_compound`` created.
        name: The compound's name as the source writes it.
        inchikey: An InChIKey, when the source supplies one.
        source_db: The source that first mentioned this compound, recorded only
            when the row is created.
        **fields: Any other ``dim_compound`` column, e.g. ``SMILES=...``.

    Returns:
        The ``Compound_Key``.

    Raises:
        pbi.compounds.CompoundKeyError: when neither a usable InChIKey nor a
            name is available.
    """
    known_columns = {column for column, _ in COMPOUND_COLUMNS}
    unknown = set(fields) - known_columns
    if unknown:
        raise ValueError(f"not dim_compound columns: {sorted(unknown)}")

    # A name already in the table resolves to that row's key, which is the
    # whole reason the seed ships. Without this a laboratory writing
    # "ciprofloxacin" would be given `name:ciprofloxacin` while the seed held
    # its InChIKey two rows away, and two laboratories doing the same would not
    # join - so the seed would be decoration.
    #
    # Matched on the slug rather than on the literal name, so "Ciprofloxacin"
    # and "ciprofloxacin " are the same compound. Only ever used when the caller
    # supplies no InChIKey of its own: an explicit key always wins.
    slug = slugify_compound_name(name)
    if not is_inchikey(inchikey) and slug:
        # One query, matched in Python: the slug is defined by
        # ``slugify_compound_name`` and reimplementing it in SQL would be a
        # second definition to keep in step.
        candidates = conn.execute(
            """
            SELECT Compound_Key, Name FROM dim_compound
            WHERE Name IS NOT NULL AND Key_Type = 'inchikey'
            """
        ).fetchall()
        for candidate_key, candidate_name in candidates:
            if slugify_compound_name(candidate_name) == slug:
                inchikey = candidate_key
                break

    key, key_type = compound_key(name=name, inchikey=inchikey)

    supplied: Dict[str, Any] = {
        "Name": name,
        "InChIKey": inchikey if key_type == "inchikey" else None,
        **{column: value for column, value in fields.items()},
    }
    supplied = {
        column: value
        for column, value in supplied.items()
        if value is not None and str(value).strip() != ""
    }

    row = conn.execute(
        "SELECT * FROM dim_compound WHERE Compound_Key = ?", [key]
    ).fetchone()
    if row is None:
        values = {"Compound_Key": key, "Key_Type": key_type, **supplied}
        if source_db:
            values["First_Seen_Source_DB"] = source_db
        placeholders = ", ".join(["?"] * len(values))
        conn.execute(
            f"INSERT INTO dim_compound ({', '.join(values)}) VALUES ({placeholders})",
            list(values.values()),
        )
        return key

    stored = dict(zip([column for column, _ in COMPOUND_COLUMNS], row))
    to_fill = {
        column: value
        for column, value in supplied.items()
        if stored.get(column) is None or str(stored.get(column)).strip() == ""
    }
    if to_fill:
        assignments = ", ".join(f"{column} = ?" for column in to_fill)
        conn.execute(
            f"UPDATE dim_compound SET {assignments} WHERE Compound_Key = ?",
            list(to_fill.values()) + [key],
        )
    return key


def ensure_private_tables(
    conn: duckdb.DuckDBPyConnection,
    compound_seed_path: Path | str | None = None,
) -> Dict:
    """Create the private-data tables, whether or not any private data exist.

    Called by :func:`ingest_private_sources_into_db`, and **also called
    unconditionally by the pipeline**, which matters for one reason that is
    easy to miss: the pipeline only ingests when it finds a valid private
    source, so without this a build with no private data would have none of
    these tables at all. A reader could then not tell "this build records no
    conditions" from "this build cannot record conditions" - and the REST API
    answers 400 for the second, so it would have blamed the build's *version*
    for the absence of private data.

    Returns the compound-seed statistics, since seeding the dimension is part
    of making the tables usable.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS private_entity_attributes (
            Source_DB VARCHAR,
            source_type VARCHAR,
            entity_type VARCHAR,
            entity_id VARCHAR,
            attribute_key VARCHAR,
            attribute_value VARCHAR,
            value_type VARCHAR,
            attribute_value_num DOUBLE
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS private_interactions (
            Interaction_ID VARCHAR,
            Phage_ID VARCHAR,
            Host_ID VARCHAR,
            Host_name VARCHAR,
            interaction VARCHAR,
            Source_DB VARCHAR,
            source_type VARCHAR,
            Phage_Source_DB VARCHAR,
            Host_Source_DB VARCHAR,
            assay VARCHAR,
            model_system VARCHAR,
            host_state VARCHAR,
            replicate VARCHAR,
            MOI DOUBLE,
            Timepoint_h DOUBLE,
            effect VARCHAR,
            Phage_Titre_PFU_mL DOUBLE,
            Cocktail_ID VARCHAR,
            has_condition BOOLEAN,
            asserts_interaction BOOLEAN
        )
        """
    )
    conn.execute(
        """
        -- The perturbation applied to the bacterium. Not compound-only: a
        -- genetic or physical perturbation is a condition too, which is why the
        -- table is named for conditions rather than for compounds.
        CREATE TABLE IF NOT EXISTS private_interaction_conditions (
            Interaction_ID VARCHAR,
            Condition_Type VARCHAR,
            Agent VARCHAR,
            Compound_Key VARCHAR,
            Target VARCHAR,
            Dose_Value DOUBLE,
            Dose_Unit VARCHAR,
            Dose_mg_L DOUBLE,
            Dose_Qualifier VARCHAR,
            Role VARCHAR,
            Source_DB VARCHAR,
            source_type VARCHAR
        )
        """
    )
    conn.execute(
        """
        -- The readout, long rather than wide: a new metric is a new row, and
        -- one table holds a summary (N = 414 plaques) beside the raw
        -- per-observation rows behind it.
        CREATE TABLE IF NOT EXISTS private_interaction_measurements (
            Interaction_ID VARCHAR,
            Metric VARCHAR,
            Metric_Definition VARCHAR,
            Value DOUBLE,
            Value_Text VARCHAR,
            Unit VARCHAR,
            Dispersion DOUBLE,
            Dispersion_Type VARCHAR,
            N INTEGER,
            Observation_Index VARCHAR,
            Applies_To VARCHAR,
            Call VARCHAR,
            Threshold_Synergy DOUBLE,
            Threshold_Antagonism DOUBLE,
            Readout VARCHAR,
            Source_DB VARCHAR,
            source_type VARCHAR
        )
        """
    )
    _ensure_interaction_columns(conn)
    # Created even when no source mentions a compound, so that a query or an
    # endpoint can join it without first asking whether it exists.
    compound_stats = ensure_compound_dimension(conn, compound_seed_path)
    return compound_stats


def _unresolved_public_entities(
    conn: "duckdb.DuckDBPyConnection",
    validation: PrivateSourceValidation,
    declared: SourceReferences,
) -> List[str]:
    """Declared public pointers whose entity is not in this build.

    Allowing a private observation on a public genome is deliberate, and
    "deliberate" has to include checking it: validation runs while the manifest
    is built, before the database exists, so this is the only place the pointer
    can be followed. The *sequence* is public and the *measurement* is ours,
    which is why the observation stays ``source_type = 'private'`` either way.
    """
    if not declared.public_references or validation.metadata_df is None:
        return []
    frame = validation.metadata_df
    messages: List[str] = []
    tables = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
    for id_column, owner_column, table, kind in (
        ("Phage_ID", "Phage_Source_DB", "fact_phages", "phage"),
        ("Host_ID", "Host_Source_DB", "dim_hosts", "host"),
    ):
        owners = _entity_owner_column(frame, owner_column, validation.source_db)
        wanted = {
            (owner, identifier)
            for owner, identifier in zip(owners.tolist(), frame[id_column].astype(str).tolist())
            if owner in declared.public_references
        }
        if not wanted:
            continue
        if table not in tables:
            # ``dim_hosts`` is created further down this same function on a
            # first build, so its absence is not a dangling pointer.
            logger.warning(
                "   %s references public %ss but this build has no %s yet; "
                "the pointers are not checked",
                validation.source_db, kind, table,
            )
            continue
        if table == "fact_phages":
            present = {
                (row[1], row[0])
                for row in conn.execute(
                    "SELECT Phage_ID, Source_DB FROM fact_phages WHERE source_type = 'public'"
                ).fetchall()
            }
        else:
            # ``dim_hosts`` is keyed on Host_ID alone, as it is for public
            # hosts, so the owner is not stored and only the identifier can be
            # checked.
            known_hosts = {
                row[0]
                for row in conn.execute(
                    "SELECT Host_ID FROM dim_hosts WHERE source_type = 'public'"
                ).fetchall()
            }
            present = {(owner, host_id) for owner, host_id in wanted if host_id in known_hosts}
        missing = sorted(wanted - present)
        if missing:
            messages.append(
                f"{owner_column} points at a public source, but this build has no such "
                f"{kind}: {[f'{owner}:{identifier}' for owner, identifier in missing][:MAX_ERROR_EXAMPLES]}. "
                "Either the identifier is wrong, or the build does not include that source"
            )
    return messages


def ingest_private_sources_into_db(
    conn: duckdb.DuckDBPyConnection,
    source_dirs: Iterable[str],
    blast_db_dir: Path | str | None = None,
    private_phage_mapping_path: Path | str | None = None,
    pident_threshold: float = 99.0,
    qcovs_threshold: float = 90.0,
    compound_seed_path: Path | str | None = None,
) -> Dict:
    ingested = []
    skipped = []
    # Deletions this run declined to make, each because a present source still
    # resolves against the source that was removed.
    refused: List[str] = []
    # The table name is interpolated into the DELETE, so it is checked against a
    # fixed set rather than trusted. Kept in step with PRIVATE_SOURCE_TABLES.
    allowed_source_tables = set(PRIVATE_SOURCE_TABLES)

    def _delete_private_rows_for_sources(table_name: str, source_dbs: List[str]) -> None:
        if table_name not in allowed_source_tables:
            raise ValueError(f"Unsupported table for private-source cleanup: {table_name}")
        if not source_dbs:
            return
        placeholders = ", ".join(["?"] * len(source_dbs))
        conn.execute(
            f"""
            DELETE FROM {table_name}
            WHERE source_type = 'private'
              AND Source_DB IN ({placeholders})
            """,
            source_dbs,
        )

    compound_stats = ensure_private_tables(conn, compound_seed_path)
    conn.execute("DROP TABLE IF EXISTS private_phage_host_associations")
    conn.execute(
        """
        -- Materialized helper table used by create_duckdb views and downstream
        -- joins that need source-aware private phage-host links.
        CREATE TABLE private_phage_host_associations (
            Phage_ID VARCHAR,
            Host_ID VARCHAR,
            Source_DB VARCHAR,
            -- Where the phage lives, which ``Source_DB`` only answered while
            -- entities and observations shared a source. ``Source_DB`` is *who
            -- observed*; this is what completes the composite key
            -- ``(Phage_ID, Source_DB)`` for the phage itself, and it is what a
            -- join to ``fact_phages`` has to use. Equal to ``Source_DB`` in
            -- every row written before references existed.
            Phage_Source_DB VARCHAR,
            source_type VARCHAR,
            interaction VARCHAR,
            asserts_interaction BOOLEAN
        )
        """
    )

    validations: List[PrivateSourceValidation] = []
    # Host_ID -> (length, gc_percent), measured from the assemblies as they are
    # ingested; dim_hosts is keyed on Host_ID alone, as it is for public hosts.
    host_measurements: Dict[str, Tuple[int, float, int]] = {}
    # Validated together and in dependency order, so a source that resolves
    # against another is read after it and can be checked against what it
    # actually provides.
    source_dirs = list(source_dirs)
    declared_by_source: Dict[str, SourceReferences] = {}
    for validation in validate_private_sources(source_dirs, include_dataframe=True):
        declared_by_source[validation.source_db] = read_source_references(validation.source_dir)
        dangling = (
            _unresolved_public_entities(conn, validation, declared_by_source[validation.source_db])
            if validation.is_valid
            else []
        )
        if not validation.is_valid or validation.metadata_df is None or dangling:
            skipped.append(
                {
                    "source_db": validation.source_db,
                    "source_dir": str(validation.source_dir),
                    "errors": validation.errors + dangling,
                }
            )
            continue
        validations.append(validation)

    conn.execute("BEGIN TRANSACTION")
    current_source_dbs = sorted({validation.source_db for validation in validations})
    for table in PRIVATE_SOURCE_TABLES:
        _delete_private_rows_for_sources(table, current_source_dbs)

    # Ensure duplicate detection columns exist on fact_phages
    _ensure_duplicate_columns(conn)

    existing_private_sources = {
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT Source_DB FROM fact_phages WHERE source_type = 'private'"
        ).fetchall()
        if row[0]
    }
    stale_source_dbs = sorted(existing_private_sources - set(current_source_dbs))
    # Removing a source that another one still resolves against would leave the
    # referrer's interactions pointing at nothing, silently. Refuse, and say
    # which source is holding it.
    for stale in list(stale_source_dbs):
        referrers = sorted(
            source_db
            for source_db, declared in declared_by_source.items()
            if stale in declared.references
        )
        if not referrers:
            continue
        stale_source_dbs.remove(stale)
        refused.append(
            f"Refusing to remove '{stale}' from the database: {referrers} still "
            f"declare it in {SOURCE_CONFIG_FILENAME}, and their interactions resolve "
            "against its phages and hosts. Remove the referring source first, or "
            "put the directory back in the private root"
        )
    for message in refused:
        logger.warning("   %s", message)
    for table in PRIVATE_SOURCE_TABLES:
        _delete_private_rows_for_sources(table, stale_source_dbs)

    for validation in validations:
        # Deduplicate on the identity, not on the pair. Two rows for one pair
        # that differ in their label, assay, model system or timepoint are two
        # observations and both are kept; two rows a reader could not tell apart
        # are one. For a five-column source the identity is a function of the
        # pair, the source and the label, so this is the previous behaviour plus
        # the label - which the association table's own comment already assumed.
        # Every row, before deduplication. Measurements are not part of the
        # identity, so two rows sharing an identity are two measurements of one
        # interaction - a plaque radius and a cell length come from one
        # assay - and both must reach the measurements table. Deduplicating
        # first would keep one and silently lose the other.
        all_rows = validation.metadata_df.copy()
        all_rows["source_type"] = "private"
        df = all_rows.drop_duplicates(subset=["Interaction_ID"]).copy()

        # Only the phages this source *owns* get a ``fact_phages`` row. A source
        # that resolves against another must not create a second copy of its
        # phage under its own name: that is C1's composite key in reverse, and
        # it would give one genome two identities.
        owned_phage_rows = df[
            _entity_owner_column(df, "Phage_Source_DB", validation.source_db)
            == validation.source_db
        ]
        private_phages = (
            owned_phage_rows[
                ["Phage_ID", "Source_DB", "Host_name", "interaction", "source_type"]
            ]
            .drop_duplicates(subset=["Phage_ID", "Source_DB"])
            .rename(columns={"Host_name": "Host", "interaction": "Lifestyle"})
        )
        # Measure the sequences this source ships. Without this, Length and
        # GC_content stay NULL and the negative generators — whose candidate
        # pool is "every phage with a length and a GC value" — cannot see a
        # single private phage, so a user who supplies their own data silently
        # gets public-only negatives.
        phage_fasta = _required_files(validation.source_dir)["phage.fasta"]
        # A referencing source ships none, which validation has already accepted
        # because every one of its Phage_IDs resolves elsewhere.
        phage_stats = (
            measure_fasta(phage_fasta, per_record=True) if phage_fasta.exists() else {}
        )
        private_phages["Length"] = private_phages["Phage_ID"].map(
            lambda pid: phage_stats.get(pid, (pd.NA, pd.NA, 0))[0]
        )
        private_phages["GC_content"] = private_phages["Phage_ID"].map(
            lambda pid: phage_stats.get(pid, (pd.NA, pd.NA, 0))[1]
        )
        unmeasured = int(private_phages["Length"].isna().sum())
        if unmeasured:
            logger.warning(
                "   %s of %s private phages in %s have no measurable sequence; "
                "their Length and GC_content stay empty",
                f"{unmeasured:,}", f"{len(private_phages):,}", validation.source_db,
            )
        private_phages["Taxonomy"] = pd.NA
        private_phages["Completeness"] = pd.NA
        private_phages["Cluster"] = pd.NA
        private_phages["Subcluster"] = pd.NA
        private_phages["is_duplicate_of_public"] = False
        private_phages["duplicate_public_id"] = pd.NA
        private_phages["duplicate_pident"] = pd.NA
        private_phages["duplicate_qcovs"] = pd.NA
        private_phages = private_phages[
            [
                "Phage_ID",
                "Source_DB",
                "Length",
                "GC_content",
                "Taxonomy",
                "Completeness",
                "Host",
                "Lifestyle",
                "Cluster",
                "Subcluster",
                "source_type",
                "is_duplicate_of_public",
                "duplicate_public_id",
                "duplicate_pident",
                "duplicate_qcovs",
            ]
        ]
        conn.register("private_phages_df", private_phages)
        conn.execute(
            """
            INSERT INTO fact_phages BY NAME
            SELECT * FROM private_phages_df
            """
        )

        private_interactions = df[
            [
                "Interaction_ID",
                "Phage_ID",
                "Host_ID",
                "Host_name",
                "interaction",
                "Source_DB",
                "source_type",
            ]
        ].copy()
        # The entity sources default to the observation's own source, which is
        # what every source that owns its phages and hosts writes.
        for column in ("Phage_Source_DB", "Host_Source_DB"):
            supplied = df[column] if column in df.columns else pd.Series("", index=df.index)
            supplied = supplied.astype("string").str.strip()
            private_interactions[column] = supplied.where(
                supplied.str.len() > 0, df["Source_DB"].astype("string")
            )
        for column in OBSERVATION_COLUMNS:
            if column in df.columns:
                value = df[column].astype("string").str.strip()
                if column in NUMERIC_OBSERVATION_COLUMNS:
                    private_interactions[column] = pd.to_numeric(value, errors="coerce")
                else:
                    private_interactions[column] = value.where(value.str.len() > 0, pd.NA)
            else:
                private_interactions[column] = (
                    pd.Series(pd.NA, index=df.index, dtype="Float64")
                    if column in NUMERIC_OBSERVATION_COLUMNS
                    else pd.Series(pd.NA, index=df.index, dtype="string")
                )
        for column in DESCRIPTIVE_COLUMNS:
            private_interactions[column] = _column_or_null(
                df, column, numeric=column in NUMERIC_DESCRIPTIVE_COLUMNS
            )
        # Both derived in Python rather than in SQL so they cannot drift from
        # the functions that define them.
        private_interactions["has_condition"] = [
            row_has_condition(row) for row in df.to_dict("records")
        ]
        private_interactions["asserts_interaction"] = [
            not is_non_interaction_label(label) for label in df["interaction"]
        ]
        conn.register("private_interactions_df", private_interactions)
        # BY NAME, not positional: a migrated table has these columns in a
        # different order from a freshly created one, and a positional insert
        # would write Phage_ID into Interaction_ID and shift every field along
        # without erroring.
        conn.execute(
            """
            INSERT INTO private_interactions BY NAME
            SELECT * FROM private_interactions_df
            """
        )
        conn.unregister("private_interactions_df")

        # --- conditions -------------------------------------------------
        # One row per condition-bearing interaction. Built from the
        # deduplicated frame on purpose: every condition field is part of the
        # identity, so rows sharing an identity carry the same condition by
        # construction and a second row would be a duplicate, not a second
        # condition. (Several conditions on one interaction - a two-antibiotic
        # test - need the ``conditions.csv`` layout the guide describes as the
        # next step, which this table is already shaped for.)
        conditioned = df[[row_has_condition(row) for row in df.to_dict("records")]]
        if not conditioned.empty:
            conditions = pd.DataFrame(index=conditioned.index)
            conditions["Interaction_ID"] = conditioned["Interaction_ID"]
            for column in CONDITION_COLUMNS:
                conditions[column] = _column_or_null(
                    conditioned, column, numeric=column in NUMERIC_CONDITION_COLUMNS
                )
            # Resolve each named agent to a compound, so a dose can be
            # normalised through its molecular weight and so two laboratories
            # that spelled the same antibiotic differently still join. An agent
            # that resolves is what makes the condition a compound condition;
            # the type is never guessed from the name alone.
            resolved_keys: List[Any] = []
            resolved_types: List[Any] = []
            resolved_doses: List[Any] = []
            for _, row in conditions.iterrows():
                agent = _text(row.get("Agent"))
                supplied_key = _text(row.get("Compound_Key"))
                declared_type = _text(row.get("Condition_Type")).lower()
                key: Optional[str] = None
                weight: Optional[float] = None
                if supplied_key or agent:
                    try:
                        key = resolve_compound(
                            conn,
                            name=agent or None,
                            inchikey=supplied_key if is_inchikey(supplied_key) else None,
                            source_db=validation.source_db,
                        )
                    except CompoundKeyError:
                        # Neither a usable InChIKey nor a name: the agent is
                        # recorded verbatim and simply does not resolve to a
                        # molecule. A genetic or physical condition is the
                        # normal reason, and refusing the row would refuse a
                        # whole class of real experiments.
                        key = supplied_key or None
                    if key is not None:
                        found = conn.execute(
                            "SELECT Molecular_Weight FROM dim_compound WHERE Compound_Key = ?",
                            [key],
                        ).fetchone()
                        weight = found[0] if found else None
                resolved_keys.append(key)
                # The type is declared where the file declares it, inferred only
                # from structure that is already there: a resolved molecule
                # makes it a compound condition, a named gene target makes it
                # genetic. It is never guessed from the agent's name.
                resolved_types.append(
                    declared_type
                    or (
                        "compound"
                        if key
                        else ("genetic" if _text(row.get("Target")) else None)
                    )
                )
                resolved_doses.append(
                    normalise_dose(
                        row.get("Dose_Value"),
                        _text(row.get("Dose_Unit")) or None,
                        molecular_weight=weight,
                    )
                )
            conditions["Compound_Key"] = pd.Series(resolved_keys, index=conditions.index, dtype="string")
            conditions["Condition_Type"] = pd.Series(resolved_types, index=conditions.index, dtype="string")
            conditions["Dose_mg_L"] = pd.Series(resolved_doses, index=conditions.index, dtype="Float64")
            conditions["Source_DB"] = validation.source_db
            conditions["source_type"] = "private"
            conn.register("private_conditions_df", conditions)
            conn.execute(
                """
                INSERT INTO private_interaction_conditions BY NAME
                SELECT * FROM private_conditions_df
                """
            )
            conn.unregister("private_conditions_df")

        # --- measurements -----------------------------------------------
        # From ``all_rows``, not ``df``: see the comment on the deduplication.
        present_metrics = [col for col in MEASUREMENT_COLUMNS if col in all_rows.columns]
        if present_metrics:
            filled = (
                all_rows[present_metrics]
                .astype(str)
                .apply(lambda s: s.str.strip().str.len() > 0)
                .any(axis=1)
            )
            measured = all_rows[filled]
            if not measured.empty:
                measurements = pd.DataFrame(index=measured.index)
                measurements["Interaction_ID"] = measured["Interaction_ID"]
                for column in MEASUREMENT_COLUMNS:
                    measurements[column] = _column_or_null(
                        measured, column, numeric=column in NUMERIC_MEASUREMENT_COLUMNS
                    )
                # N counts observations, so it is an integer; pandas keeps it
                # nullable because most summary rows do not report one.
                measurements["N"] = measurements["N"].astype("Int64")
                measurements["Source_DB"] = validation.source_db
                measurements["source_type"] = "private"
                conn.register("private_measurements_df", measurements)
                conn.execute(
                    """
                    INSERT INTO private_interaction_measurements BY NAME
                    SELECT * FROM private_measurements_df
                    """
                )
                conn.unregister("private_measurements_df")

        # Same for the host assemblies. A draft assembly's contigs are one
        # genome, so every record in a host's file is pooled.
        host_dir = validation.source_dir / "hosts"
        for host_id in sorted(set(df["Host_ID"]) - {"unknown"}):
            host_file = _resolve_host_file(host_dir, host_id)
            if host_file is None:
                continue
            pooled = measure_fasta(host_file, per_record=False)
            if pooled:
                host_measurements[host_id] = next(iter(pooled.values()))

        extra_columns = validation.extra_columns or []
        if extra_columns:
            attrs = df[["Interaction_ID", "Source_DB"] + extra_columns].copy()
            attrs = attrs.melt(
                id_vars=["Interaction_ID", "Source_DB"],
                value_vars=extra_columns,
                var_name="attribute_key",
                value_name="attribute_value",
            )
            attrs = attrs[attrs["attribute_value"].astype(str).str.len() > 0].copy()
            attrs["source_type"] = "private"
            attrs["entity_type"] = "interaction"
            # Keyed on the interaction, not on ``Phage_ID + "|" + Host_ID``. The
            # old key could not tell two observations of one pair apart, so two
            # rows collapsed into indistinguishable attributes, and an
            # identifier containing a pipe corrupted it outright.
            attrs["entity_id"] = attrs["Interaction_ID"]
            # ``value_type`` was hard-coded 'string', so an MIC could not be
            # compared or ordered. The text is always kept verbatim; a numeric
            # value is stored beside it as well.
            numeric = pd.to_numeric(attrs["attribute_value"].astype(str).str.strip(), errors="coerce")
            attrs["attribute_value_num"] = numeric
            attrs["value_type"] = numeric.notna().map({True: "number", False: "string"})
            attrs = attrs[
                [
                    "Source_DB",
                    "source_type",
                    "entity_type",
                    "entity_id",
                    "attribute_key",
                    "attribute_value",
                    "value_type",
                    "attribute_value_num",
                ]
            ]
            if not attrs.empty:
                conn.register("private_attrs_df", attrs)
                conn.execute(
                    """
                    INSERT INTO private_entity_attributes BY NAME
                    SELECT * FROM private_attrs_df
                    """
                )

        ingested.append(
            {
                "source_db": validation.source_db,
                "source_dir": str(validation.source_dir),
                "rows": validation.stats["rows"],
                "unique_phages": validation.stats["unique_phages"],
                "unique_hosts": validation.stats["unique_hosts"],
                "unique_interactions": validation.stats["unique_interactions"],
                "conditions": validation.stats["conditions"],
                "measurements": validation.stats["measurements"],
                # Reported per source rather than only in the total, because
                # "most of this panel has no host genome" changes what the
                # source is good for and is invisible from the row count.
                "unsequenced_hosts": validation.stats.get("unsequenced_hosts", 0),
            }
        )
        if validation.stats.get("unsequenced_hosts"):
            logger.info(
                "   %s: %s host(s) declared as not deposited anywhere "
                "(Host_Source_DB = '%s'); their interactions are recorded but they "
                "form no phage-host association",
                validation.source_db,
                validation.stats["unsequenced_hosts"],
                UNSEQUENCED_SOURCE_DB,
            )

    # Recompute the association table from canonical private_interactions to keep
    # link rows exactly in sync after source additions/removals/updates.
    #
    # One row per distinct (pair, label): a pair tested twice with different
    # outcomes keeps both, and ``phage_host_associations`` counts it as an
    # interaction because at least one of its rows asserts one. The flag is
    # computed in Python so it cannot drift from
    # ``normalize_interaction_label``.
    #
    # ⚠️ Built from **condition-free interactions only**. A pair that clears
    # infection only under a perturbation has not been shown to interact on its
    # own, and folding it in would hand every consumer a positive pair the phage
    # did not earn - the same defect as serving a laboratory-tested
    # non-interaction as a positive, in a new place. So
    # ``phage_host_associations`` keeps meaning exactly what it meant before
    # conditions existed, and condition-bearing interactions are reached through
    # ``private_interactions`` and the two new tables.
    #
    # The consequence for a laboratory is real and is warned about at
    # validation: a source that submits treated conditions alone sees no pairs
    # here at all. The untreated control row is the one that says "this phage
    # infects this host".
    labels = [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT interaction FROM private_interactions WHERE source_type = 'private'"
        ).fetchall()
    ]
    label_map = pd.DataFrame(
        {
            "interaction": labels,
            "asserts_interaction": [not is_non_interaction_label(label) for label in labels],
        }
    )
    conn.register("private_interaction_labels_df", label_map)
    # ⚠️ Also built from **host-bearing interactions only**. A pair whose host
    # is not deposited anywhere is a real experiment and is kept in
    # ``private_interactions``, but it is not a pair a consumer can train on:
    # writing it here would hand every downstream join a Host_ID whose genome
    # cannot be fetched, which is a dangling key dressed as data.
    conn.execute(
        f"""
        INSERT INTO private_phage_host_associations BY NAME
        SELECT DISTINCT i.Phage_ID, i.Host_ID, i.Source_DB,
                        COALESCE(NULLIF(i.Phage_Source_DB, ''), i.Source_DB)
                            AS Phage_Source_DB,
                        i.source_type,
                        i.interaction, l.asserts_interaction
        FROM private_interactions i
        LEFT JOIN private_interaction_labels_df l
               ON i.interaction IS NOT DISTINCT FROM l.interaction
        WHERE i.source_type = 'private'
          AND COALESCE(i.has_condition, FALSE) = FALSE
          AND LOWER(COALESCE(NULLIF(i.Host_Source_DB, ''), i.Source_DB))
              <> '{UNSEQUENCED_SOURCE_DB}'
        """
    )
    conn.unregister("private_interaction_labels_df")
    denied = conn.execute(
        """
        SELECT COUNT(*) FROM (
            SELECT DISTINCT Phage_ID, Host_ID, Source_DB
            FROM private_phage_host_associations a
            WHERE NOT EXISTS (
                SELECT 1 FROM private_phage_host_associations b
                WHERE b.Phage_ID = a.Phage_ID AND b.Host_ID = a.Host_ID
                  AND b.Source_DB = a.Source_DB AND b.asserts_interaction
            )
        )
        """
    ).fetchone()[0]
    if denied:
        logger.info(
            "   %s private pair(s) are labelled as non-interactions and are kept out of "
            "phage_host_associations; query private_interactions for the labels",
            f"{denied:,}",
        )

    if "dim_hosts" not in set(conn.execute("SHOW TABLES").fetchnumpy()["name"]):
        conn.execute(
            """
            CREATE TABLE dim_hosts (
                Host_ID VARCHAR,
                Species_Name VARCHAR,
                Strain_Name VARCHAR,
                Assembly_Accession VARCHAR,
                Assembly_Name VARCHAR,
                Assembly_Level VARCHAR,
                Genome_Length BIGINT,
                GC_Content DOUBLE,
                RefSeq_Category VARCHAR,
                Download_Date VARCHAR,
                Source VARCHAR,
                source_type VARCHAR
            )
            """
        )

    # Private host rows are regenerated from current private_interactions so stale
    # hosts disappear automatically when sources are removed.
    conn.execute("DELETE FROM dim_hosts WHERE source_type = 'private'")
    measured_hosts = pd.DataFrame(
        {
            # Explicit dtypes so an empty frame still joins (DuckDB cannot join
            # an all-object empty column against VARCHAR).
            "Host_ID": pd.Series(list(host_measurements.keys()), dtype="string"),
            "Measured_Length": pd.Series(
                [value[0] for value in host_measurements.values()], dtype="Int64"),
            "Measured_GC": pd.Series(
                [value[1] for value in host_measurements.values()], dtype="Float64"),
            "Contigs": pd.Series(
                [value[2] for value in host_measurements.values()], dtype="Int64"),
        }
    )
    conn.register("private_host_measurements_df", measured_hosts)
    conn.execute(
        """
        INSERT INTO dim_hosts
        SELECT
            h.Host_ID,
            h.Host_name AS Species_Name,
            NULL AS Strain_Name,
            NULL AS Assembly_Accession,
            NULL AS Assembly_Name,
            -- Private assemblies are not NCBI assemblies, so there is no
            -- RefSeq assembly level to quote; say how fragmented it is instead.
            CASE
                WHEN m.Measured_Length IS NULL THEN NULL
                WHEN m.Contigs = 1 THEN 'Complete Genome (private)'
                ELSE 'Contig (private)'
            END AS Assembly_Level,
            m.Measured_Length AS Genome_Length,
            m.Measured_GC AS GC_Content,
            NULL AS RefSeq_Category,
            NULL AS Download_Date,
            'private' AS Source,
            'private' AS source_type
        FROM (
            SELECT DISTINCT Host_ID, Host_name
            FROM private_interactions
            WHERE source_type = 'private'
              AND Host_ID != 'unknown'
        ) h
        LEFT JOIN private_host_measurements_df m ON m.Host_ID = h.Host_ID
        """
    )
    conn.unregister("private_host_measurements_df")
    conn.execute("COMMIT")

    # Run duplicate detection against public BLAST DB if available
    duplicate_stats: Dict = {"checked": 0, "duplicates_found": 0}
    if blast_db_dir and private_phage_mapping_path:
        try:
            duplicate_stats = check_private_duplicates_against_public(
                conn=conn,
                blast_db_dir=blast_db_dir,
                private_phage_mapping_path=private_phage_mapping_path,
                pident_threshold=pident_threshold,
                qcovs_threshold=qcovs_threshold,
            )
        except Exception as exc:
            logger.warning("Duplicate detection failed (non-blocking): %s", exc)

    return {
        "ingested": ingested,
        "skipped": skipped,
        "refused": refused,
        "duplicate_check": duplicate_stats,
        "compounds": compound_stats,
        "conditions": int(
            conn.execute(
                "SELECT COUNT(*) FROM private_interaction_conditions "
                "WHERE source_type = 'private'"
            ).fetchone()[0]
        ),
        "measurements": int(
            conn.execute(
                "SELECT COUNT(*) FROM private_interaction_measurements "
                "WHERE source_type = 'private'"
            ).fetchone()[0]
        ),
    }


def _iter_fasta_records(fasta_path: Path) -> Iterable[Tuple[str, str, str]]:
    """Yield FASTA records as (id_token, full_header_without_>, sequence)."""
    header: Optional[str] = None
    seq_parts: List[str] = []

    with fasta_path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.rstrip("\n\r")
            if not line:
                continue
            if line.startswith(">"):
                if header is not None:
                    seq = "".join(seq_parts)
                    record_id = header.split()[0] if header else ""
                    if record_id:
                        yield record_id, header, seq
                header = line[1:].strip()
                seq_parts = []
            else:
                seq_parts.append(line)

    if header is not None:
        seq = "".join(seq_parts)
        record_id = header.split()[0] if header else ""
        if record_id:
            yield record_id, header, seq


def _write_fasta_record(handle, header: str, sequence: str, line_width: int = 80) -> None:
    handle.write(f">{header}\n")
    for i in range(0, len(sequence), line_width):
        handle.write(sequence[i:(i + line_width)] + "\n")


def _hash_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute a SHA-256 digest for a file using chunked reads."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare_private_sequence_artifacts(
    manifest: Dict,
    private_phage_dir: Path,
    private_phage_mapping_path: Path,
    private_host_mapping_path: Path,
) -> Dict:
    """
    Build sequence artifacts used by SequenceRetriever for private datasets.

    For each valid private source this function:
      1. Copies the source ``phage.fasta`` (filtering to wanted Phage_IDs) into a
         per-source writable directory (``private_phage_dir/<source_db>/phage.fasta``)
         and indexes it with pyfaidx so that SequenceRetriever can open it on-demand.
      2. Registers host sequences from the source ``hosts/`` directory directly,
         mapping each ``Host_ID`` to ``<source_dir>/hosts/<Host_ID>.fna`` (no copy).

    Outputs written to disk:
      - ``private_phage_mapping_path``  (JSON) – maps ``source_db`` to the path of
        the copied phage FASTA.  SequenceRetriever uses this to route private-phage
        sequence lookups without mixing private data into ``all_phages.fasta``.
      - ``private_host_mapping_path``  (JSON) – maps ``Host_ID`` to the path of the
        per-host ``.fna`` file inside the source ``hosts/`` directory.  Merged into
        the global ``host_fasta_mapping.json`` by the ``create_host_mapping`` rule.

    Args:
        manifest: Parsed private manifest JSON (``{"sources": [...]}``)
        private_phage_dir: Writable base directory for per-source phage FASTAs.
            Each source gets its own sub-directory:
            ``private_phage_dir/<source_db>/phage.fasta``.
        private_phage_mapping_path: Output path for the phage mapping JSON.
        private_host_mapping_path: Output path for the host mapping JSON.

    Returns:
        Dict with counts of processed sources and written/skipped sequences.
    """
    import pyfaidx  # imported here to keep it out of the top-level import chain for tests

    private_phage_dir = Path(private_phage_dir)
    private_phage_mapping_path = Path(private_phage_mapping_path)
    private_host_mapping_path = Path(private_host_mapping_path)

    private_phage_dir.mkdir(parents=True, exist_ok=True)
    private_phage_mapping_path.parent.mkdir(parents=True, exist_ok=True)
    private_host_mapping_path.parent.mkdir(parents=True, exist_ok=True)

    valid_sources = [
        src for src in manifest.get("sources", [])
        if src.get("is_valid", False) and src.get("source_dir")
    ]

    # source_db → path to per-source copied+indexed phage.fasta
    phage_mapping: Dict[str, str] = {}
    host_mapping: Dict[str, str] = {}
    host_hashes: Dict[str, str] = {}
    stats: Dict = {
        "sources_processed": 0,
        "phages_written": 0,
        "hosts_written": 0,
        "host_duplicates_identical": 0,
        "host_duplicates_conflicting": 0,
        "missing_phage_ids": 0,
        "missing_host_ids": 0,
    }

    for src in valid_sources:
        source_dir = Path(src["source_dir"])
        source_db = src.get("source_db") or source_dir.name
        metadata_path = source_dir / "metadata.csv"
        phage_fasta_path = source_dir / "phage.fasta"
        host_dir_path = source_dir / "hosts"

        if not metadata_path.exists():
            continue

        stats["sources_processed"] += 1
        df = pd.read_csv(metadata_path, dtype=str, keep_default_na=False)
        for col in df.columns:
            if pd.api.types.is_string_dtype(df[col]):
                df[col] = df[col].str.strip()

        # Only the entities this source *owns*. A referencing source's rows name
        # phages and hosts that live in another source, which that source has
        # already written and indexed; counting them here would report them as
        # missing, and looking for them would not find them.
        wanted_phages = set(
            df.loc[
                _entity_owner_column(df, "Phage_Source_DB", source_db) == source_db,
                "Phage_ID",
            ].tolist()
        )
        wanted_hosts = set(
            df.loc[
                _entity_owner_column(df, "Host_Source_DB", source_db) == source_db,
                "Host_ID",
            ].tolist()
        )

        # ── Phage sequences ────────────────────────────────────────────────────
        # Copy the filtered phage sequences to a writable per-source directory so
        # that pyfaidx can create the .fai index file next to the FASTA.
        #
        # ⚠️ Each half is handled on its own, because a source may own its hosts
        # and reference its phages, or the reverse. Skipping the whole source
        # when ``phage.fasta`` is absent would leave a laboratory's own strain
        # with no sequence registered while its measurement was ingested.
        if not phage_fasta_path.exists():
            logger.info(
                "Private source '%s' ships no phage.fasta; its phages resolve "
                "through the source that owns them",
                source_db,
            )
        else:
            source_output_dir = private_phage_dir / source_db
            source_output_dir.mkdir(parents=True, exist_ok=True)
            dest_phage_fasta = source_output_dir / "phage.fasta"

            found_phages: Set[str] = set()
            with dest_phage_fasta.open("w", encoding="utf-8") as phage_out:
                for rec_id, header, sequence in _iter_fasta_records(phage_fasta_path):
                    if rec_id not in wanted_phages:
                        continue
                    found_phages.add(rec_id)
                    _write_fasta_record(phage_out, header, sequence)
                    stats["phages_written"] += 1

            # Index the copied FASTA with canonical phage key (Variant B: token0)
            try:
                from pbi.fasta_ids import phage_key
                pyfaidx.Fasta(
                    str(dest_phage_fasta),
                    key_function=phage_key,
                    rebuild=True,
                )
                logger.info("Indexed private phage FASTA for source '%s': %s", source_db, dest_phage_fasta)
            except Exception as exc:
                logger.warning("Failed to index phage FASTA for source '%s': %s", source_db, exc)

            phage_mapping[source_db] = str(dest_phage_fasta)
            stats["missing_phage_ids"] += len(wanted_phages - found_phages)

        # ── Host sequences ─────────────────────────────────────────────────────
        # Host FASTA files live in the source's hosts/ directory.
        # Map each Host_ID directly to its file — no copying needed.
        if host_dir_path.exists() and host_dir_path.is_dir():
            logger.info("Using hosts/ directory for private source '%s'", source_db)
            found_hosts: Set[str] = set()
            for host_id in sorted(wanted_hosts):
                source_host_file = _resolve_host_file(host_dir_path, host_id)
                if source_host_file is None:
                    continue

                found_hosts.add(host_id)
                seq_hash = _hash_file(source_host_file)

                if host_id in host_mapping:
                    existing_seq_hash = host_hashes.get(host_id)
                    if existing_seq_hash == seq_hash:
                        stats["host_duplicates_identical"] += 1
                    else:
                        stats["host_duplicates_conflicting"] += 1
                    continue

                # Point directly at the source file — no copy under any intermediate dir.
                host_mapping[host_id] = str(source_host_file)
                host_hashes[host_id] = seq_hash
                stats["hosts_written"] += 1

            stats["missing_host_ids"] += len(wanted_hosts - found_hosts)
        else:
            # No hosts/ directory — valid for phage-only sources where all
            # Host_ID values are "unknown".  Skip host mapping entirely.
            logger.info(
                "No hosts/ directory for private source '%s'; skipping host sequence mapping",
                source_db,
            )

    private_phage_mapping_path.write_text(
        json.dumps(dict(sorted(phage_mapping.items())), indent=2),
        encoding="utf-8",
    )

    private_host_mapping_path.write_text(
        json.dumps(dict(sorted(host_mapping.items())), indent=2),
        encoding="utf-8",
    )

    return stats


def check_private_duplicates_against_public(
    conn: "duckdb.DuckDBPyConnection",
    blast_db_dir: Path | str,
    private_phage_mapping_path: Path | str,
    pident_threshold: float = 99.0,
    qcovs_threshold: float = 90.0,
) -> Dict:
    """Search private phage sequences against the public BLAST DB to detect duplicates.

    Uses the private phage mapping (source_db -> phage.fasta path) to locate
    private sequences, then searches each against the public ``phages`` BLAST
    database. Matches with identity above *pident_threshold* and query coverage
    above *qcovs_threshold* are flagged as duplicates in ``fact_phages``.

    Args:
        conn: Active DuckDB connection (must have ``fact_phages`` table).
        blast_db_dir: Path to the BLAST database directory containing the
            ``phages/all_phages`` public database.
        private_phage_mapping_path: Path to the ``private_phage_mapping.json``
            produced by ``prepare_private_sequences``.
        pident_threshold: Minimum percent identity to flag as duplicate (default 99.0).
        qcovs_threshold: Minimum query coverage % to flag as duplicate (default 90.0).

    Returns:
        Dict with keys ``checked``, ``duplicates_found``, ``sources``, and
        ``duplicates`` (mapping Phage_ID -> match info).
    """
    blast_db_dir = Path(blast_db_dir)
    private_phage_mapping_path = Path(private_phage_mapping_path)

    stats: Dict = {
        "checked": 0,
        "duplicates_found": 0,
        "sources": [],
        "duplicates": {},
    }

    # If no private phage mapping or BLAST DB, skip gracefully
    if not private_phage_mapping_path.exists():
        logger.warning(
            "Private phage mapping not found at %s; skipping duplicate check",
            private_phage_mapping_path,
        )
        return stats

    if not (blast_db_dir / "phages" / "all_phages").exists():
        logger.warning(
            "Public BLAST DB not found at %s/phages/all_phages; skipping duplicate check",
            blast_db_dir,
        )
        return stats

    with open(private_phage_mapping_path, encoding="utf-8") as f:
        phage_mapping: Dict[str, str] = json.load(f)

    if not phage_mapping:
        logger.info("No private phage sources to check for duplicates")
        return stats

    # Import BlastSearcher here to avoid circular imports at module level
    from pbi.blast_search import BlastSearcher

    searcher = BlastSearcher(blast_db_dir)

    # Concatenate all private phage FASTA files into a temporary file
    import tempfile

    tmp_fasta = tempfile.NamedTemporaryFile(
        mode="w", suffix=".fasta", delete=False, encoding="utf-8"
    )
    seq_source: Dict[str, str] = {}  # seq_id -> source_db

    try:
        for source_db, fasta_path in sorted(phage_mapping.items()):
            fasta_path = Path(fasta_path)
            if not fasta_path.exists():
                logger.warning(
                    "Private FASTA not found for source '%s': %s",
                    source_db, fasta_path,
                )
                continue
            stats["sources"].append(source_db)
            with open(fasta_path, encoding="utf-8") as in_f:
                for line in in_f:
                    tmp_fasta.write(line)
                    if line.startswith(">"):
                        seq_id = line[1:].strip().split()[0]
                        seq_source[seq_id] = source_db
        tmp_fasta.close()

        if not seq_source:
            logger.info("No private sequences found to check for duplicates")
            return stats

        stats["checked"] = len(seq_source)

        # Search private sequences against the public phages DB
        results = searcher.search_fasta(
            Path(tmp_fasta.name),
            program="blastn",
            db="phages",
            max_hits=1,
            evalue=1e-5,
        )

        if results.empty:
            logger.info("No BLAST hits found against public data")
            return stats

        # Filter by identity threshold
        matches = results[results["pident"] >= pident_threshold].copy()

        if matches.empty:
            logger.info(
                "No private phages with >= %.1f%% identity to public data",
                pident_threshold,
            )
            return stats

        # Build duplicate mapping: private Phage_ID -> best public match
        duplicates: Dict[str, Dict] = {}
        for _, row in matches.iterrows():
            query_id = row["qseqid"]
            subject_id = row["sseqid"]
            pident = float(row["pident"])

            # Keep only the best hit per query
            if query_id not in duplicates or pident > duplicates[query_id]["pident"]:
                duplicates[query_id] = {
                    "public_phage_id": subject_id,
                    "pident": pident,
                    "evalue": float(row.get("evalue", 0)),
                    "source_db": seq_source.get(query_id, "unknown"),
                }

        stats["duplicates_found"] = len(duplicates)
        stats["duplicates"] = duplicates

        # Update fact_phages with duplicate annotations
        for phage_id, dup_info in duplicates.items():
            source_db = dup_info["source_db"]
            conn.execute(
                """
                UPDATE fact_phages
                SET is_duplicate_of_public = TRUE,
                    duplicate_public_id = ?,
                    duplicate_pident = ?,
                    duplicate_qcovs = NULL
                WHERE Phage_ID = ?
                  AND Source_DB = ?
                  AND source_type = 'private'
                """,
                [dup_info["public_phage_id"], dup_info["pident"], phage_id, source_db],
            )

        logger.info(
            "Duplicate check complete: %d/%d private phages match public data "
            "(pident>=%.1f%%)",
            stats["duplicates_found"], stats["checked"], pident_threshold,
        )

    except FileNotFoundError as exc:
        logger.warning("BLAST not available or DB missing; skipping duplicate check: %s", exc)
    except Exception as exc:
        logger.warning("Duplicate check failed (non-blocking): %s", exc)
    finally:
        try:
            os.unlink(tmp_fasta.name)
        except OSError:
            pass

    return stats
