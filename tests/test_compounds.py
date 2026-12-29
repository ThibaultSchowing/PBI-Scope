"""Identifying an antibiotic and normalising its dose, without a chemistry library.

Two questions that look trivial and are not: *which molecule is this*, and *how
much of it*. Both have a wrong answer that looks right — keying on a name, which
does not join across laboratories, and treating `µg/mL` and `mg/L` as different
concentrations, which they are not.

The tests marked MUTATION in their docstrings have been run against the mutation
they name and observed to fail.
"""

from __future__ import annotations

import pytest

from pbi.compounds import (
    CompoundKeyError,
    NAME_KEY_PREFIX,
    compound_key,
    dose_unit_family,
    is_inchikey,
    joins_across_sources,
    normalise_dose,
    slugify_compound_name,
)

# Ciprofloxacin, as retrieved from PubChem CID 2764 by
# scripts/fetch_compound_seed.py. Used as a shape example only.
CIPROFLOXACIN = "MYSWGUAQZAJSOK-UHFFFAOYSA-N"


class TestInChIKeyShape:
    def test_a_real_key_is_accepted(self):
        assert is_inchikey(CIPROFLOXACIN)

    @pytest.mark.parametrize(
        "value",
        [
            "",
            None,
            "ciprofloxacin",
            "85721-33-1",                       # a CAS number
            "C1CC1N2C=C(C(=O)C3=CC(=C(C=C32)N4CCNCC4)F)C(=O)O",  # SMILES
            "MYSWGUAQZAJSOK-UHFFFAOYSA",        # third block missing
            "MYSWGUAQZAJSO-UHFFFAOYSA-N",       # first block 13 characters
            "MYSWGUAQZAJSOKK-UHFFFAOYSA-N",     # first block 15
            "myswguaqzajsok-uhffffaoysa-n",     # lower case is not a key as stored
        ],
    )
    def test_the_realistic_mistakes_are_rejected(self, value):
        """Each of these has been pasted into an identifier column by someone."""
        assert not is_inchikey(value)

    def test_a_lower_case_key_is_accepted_when_resolving(self):
        """Shape is checked after upper-casing, so a key typed in lower case works.

        ``is_inchikey`` reports on the value as stored, which is upper case by
        convention; ``compound_key`` normalises first, because rejecting a
        laboratory's own identifier over its case would be absurd.
        """
        key, key_type = compound_key(name="cipro", inchikey=CIPROFLOXACIN.lower())
        assert key == CIPROFLOXACIN and key_type == "inchikey"


class TestCompoundKey:
    def test_an_inchikey_wins_over_the_name(self):
        key, key_type = compound_key(name="cipro", inchikey=CIPROFLOXACIN)
        assert (key, key_type) == (CIPROFLOXACIN, "inchikey")

    def test_a_name_alone_is_keyed_as_a_name(self):
        key, key_type = compound_key(name="Ciprofloxacin")
        assert (key, key_type) == ("name:ciprofloxacin", "name")

    def test_a_malformed_inchikey_is_an_error_not_a_silent_fallback(self):
        """MUTATION: fall back to the name instead of raising, and this fails.

        Falling back would be the friendlier behaviour and the wrong one. A
        value in the InChIKey column is a claim that the compound is identified
        by structure; silently keying it by name instead would leave a dataset
        that *looks* joinable and is not, with nothing anywhere saying so.
        """
        with pytest.raises(CompoundKeyError) as caught:
            compound_key(name="ciprofloxacin", inchikey="not-a-key")
        assert "InChIKey" in str(caught.value)
        assert "name" in str(caught.value), "the message must say what to do instead"

    def test_a_compound_with_neither_is_refused(self):
        with pytest.raises(CompoundKeyError):
            compound_key(name="  ", inchikey=None)

    @pytest.mark.parametrize(
        "written,slug",
        [
            ("Ciprofloxacin", "ciprofloxacin"),
            ("  ciprofloxacin  ", "ciprofloxacin"),
            ("CIPROFLOXACIN", "ciprofloxacin"),
            ("Nalidixic acid", "nalidixic-acid"),
            ("polymyxin B", "polymyxin-b"),
            ("Mitomycin C", "mitomycin-c"),
            ("trimethoprim/sulfamethoxazole", "trimethoprim-sulfamethoxazole"),
            ("β-lactam", "lactam"),
        ],
    )
    def test_names_reduce_to_a_stable_slug(self, written, slug):
        assert slugify_compound_name(written) == slug

    def test_accents_do_not_make_a_second_compound(self):
        """A name typed with and without accents is one name, not two."""
        assert slugify_compound_name("céfalexine") == slugify_compound_name("cefalexine")

    def test_a_name_key_declares_that_it_does_not_join(self):
        """MUTATION: return True unconditionally and this fails.

        The distinction is the whole point of having two key types, and it has
        to be answerable in code rather than only in prose, because any analysis
        pooling compounds across laboratories needs to ask it.
        """
        assert joins_across_sources(CIPROFLOXACIN)
        assert not joins_across_sources("name:ciprofloxacin")
        assert NAME_KEY_PREFIX == "name:"


class TestDoseNormalisation:
    @pytest.mark.parametrize(
        "value,unit,expected",
        [
            (1.0, "mg/L", 1.0),
            (1.0, "mg/l", 1.0),
            (1.0, "µg/mL", 1.0),      # MICRO SIGN, U+00B5
            (1.0, "μg/mL", 1.0),  # GREEK SMALL LETTER MU, U+03BC
            (1.0, "ug/mL", 1.0),
            (1.0, "mcg/mL", 1.0),
            (1.0, "µg / mL", 1.0),
            (500.0, "ng/mL", 0.5),
            (2.0, "mg/mL", 2000.0),
            (2.0, "g/L", 2000.0),
            (250.0, "µg/L", 0.25),
        ],
    )
    def test_the_mass_per_volume_family_converts_exactly(self, value, unit, expected):
        """MUTATION: drop the micro-sign folding and the two µ cases fail.

        ⚠️ This is the case that nearly shipped broken. NFKD maps U+00B5 MICRO
        SIGN to U+03BC GREEK SMALL LETTER MU, not to ASCII ``u``, so ``µg/mL``
        folded to ``μg/ml`` and matched no table entry - and a test written with
        ASCII ``ug/mL`` passed throughout. Every microgram dose in a real file
        would have come back unconvertible.
        """
        assert normalise_dose(value, unit) == pytest.approx(expected)

    def test_a_string_value_is_accepted(self):
        assert normalise_dose("0.5", "mg/L") == pytest.approx(0.5)

    def test_a_molar_dose_needs_a_molecular_weight(self):
        """And returns None without one rather than guessing.

        331.3 g/mol is ciprofloxacin, from the seed table.
        """
        assert normalise_dose(1.0, "µM", molecular_weight=331.3) == pytest.approx(0.3313)
        assert normalise_dose(1.0, "µM") is None
        assert normalise_dose(1.0, "mM", molecular_weight=331.3) == pytest.approx(331.3)
        assert normalise_dose(1.0, "nM", molecular_weight=331.3) == pytest.approx(0.0003313)

    def test_a_nonsensical_molecular_weight_is_not_used(self):
        for weight in (0, -1, float("nan"), float("inf"), "heavy"):
            assert normalise_dose(1.0, "µM", molecular_weight=weight) is None

    @pytest.mark.parametrize("unit", ["1/2 MIC", "MIC", "xMIC", "%", "fold"])
    def test_a_relative_dose_has_no_concentration(self, unit):
        """`1/2 MIC` is how a sublethal dose is normally stated, not a defect.

        The MIC it is relative to is a property of the strain and is usually not
        reported beside it, so there is nothing to convert. It belongs in
        ``Dose_Qualifier`` with ``Dose_mg_L`` left NULL.
        """
        assert normalise_dose(0.5, unit) is None

    @pytest.mark.parametrize(
        "value,unit",
        [(None, "mg/L"), ("", "mg/L"), ("about ten", "mg/L"), (1.0, ""), (1.0, None),
         (float("nan"), "mg/L"), (float("inf"), "mg/L"), (1.0, "furlongs/fortnight")],
    )
    def test_everything_unconvertible_returns_none_rather_than_raising(self, value, unit):
        """None means "not comparable as a concentration", never "invalid".

        The verbatim value and unit are always kept beside it, so returning None
        loses nothing; raising would refuse a row over a unit we simply do not
        know how to convert.
        """
        assert normalise_dose(value, unit) is None

    @pytest.mark.parametrize(
        "unit,family",
        [
            ("mg/L", "mass_per_volume"),
            ("µg/mL", "mass_per_volume"),
            ("µM", "molar"),
            ("mM", "molar"),
            ("MIC", "relative"),
            ("%", "relative"),
            ("furlongs/fortnight", "unknown"),
            ("", "unknown"),
        ],
    )
    def test_the_three_reasons_for_none_are_distinguishable(self, unit, family):
        """MUTATION: collapse the families and this fails.

        Only one of the three is a data-quality problem. A caller that cannot
        tell `µM with no molecular weight` from `furlongs/fortnight` has to warn
        about both or neither.
        """
        assert dose_unit_family(unit) == family
