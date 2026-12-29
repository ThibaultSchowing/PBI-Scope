"""
Tests for the deterministic interaction identity (``pbi.interaction_id``).

The id is written into stored data and is pointed at by later work, so it cannot
change once issued. These tests are therefore the contract, not a smoke check.

The ones that matter most, and would pass trivially if the feature were absent,
are marked MUTATION in their docstring: each names the change that must make it
fail. They were verified by making that change.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from pbi.interaction_id import (  # noqa: E402
    _SEPARATOR,
    CONDITION_KEY_FIELDS,
    ID_LENGTH,
    INTERACTION_KEY_FIELDS,
    InteractionKeyError,
    compute_interaction_id,
    partially_populated_key_fields,
    serialise_interaction_key,
)


def row(**overrides):
    """A minimal valid interaction row, with overrides."""
    base = {
        "Phage_ID": "T5",
        "Host_ID": "MG1655",
        "Host_name": "Escherichia coli MG1655",
        "Source_DB": "lab_pas",
        "interaction": "infection",
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------
# Determinism
# --------------------------------------------------------------------------

def test_id_is_stable_across_calls():
    assert compute_interaction_id(row()) == compute_interaction_id(row())


#: ⚠️ Frozen input for the pinned digest, deliberately **not** the shared
#: ``row()`` fixture. Renaming anything in that fixture - which happened once,
#: when an example source was renamed - changes the digest without anything
#: being wrong with the hashing, and then the docstring below is false and the
#: failure teaches the wrong lesson. Nothing may edit this dict.
PINNED_KEY = {
    "Source_DB": "pinned_source",
    "Phage_ID": "PIN_P1",
    "Host_ID": "PIN_H1",
    "interaction": "infection",
    "assay": "plaque_assay",
    "model_system": "in_vitro",
    "host_state": "lawn",
    "replicate": "1",
    "MOI": 0.1,
    "Timepoint_h": 6.0,
}


def test_id_is_stable_against_a_known_digest():
    """Pin the digest. If this fails, stored ids have been invalidated.

    A change here is never a test to update: it means the key, its order, the
    separator or a normalisation rule changed, and every id ever issued is now
    different. That is a release with a migration, not a passing build.
    """
    assert compute_interaction_id(PINNED_KEY) == "3fa80806703ff10a4f242952"


def test_id_length_and_alphabet():
    value = compute_interaction_id(row())
    assert len(value) == ID_LENGTH
    assert all(c in "0123456789abcdef" for c in value)


def test_ignores_fields_outside_the_key():
    """A whole metadata.csv row can be passed unchanged."""
    assert compute_interaction_id(row()) == compute_interaction_id(
        row(Host_name="something else", notes="free text", effect="lysis")
    )


# --------------------------------------------------------------------------
# The cross-source collision: the reason the key changed
# --------------------------------------------------------------------------

def test_same_phage_id_in_two_referenced_sources_does_not_collide():
    """MUTATION: remove Phage_Source_DB from INTERACTION_KEY_FIELDS and this fails.

    Two phages that share an accession but live in different sources, tested
    identically by one laboratory, must be two interactions. This is the bug
    that joining on ``Phage_ID`` alone produced at scale: 41,849 spurious rows.
    """
    a = compute_interaction_id(row(Phage_Source_DB="lab_panel_one"))
    b = compute_interaction_id(row(Phage_Source_DB="lab_panel_two"))
    assert a != b


def test_same_host_id_in_two_referenced_sources_does_not_collide():
    a = compute_interaction_id(row(Host_Source_DB="lab_panel_one"))
    b = compute_interaction_id(row(Host_Source_DB="lab_panel_two"))
    assert a != b


def test_entity_sources_default_to_the_rows_own_source():
    """The five-column row and the fully-qualified row agree.

    This is what keeps every existing source unaffected: a source that owns its
    entities never writes these columns.
    """
    implicit = compute_interaction_id(row())
    explicit = compute_interaction_id(
        row(Phage_Source_DB="lab_pas", Host_Source_DB="lab_pas")
    )
    assert implicit == explicit


def test_blank_entity_source_is_treated_as_absent():
    for blank in ("", "   ", None, "nan"):
        assert compute_interaction_id(row(Phage_Source_DB=blank)) == compute_interaction_id(row())


# --------------------------------------------------------------------------
# model_system in the key
# --------------------------------------------------------------------------

def test_model_system_distinguishes_interactions():
    """The same phage and host in a dish and in a rat are two results."""
    assert compute_interaction_id(row(model_system="in_vitro")) != compute_interaction_id(
        row(model_system="rat")
    )


def test_absent_model_system_matches_the_five_column_row():
    """A metadata.csv with no model_system column hashes as it did before."""
    assert compute_interaction_id(row()) == compute_interaction_id(row(model_system=""))


@pytest.mark.parametrize("field", ["interaction", "assay", "replicate", "host_state"])
def test_every_textual_key_field_distinguishes(field):
    assert compute_interaction_id(row(**{field: "one"})) != compute_interaction_id(
        row(**{field: "two"})
    )


def test_readout_is_not_in_the_key():
    """A different readout is a different *measurement* of the same experiment.

    If this ever fails, someone has widened the key; read the rule in the module
    docstring before accepting it.
    """
    assert "Readout" not in INTERACTION_KEY_FIELDS
    assert "Metric" not in INTERACTION_KEY_FIELDS


# --------------------------------------------------------------------------
# Numeric normalisation
# --------------------------------------------------------------------------

@pytest.mark.parametrize("a,b", [(1, 1.0), (1, "1"), (1.0, " 1.0 "), (0.001, "0.001")])
def test_equal_numbers_give_equal_ids(a, b):
    """The same experiment typed two ways is one interaction."""
    assert compute_interaction_id(row(MOI=a)) == compute_interaction_id(row(MOI=b))


def test_different_numbers_give_different_ids():
    assert compute_interaction_id(row(MOI=0.001)) != compute_interaction_id(row(MOI=0.01))


@pytest.mark.parametrize("empty", [None, "", "   ", "nan", "NaN", float("nan")])
def test_empty_numbers_are_absent_not_zero(empty):
    """An unrecorded MOI must not read as MOI = 0."""
    assert compute_interaction_id(row(MOI=empty)) == compute_interaction_id(row())
    assert compute_interaction_id(row(MOI=empty)) != compute_interaction_id(row(MOI=0))


def test_unparseable_number_is_kept_rather_than_dropped():
    """A user who wrote "~0.001" meant something; dropping it would merge rows."""
    assert compute_interaction_id(row(MOI="~0.001")) != compute_interaction_id(row())
    assert compute_interaction_id(row(MOI="~0.001")) != compute_interaction_id(row(MOI="~0.01"))


def test_infinite_number_is_refused():
    with pytest.raises(InteractionKeyError):
        compute_interaction_id(row(MOI=float("inf")))


# --------------------------------------------------------------------------
# Text normalisation and escaping
# --------------------------------------------------------------------------

def test_whitespace_is_normalised():
    assert compute_interaction_id(row(interaction="  no   infection ")) == compute_interaction_id(
        row(interaction="no infection")
    )


def test_case_is_preserved_in_identifiers():
    """Identifiers are case-sensitive; folding them would merge distinct phages."""
    assert compute_interaction_id(row(Phage_ID="t5")) != compute_interaction_id(row(Phage_ID="T5"))


def test_no_component_can_contain_the_separator():
    """MUTATION: drop the whitespace collapsing in ``_normalise_text`` and this fails.

    This is the invariant the whole serialisation rests on, and it is worth being
    exact about what enforces it. The separator is ``\\x1f``, which Python's
    ``re`` treats as whitespace, so ``_normalise_text`` has already replaced it
    with a space before any component is joined. An escaping pass on top would be
    unreachable - an earlier draft of this module shipped one anyway, with a test
    that claimed to verify it and silently could not.

    So the test asserts the property directly: feed separators into every field
    and check none survives into the serialised key.
    """
    nasty = "a\x1fb\x1cc\x1dd\x1ee\nf\rg"
    serialised = serialise_interaction_key(
        row(Phage_ID=nasty, Host_ID=nasty, Source_DB="lab", interaction=nasty,
            Phage_Source_DB=nasty, Host_Source_DB=nasty),
        [{"Condition_Type": nasty, "Agent": nasty, "Target": nasty}],
    )
    # Joining N parts yields N-1 separators. The parts here are the interaction
    # fields, the condition count, and one condition token; the token itself
    # holds len(CONDITION_KEY_FIELDS)-1 separators of its own. Any separator
    # surviving normalisation would push this over.
    expected = (len(INTERACTION_KEY_FIELDS) + 2 - 1) + (len(CONDITION_KEY_FIELDS) - 1)
    assert serialised.count(_SEPARATOR) == expected
    # And the characters themselves are gone, replaced by spaces.
    assert "\x1f" not in serialised.replace(_SEPARATOR, "")


def test_separator_cannot_migrate_across_a_field_boundary():
    """Two rows whose fields differ must not serialise to the same string.

    ``("a\\x1fb", "T5")`` and ``("a", "b\\x1fT5")`` would both join to
    ``a\\x1fb\\x1fT5`` if a separator could survive normalisation. It cannot, so
    they instead collapse to ``a b`` / ``T5`` and ``a`` / ``b T5`` - still
    distinct, which is what matters.
    """
    left = compute_interaction_id(row(Phage_Source_DB="a\x1fb", Phage_ID="T5"))
    right = compute_interaction_id(row(Phage_Source_DB="a", Phage_ID="b\x1fT5"))
    assert left != right


def test_field_boundaries_cannot_be_shifted():
    """Moving a character across a boundary must change the id."""
    a = compute_interaction_id(row(Phage_ID="T5x", Host_ID="MG1655"))
    b = compute_interaction_id(row(Phage_ID="T5", Host_ID="xMG1655"))
    assert a != b


def test_unicode_is_normalised_to_nfc():
    composed = "Pseudomonas aeruginosa Ré1"
    decomposed = "Pseudomonas aeruginosa Ré" + "1"
    assert compute_interaction_id(row(Host_name=composed, interaction=composed)) == (
        compute_interaction_id(row(Host_name=decomposed, interaction=decomposed))
    )


# --------------------------------------------------------------------------
# Conditions
# --------------------------------------------------------------------------

def test_a_condition_changes_the_id():
    plain = compute_interaction_id(row())
    treated = compute_interaction_id(
        row(), [{"Condition_Type": "compound", "Agent": "ciprofloxacin", "Dose_Value": 15,
                 "Dose_Unit": "ng/mL"}]
    )
    assert plain != treated


def test_a_different_dose_is_a_different_interaction():
    """A dose-response curve is many interactions, one per dose."""
    def at(dose):
        return compute_interaction_id(
            row(), [{"Condition_Type": "compound", "Agent": "ciprofloxacin",
                     "Dose_Value": dose, "Dose_Unit": "ng/mL"}]
        )
    assert at(5) != at(15) != at(30)
    assert len({at(5), at(15), at(30)}) == 3


def test_condition_order_does_not_matter():
    """Two antibiotics in one test are one interaction, however the sheet ordered them."""
    cipro = {"Condition_Type": "compound", "Agent": "ciprofloxacin", "Dose_Value": 15}
    cefta = {"Condition_Type": "compound", "Agent": "ceftazidime", "Dose_Value": 2}
    assert compute_interaction_id(row(), [cipro, cefta]) == compute_interaction_id(
        row(), [cefta, cipro]
    )


def test_three_antibiotics_differ_from_two():
    agents = [{"Condition_Type": "compound", "Agent": name} for name in
              ("chloramphenicol", "imipenem", "cefotaxime")]
    assert compute_interaction_id(row(), agents) != compute_interaction_id(row(), agents[:2])


def test_duplicate_conditions_are_not_collapsed():
    """Sorting the condition tokens must not let two identical conditions look like one.

    Note what this does *not* test: it passes with the count component removed,
    because repeating a token already changes the joined string. The count is
    covered by ``test_serialised_key_has_one_field_per_declared_component``,
    which does fail without it. An earlier docstring here claimed otherwise.
    """
    one = [{"Condition_Type": "compound", "Agent": "ciprofloxacin"}]
    two = one * 2
    assert compute_interaction_id(row(), one) != compute_interaction_id(row(), two)


def test_genetic_condition_target_is_in_the_key():
    def knockdown(target):
        return compute_interaction_id(
            row(), [{"Condition_Type": "genetic", "Agent": "anhydrotetracycline",
                     "Target": target, "Dose_Value": 30, "Dose_Unit": "ng/mL"}]
        )
    assert knockdown("ftsZ") != knockdown("mreB")


def test_derived_dose_is_not_in_the_key():
    """Dose_mg_L is derived, so the id must not depend on whether it was resolvable.

    Otherwise an id would change the day a molecular weight became available.
    """
    assert "Dose_mg_L" not in CONDITION_KEY_FIELDS
    base = {"Condition_Type": "compound", "Agent": "ciprofloxacin", "Dose_Value": 15,
            "Dose_Unit": "ng/mL"}
    assert compute_interaction_id(row(), [base]) == compute_interaction_id(
        row(), [dict(base, Dose_mg_L=0.015)]
    )


def test_no_conditions_and_empty_conditions_agree():
    assert compute_interaction_id(row()) == compute_interaction_id(row(), [])


# --------------------------------------------------------------------------
# Override and refusal
# --------------------------------------------------------------------------

def test_user_supplied_id_wins():
    """A laboratory with a LIMS already has an id; joining to it is worth more."""
    assert compute_interaction_id(row(Interaction_ID="LIMS-00417")) == "LIMS-00417"


def test_blank_user_supplied_id_is_ignored():
    for blank in ("", "   ", None):
        assert compute_interaction_id(row(Interaction_ID=blank)) == compute_interaction_id(row())


@pytest.mark.parametrize("missing", ["Phage_ID", "Source_DB"])
def test_missing_required_component_is_refused(missing):
    bad = row()
    del bad[missing]
    with pytest.raises(InteractionKeyError, match=missing):
        compute_interaction_id(bad)


# --------------------------------------------------------------------------
# Serialisation, kept public for debugging
# --------------------------------------------------------------------------

def test_serialised_key_is_inspectable():
    serialised = serialise_interaction_key(row())
    assert "T5" in serialised and "MG1655" in serialised and "lab_pas" in serialised


def test_serialised_key_has_one_field_per_declared_component():
    """Guards the list against a silent addition."""
    serialised = serialise_interaction_key(row())
    # components + the condition count, with no conditions
    assert serialised.count("\x1f") == len(INTERACTION_KEY_FIELDS)


# --------------------------------------------------------------------------
# Partially populated key fields
# --------------------------------------------------------------------------

def test_absent_column_is_not_reported():
    """The five-column case is fine: omitting a column entirely is legitimate."""
    assert partially_populated_key_fields([row(), row()]) == []


def test_fully_populated_column_is_not_reported():
    rows = [row(model_system="rat"), row(model_system="mouse")]
    assert partially_populated_key_fields(rows) == []


def test_half_populated_column_is_reported():
    """MUTATION: return [] unconditionally and this fails.

    Half a column splits one source across two key spaces with no error at all.
    """
    rows = [row(model_system="rat"), row(model_system="")]
    assert "model_system" in partially_populated_key_fields(rows)


def test_several_half_populated_columns_are_all_reported():
    rows = [row(model_system="rat", assay="time_kill"), row(model_system="", assay="")]
    found = partially_populated_key_fields(rows)
    assert "model_system" in found and "assay" in found
