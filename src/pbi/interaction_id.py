"""
interaction_id.py
=================

Deterministic identity for a recorded phage-host interaction.

An interaction used to be addressed by the pair it concerned, which cannot
distinguish two tests of the same pair: "tested with meropenem" and "tested with
colistin" were indistinguishable. This module gives each *observation* an id of
its own, computed from its content.

Why a content hash rather than a counter
----------------------------------------
Later work points at interactions and must still point at the same ones after a
rebuild: curated notes on an inherited interaction, and derived features stored
per interaction. A surrogate counter renumbers on every rebuild, so every stored
reference would silently re-point at a different interaction - a failure mode in
which nothing errors. A row ordinal breaks as soon as a CSV is reordered, which
is a thing people do. So the id is a hash over the interaction's natural key.

The natural key
---------------
Ten components, in this order::

    Source_DB
    Phage_Source_DB | Phage_ID
    Host_Source_DB  | Host_ID
    interaction
    assay
    model_system
    replicate
    MOI
    Timepoint_h
    host_state
    <condition fields, normalised>

``Phage_Source_DB`` and ``Host_Source_DB`` default to the row's own
``Source_DB``. They are not decoration: a phage is keyed on
``(Phage_ID, Source_DB)`` and never on the accession alone, because 22,720
``IMGVR_UViG_*`` accessions occur in two sources. While entities and
observations always lived in the same source, the interaction's ``Source_DB``
happened to complete that key for the phage too. Once an interaction in one
source references a phage in another, it no longer does, and
``lab_a:P1`` and ``lab_b:P1`` tested identically would collide.

``model_system`` is in the key because the same phage and host tested in a dish
and in a rat are two results, not two replicates of one. The rule that admitted
it, and the test for any future addition: **a different model system is a
different experiment; a different readout is a different measurement of the same
one.**

Adding a component changes every id ever issued, so the key is frozen for
0.10.0. A change is a new release with a migration attached.

Stability
---------
The id is stable across processes, machines and Python versions: SHA-256 over a
UTF-8 byte string built from normalised components joined by a separator no
component can contain (see :func:`_guard_separator`). Floating-point components
are rendered through a fixed repr so that ``1.0``, ``1`` and ``"1.0"`` agree.
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from typing import Any, Iterable, Mapping, Optional, Sequence

#: Length of the hex digest kept, in hex characters. 24 = 96 bits.
#:
#: An earlier draft used 16 (64 bits) with the argument that a birthday
#: collision cannot happen because the ids are keyed rather than random. **That
#: argument is wrong**: two *distinct* natural keys can still share a truncated
#: digest, and the birthday bound applies to the outputs however the inputs were
#: chosen. At 64 bits and 10^9 interactions the collision probability is about
#: 2.7e-2, and a collision merges two different experiments with no error
#: anywhere.
#:
#: At 96 bits the same 10^9 gives about 6e-12. Eight more characters in a CSV is
#: a trivial price for a value that cannot be widened later without reissuing
#: every id, so the economy was a false one.
ID_LENGTH = 24

#: The separator between components of the serialised key. Chosen as a character
#: that cannot appear in the escaped form of any component (see ``_escape``).
_SEPARATOR = "\x1f"

#: Components of the natural key, in order. Changing this list, its order, or
#: any component's normalisation changes every id. See the module docstring.
INTERACTION_KEY_FIELDS: tuple[str, ...] = (
    "Source_DB",
    "Phage_Source_DB",
    "Phage_ID",
    "Host_Source_DB",
    "Host_ID",
    "interaction",
    "assay",
    "model_system",
    "replicate",
    "MOI",
    "Timepoint_h",
    "host_state",
)

#: Fields of a condition that take part in the key. A condition changes what was
#: done to the bacterium, so two doses of one antibiotic are two interactions.
#: ``Dose_mg_L`` is deliberately absent: it is derived from ``Dose_Value`` and
#: ``Dose_Unit``, and including a derived value would make the id depend on
#: whether a molecular weight happened to be known at ingestion time.
CONDITION_KEY_FIELDS: tuple[str, ...] = (
    "Condition_Type",
    "Agent",
    "Compound_Key",
    "Target",
    "Dose_Value",
    "Dose_Unit",
    "Dose_Qualifier",
    "Role",
)

#: Numeric key components, rendered through ``_render_number``.
_NUMERIC_FIELDS = frozenset({"MOI", "Timepoint_h", "Dose_Value"})

#: Fields that name a *source* rather than carry free text. They are normalised
#: without the null-like folding below, because for them ``none`` is a value and
#: not a missing one: it is the reserved answer "this host is not deposited
#: anywhere". Folding it to empty would default the field to the row's own
#: source, so "tested on an undeposited strain" and "tested on the strain whose
#: genome is in this directory" would hash to the same interaction.
#:
#: ⚠️ ``Source_DB`` is deliberately *not* here. It must never be ``none``: a
#: private source may not be named that, and leaving it under the folding gives
#: a second, independent refusal if one ever is.
#:
#: ⚠️ What separates the two interactions is :func:`_with_source_defaults`, which
#: no longer defaults an explicit ``none`` away; by the time :func:`_component`
#: runs, ``none`` and the row's own source already differ. This set matters for
#: the *serialised* key, which is public so that a developer comparing two
#: colliding identifiers can see what was hashed - and a declaration rendered as
#: an empty field would read as no declaration at all.
_SOURCE_FIELDS = frozenset({"Phage_Source_DB", "Host_Source_DB"})

_WHITESPACE = re.compile(r"\s+")


class InteractionKeyError(ValueError):
    """Raised when a natural key cannot be formed at all."""


def _guard_separator(value: str, field: str) -> str:
    """Assert that a normalised component cannot impersonate the separator.

    ``private_entity_attributes`` built its key as ``Phage_ID + "|" + Host_ID``
    with no protection at all, so an identifier containing a pipe corrupted it
    silently. This is that bug not repeated - but the protection is *not* an
    escaping pass, and it is worth being precise about why.

    ``_normalise_text`` collapses every run of whitespace to a single space, and
    ``\\x1f`` is whitespace to Python's ``re`` module (as are ``\\x1c``-``\\x1e``,
    ``\\n`` and ``\\r``). So by the time a component reaches here, the separator
    has already been replaced by a space and no component can contain one. An
    escaping pass on top of that would be unreachable code, and an earlier draft
    of this module shipped exactly that, with a test that claimed to verify it
    and could not.

    What is left is the assertion. It costs one comparison, it documents the
    invariant the serialisation depends on, and it fails loudly if anyone ever
    weakens the normalisation - which is the only way the invariant can break.
    """
    if _SEPARATOR in value:
        raise InteractionKeyError(
            f"{field} still contains the key separator after normalisation; "
            "the serialisation invariant is broken"
        )
    return value


def _render_number(value: Any, field: str) -> str:
    """Render a numeric component so equal numbers give equal strings.

    ``1``, ``1.0``, ``"1.0"`` and ``" 1 "`` must all produce the same id, or the
    same experiment typed two ways would become two interactions.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ""
        try:
            number = float(text)
        except ValueError:
            # Not a number. Keep the text: a user who wrote "~0.001" meant
            # something, and silently dropping it would merge distinct rows.
            return _normalise_text(value)
    else:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return _normalise_text(str(value))
    if math.isnan(number):
        return ""
    if math.isinf(number):
        raise InteractionKeyError(f"{field} is infinite, which cannot be a key component")
    if number == int(number) and abs(number) < 1e16:
        return str(int(number))
    return repr(number)


def _normalise_text(value: Any) -> str:
    """Normalise a textual component.

    Unicode NFC, collapsed internal whitespace and stripped ends: a value that
    differs only in how it was typed is the same value. Case is *preserved* -
    identifiers are case-sensitive, and folding them here would merge two
    genuinely different phages.
    """
    if value is None:
        return ""
    text = str(value)
    if text.strip().lower() in {"", "nan", "none", "<na>"}:
        return ""
    text = unicodedata.normalize("NFC", text)
    return _WHITESPACE.sub(" ", text).strip()


def _normalise_source(value: Any) -> str:
    """Normalise a source name, keeping ``none`` as the value it is.

    Everything :func:`_normalise_text` does except the null-like folding, which
    for these fields would silently erase a declaration.
    """
    if value is None:
        return ""
    text = str(value)
    if text.strip().lower() in {"", "nan", "<na>"}:
        return ""
    return _WHITESPACE.sub(" ", unicodedata.normalize("NFC", text)).strip()


def _component(mapping: Mapping[str, Any], field: str) -> str:
    raw = mapping.get(field)
    if field in _NUMERIC_FIELDS:
        return _guard_separator(_render_number(raw, field), field)
    if field in _SOURCE_FIELDS:
        return _guard_separator(_normalise_source(raw), field)
    return _guard_separator(_normalise_text(raw), field)


def _condition_token(condition: Mapping[str, Any]) -> str:
    return _SEPARATOR.join(_component(condition, field) for field in CONDITION_KEY_FIELDS)


def serialise_interaction_key(
    row: Mapping[str, Any],
    conditions: Optional[Iterable[Mapping[str, Any]]] = None,
) -> str:
    """Return the exact byte string that is hashed, for debugging and tests.

    Kept public on purpose: when two rows unexpectedly share an id, the only
    useful question is what their serialised keys were, and a developer should
    not have to reimplement this to find out.
    """
    row = _with_source_defaults(row)
    if not _normalise_text(row.get("Phage_ID")):
        raise InteractionKeyError("Phage_ID is required to form an interaction key")
    if not _normalise_text(row.get("Source_DB")):
        raise InteractionKeyError("Source_DB is required to form an interaction key")

    parts = [_component(row, field) for field in INTERACTION_KEY_FIELDS]

    # Conditions are sorted so that the order they were listed in does not
    # change the id: two antibiotics in one test are one interaction however the
    # spreadsheet happened to order its rows.
    tokens = sorted(_condition_token(c) for c in (conditions or ()))
    parts.append(str(len(tokens)))
    parts.extend(tokens)
    return _SEPARATOR.join(parts)


def _with_source_defaults(row: Mapping[str, Any]) -> dict:
    """Default the entity sources to the row's own source.

    This is what keeps the five-column ``metadata.csv`` working: a source that
    owns its phages and hosts never writes these columns, and they resolve to
    its own name.
    """
    resolved = dict(row)
    own = _normalise_text(resolved.get("Source_DB"))
    for field in ("Phage_Source_DB", "Host_Source_DB"):
        # ``_normalise_source``, not ``_normalise_text``: an explicit ``none``
        # is a declaration and must not be defaulted away.
        if not _normalise_source(resolved.get(field)):
            resolved[field] = own
    return resolved


def compute_interaction_id(
    row: Mapping[str, Any],
    conditions: Optional[Iterable[Mapping[str, Any]]] = None,
    length: int = ID_LENGTH,
) -> str:
    """Compute the deterministic ``Interaction_ID`` for one observation.

    Args:
        row: the interaction's fields. Only those in
            :data:`INTERACTION_KEY_FIELDS` are read; anything else is ignored,
            so a whole ``metadata.csv`` row can be passed unchanged. A
            non-empty ``Interaction_ID`` in the mapping is honoured as a
            user-supplied override and returned as given - a laboratory with a
            LIMS already has an id and joining to it is worth more than ours.
        conditions: the conditions attached to this interaction, if any. A
            different dose is a different interaction.
        length: hex characters to keep. Do not change it for stored data.

    Returns:
        A lowercase hex string, or the user-supplied override.

    Raises:
        InteractionKeyError: if ``Phage_ID`` or ``Source_DB`` is missing.
    """
    supplied = _normalise_text(row.get("Interaction_ID"))
    if supplied:
        return supplied
    serialised = serialise_interaction_key(row, conditions)
    digest = hashlib.sha256(serialised.encode("utf-8")).hexdigest()
    return digest[:length]


def partially_populated_key_fields(
    rows: Sequence[Mapping[str, Any]],
    fields: Iterable[str] = ("assay", "model_system", "host_state", "replicate"),
) -> list[str]:
    """Return key fields that some rows set and others leave empty.

    A half-populated key field splits one source across two key spaces without
    any error: rows carrying ``model_system`` hash in one space, rows missing it
    in another, and a reader sees two sets of interactions that should have been
    comparable. A source that omits a column entirely is fine - that is the
    five-column case - so only a *partial* column is reported.

    Returns the offending field names, so a validator can name them.
    """
    offenders = []
    for field in fields:
        present = [field in row for row in rows]
        if not any(present):
            continue
        filled = sum(1 for row in rows if _normalise_text(row.get(field)))
        if 0 < filled < len(rows):
            offenders.append(field)
    return offenders
