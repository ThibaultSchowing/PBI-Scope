"""
compounds.py
============

Identifying an antibiotic, and normalising the dose it was given at, without a
chemistry dependency.

A phage-antibiotic synergy assay is a phage, a host, **a compound at a
concentration**, and an outcome. Recording it needs an answer to two questions
that look trivial and are not: *which molecule is this*, and *how much of it*.

Which molecule
--------------
``Compound_Key`` is the **InChIKey** when one is supplied: a fixed 27-character
hash of the structure, which is what every chemical database joins on, is
filename-safe, and is published by the antibiotic resources themselves. SMILES
is deliberately *not* the key - it is not canonical unless canonicalised, so two
spellings of one molecule would become two compounds.

A laboratory writing ``ciprofloxacin`` in a spreadsheet has no InChIKey to hand,
and refusing their data over it would be absurd. So a compound with no InChIKey
is keyed ``name:<slug>`` with ``Key_Type = 'name'``, and the documentation says
plainly what that costs: **a name-keyed compound does not join across
laboratories.** One lab's ``cipro`` and another's ``Ciprofloxacin HCl`` are two
rows, and nothing here can tell that they are one molecule.

The InChIKey is validated **by shape only** - three uppercase blocks of 14, 10
and 1 characters. That costs nothing, needs no library, and catches the realistic
mistakes (a CAS number, a SMILES string or a name pasted into the wrong column).
It cannot tell whether the key describes the molecule the name claims; only a
chemistry toolkit can, and requiring one would put a C-extension between a
laboratory and its own data.

How much of it
--------------
``mg/L`` and ``µg/mL`` are the same number and different strings, and real
datasets use ``ng/mL``, ``1/2 MIC`` and ``µM`` in the same column. So:

* the mass-per-volume family is converted arithmetically, exactly;
* molar units are resolved through ``Molecular_Weight`` when it is known, and
  left unresolved when it is not - a guessed molecular weight is a wrong dose,
  and a wrong dose is worse than a missing one;
* a dose expressed only as a qualifier (``1/2 MIC``, ``sub-MIC``) has no numeric
  value at all. That is not a defect in the data: a concentration relative to an
  MIC is the standard way to state a sublethal dose, and the MIC it is relative
  to often is not reported. It belongs in ``Dose_Qualifier``, and
  ``Dose_mg_L`` stays NULL.

Nothing in this module imports a chemistry library. RDKit stays an optional
extra: when it is present, ingestion can canonicalise a SMILES string, derive
the InChIKey and fill the molecular weight; when it is absent everything here
still works, which is the requirement.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Any, Optional, Tuple

#: An InChIKey is three uppercase blocks: 14 characters of skeleton hash, 10 of
#: everything else (8 + a flag + a version character), and 1 protonation
#: character.
INCHIKEY_PATTERN = re.compile(r"^[A-Z]{14}-[A-Z]{10}-[A-Z]$")

#: Prefix marking a compound identified by name alone. Chosen over a bare name
#: so that no name can ever be mistaken for an InChIKey, and so that a query can
#: separate the two populations with a prefix match.
NAME_KEY_PREFIX = "name:"

#: Mass per volume, as a multiplier onto mg/L. Exact ratios, no estimation:
#: 1 mg/L = 1 µg/mL by definition, and the rest follow from the SI prefixes.
#:
#: Spellings matter more than they should. ``µ`` occurs as U+00B5 (MICRO SIGN)
#: and U+03BC (GREEK SMALL LETTER MU) in real files, which look identical and
#: compare unequal, so units are NFKD-folded before lookup; ``u`` and ``mc`` are
#: the ASCII substitutions laboratories type when they cannot.
_MASS_PER_VOLUME_TO_MG_PER_L = {
    "g/l": 1000.0,
    "g/ml": 1_000_000.0,
    "mg/l": 1.0,
    "mg/ml": 1000.0,
    "ug/ml": 1.0,
    "ug/l": 0.001,
    "ug/ul": 1000.0,
    "mcg/ml": 1.0,
    "mcg/l": 0.001,
    "ng/ml": 0.001,
    "ng/ul": 1.0,
    "ng/l": 1e-6,
    "pg/ml": 1e-6,
    "kg/l": 1e6,
}

#: Molar units, as a multiplier onto mol/L. Converted to mg/L only when a
#: molecular weight is known.
_MOLAR_TO_MOL_PER_L = {
    "m": 1.0,
    "mol/l": 1.0,
    "mmol/l": 1e-3,
    "mm": 1e-3,
    "umol/l": 1e-6,
    "um": 1e-6,
    "nmol/l": 1e-9,
    "nm": 1e-9,
    "pmol/l": 1e-12,
    "pm": 1e-12,
}

#: Units that express a dose relative to something else rather than as an
#: amount. They are recognised so they are not mistaken for an unknown unit, but
#: they never produce a ``Dose_mg_L``: the reference value (an MIC, a titre) is
#: a property of the strain and is usually not reported beside it.
RELATIVE_UNITS = frozenset({"mic", "xmic", "x mic", "mbc", "fold", "x", "%", "percent"})


class CompoundKeyError(ValueError):
    """Raised when a compound cannot be identified at all."""


def _fold(text: Any) -> str:
    """Lower-case and fold a unit string to the ASCII spelling used in the tables.

    ⚠️ NFKD alone is not enough, and getting this wrong is silent. U+00B5 MICRO
    SIGN normalises to U+03BC GREEK SMALL LETTER MU rather than to ASCII ``u``,
    so ``µg/mL`` folds to ``μg/ml`` and matches no table key - every microgram
    dose in a real file would have come back unconvertible while the tests, which
    used ASCII, passed. Both characters are mapped to ``u`` explicitly.
    """
    if text is None:
        return ""
    folded = unicodedata.normalize("NFKD", str(text)).strip().lower()
    # Written as escapes on purpose: the two characters are visually identical,
    # so spelling them out literally would look like the same replacement twice.
    return folded.replace("\u00b5", "u").replace("\u03bc", "u")


def is_inchikey(value: Any) -> bool:
    """True when ``value`` has the shape of an InChIKey.

    Shape only. A string of the right shape is not necessarily a real key, and
    a real key is not necessarily the molecule its row is named after.
    """
    if value is None:
        return False
    return bool(INCHIKEY_PATTERN.match(str(value).strip().upper()))


def slugify_compound_name(name: Any) -> str:
    """Reduce a compound name to a stable slug.

    Accents are stripped rather than kept: a name typed with and without them is
    the same name, and keeping both would make two compounds. Case is folded for
    the same reason, which is the opposite of the rule for identifiers in
    :mod:`pbi.interaction_id` - a *name* is prose, an identifier is not.
    """
    folded = unicodedata.normalize("NFKD", str(name or ""))
    ascii_only = "".join(char for char in folded if not unicodedata.combining(char))
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_only.lower()).strip("-")
    return slug


def compound_key(
    name: Any = None,
    inchikey: Any = None,
) -> Tuple[str, str]:
    """Return ``(Compound_Key, Key_Type)`` for a compound.

    Args:
        name: The compound's name as written. Used when no InChIKey is given.
        inchikey: An InChIKey, if the source supplies one.

    Returns:
        ``(key, 'inchikey')`` when a well-formed InChIKey was given, otherwise
        ``(f'name:{slug}', 'name')``.

    Raises:
        CompoundKeyError: when neither a usable InChIKey nor a name with any
            alphanumeric content is available. A condition that names no agent
            is not a compound condition, and storing it as one would make an
            empty key that every nameless compound shares.
    """
    if inchikey is not None and str(inchikey).strip():
        candidate = str(inchikey).strip().upper()
        if is_inchikey(candidate):
            return candidate, "inchikey"
        raise CompoundKeyError(
            f"{inchikey!r} is not shaped like an InChIKey (expected 14-10-1 uppercase blocks). "
            "Leave it empty to key the compound by name instead."
        )
    slug = slugify_compound_name(name)
    if not slug:
        raise CompoundKeyError(
            "a compound needs either an InChIKey or a name; both are empty"
        )
    return f"{NAME_KEY_PREFIX}{slug}", "name"


def joins_across_sources(compound_key_value: Any) -> bool:
    """True when a key identifies the molecule rather than one lab's word for it.

    Worth asking explicitly before any analysis that pools compounds across
    laboratories: a name-keyed row pools only with rows that spelled the name
    the same way.
    """
    return not str(compound_key_value or "").startswith(NAME_KEY_PREFIX)


def normalise_dose(
    value: Any,
    unit: Any,
    molecular_weight: Optional[float] = None,
) -> Optional[float]:
    """Convert a dose to mg/L, or return None when it cannot be converted.

    Returns None rather than raising, and does so in three different situations
    that are all legitimate: the dose has no numeric value (``1/2 MIC``), the
    unit is molar and no molecular weight is known, or the unit is not one this
    function knows. None therefore means "not comparable as a concentration",
    never "invalid" - the verbatim ``Dose_Value`` and ``Dose_Unit`` are always
    kept beside it.

    Args:
        value: The numeric part of the dose.
        unit: The unit as written, in any of the spellings laboratories use.
        molecular_weight: g/mol, needed only for molar units.

    Returns:
        The dose in mg/L, or None.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(amount) or math.isinf(amount):
        return None

    key = _fold(unit).replace(" ", "")
    if not key:
        return None
    if key in _MASS_PER_VOLUME_TO_MG_PER_L:
        return amount * _MASS_PER_VOLUME_TO_MG_PER_L[key]
    if key in _MOLAR_TO_MOL_PER_L:
        if molecular_weight is None:
            return None
        try:
            weight = float(molecular_weight)
        except (TypeError, ValueError):
            return None
        if not weight > 0 or math.isnan(weight) or math.isinf(weight):
            return None
        # mol/L * g/mol = g/L; * 1000 = mg/L.
        return amount * _MOLAR_TO_MOL_PER_L[key] * weight * 1000.0
    return None


def dose_unit_family(unit: Any) -> str:
    """Classify a unit: ``mass_per_volume``, ``molar``, ``relative`` or ``unknown``.

    Lets a caller tell the three reasons :func:`normalise_dose` returns None
    apart, which matters because only one of them is a data-quality problem.
    """
    key = _fold(unit).replace(" ", "")
    if not key:
        return "unknown"
    if key in _MASS_PER_VOLUME_TO_MG_PER_L:
        return "mass_per_volume"
    if key in _MOLAR_TO_MOL_PER_L:
        return "molar"
    if key in {u.replace(" ", "") for u in RELATIVE_UNITS}:
        return "relative"
    return "unknown"
