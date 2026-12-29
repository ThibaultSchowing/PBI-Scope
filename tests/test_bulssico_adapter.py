"""Adapter #2 converted end to end, against a miniature of the real workbook.

The real deposit is 803 KB and the three reference genomes are another 4.8 MB,
so the conversion is exercised here against a workbook built in the test with
the *same sheet names, the same column order and the same quirks* as the real
one -- including the trailing space on ``'Ciprofloxacin '`` in ``Fig. 3b; 3c``,
the micro sign in the headers and the empty trailing rows.

What is pinned is the **shape** of the conversion, which is where the mistakes
are: which metric a column becomes, which rows carry a dispersion, which
interactions two sheets share, and that the undeposited host never acquires an
association. The counts of the real deposit are pinned in the adapter's
``expected`` and asserted by the fetch itself.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

openpyxl = pytest.importorskip("openpyxl")

from pbi.datasets import ConversionContext  # noqa: E402
from pbi.datasets import bulssico_pas as adapter  # noqa: E402
from pbi.interaction_id import compute_interaction_id  # noqa: E402
from pbi.private_data import UNSEQUENCED_SOURCE_DB  # noqa: E402

# Two treatments per adsorption sheet plus the untreated control, as the real
# sheets have. ⚠️ The trailing space is deliberate and is the real file's.
SHEETS = {
    "Fig. 1b": (
        ["Plate", "Plaque", "Treatment", "Radius (mm)"],
        [
            [1, 1, "Untreated", 2.56],
            [1, 2, "Untreated", 2.84],
            [2, 1, "Cephalexin 1/2 MIC", 3.41],
            [3, 1, "Ciprofloxacin 1/2 MIC", 3.02],
        ],
    ),
    "Fig. 3b; 3c": (
        ["Strain", "Treatment", "Cell", "Number of adsorbed phages", "cell length (µm)"],
        [
            ["E. coli TD2158 PL4", "Untreated", 1, 2, 3.44],
            ["E. coli TD2158 PL4", "Ciprofloxacin ", 2, 0, 6.11],
            ["E. coli TD2158 PL4", "Cephalexin", 3, 1, 8.02],
            [None, None, None, None, None],
        ],
    ),
    "Fig. 3d": (
        ["Treatment", "Mean phage/cell", "s.e.m."],
        [["Untreated", 0.43, 0.009], ["Ciprofloxacin", 0.73, 0.018],
         ["Cephalexin", 1.12, 0.023]],
    ),
    "Fig. 3e": (
        ["Treatment", "Morphology", "Mean phage/cell", "s.e.m."],
        [["Ciprofloxacin", "Regular-size (< 5.2 µm)", 0.50, 0.020],
         ["Ciprofloxacin", "Filament (> 5.2 µm)", 0.94, 0.029]],
    ),
    "Fig. 3f": (
        ["Treatment", "Morphology", "Mean cell width (µm)", "Mean cell length (µm)",
         "Mean cell surface (µm2)", "mean phage/µm2", "s.e.m."],
        [["Ciprofloxacin", "Filament (> 5.2 µm)", 0.88, 8.41, 23.36, 0.0402, 0.0012]],
    ),
    "Fig. 4b; 4c": (
        ["Strain", "Treatment", "Cell", "Number of adsorbed phages", "Cell length (µm)"],
        [["E. coli MG1655", "Untreated", 1, 0, 3.03],
         ["E. coli MG1655", "Ceftazidime", 2, 3, 9.90]],
    ),
    "Fig. 4d": (
        ["Treatment", "Mean phage/cell", "s.e.m."],
        [["Untreated", 0.12, 0.008], ["Ceftazidime", 0.95, 0.043]],
    ),
    "Fig. 4e": (
        ["Treatment", "Morphology", "Mean phage/cell", "s.e.m."],
        [["Ceftazidime", "Filament (> 5.2 µm)", 1.10, 0.051]],
    ),
    "Fig. 4f": (
        ["Treatment", "Morphology", "Mean cell width (µm)", "Mean cell length (µm)",
         "Mean cell surface (µm2)", "mean phage/µm2", "s.e.m."],
        [["Ceftazidime", "Filament (> 5.2 µm)", 1.09, 13.37, 46.33, 0.0249, 0.0011]],
    ),
    "Fig. 7": (
        ["Treatment", "Time (min)", "PFU/cell", None, None, "Mean", "S.E.M."],
        [
            [None, None, "Replicate 1", "Replicate 2", "Replicate 3", None, None],
            ["Untreated", 15, 1, 1, 1, 1, 0],
            ["Untreated", 30, 0.89, 0.82, 1.11, 0.941, 0.085],
            ["Cephalexin", 15, 71, 68, 70, 1, 0],
        ],
    ),
}


@pytest.fixture(scope="module")
def workbook_path(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("deposit") / adapter.WORKBOOK
    book = openpyxl.Workbook()
    book.remove(book.active)
    for title, (header, rows) in SHEETS.items():
        sheet = book.create_sheet(title)
        sheet.append(header)
        for row in rows:
            sheet.append(row)
    book.save(path)
    return path


@pytest.fixture(scope="module")
def converted(workbook_path, tmp_path_factory):
    """Run the conversion in ``check_only`` mode: no genomes are fetched."""
    out = tmp_path_factory.mktemp("out") / adapter.DATASET_NAME
    counts = adapter.convert(
        ConversionContext(
            dataset=adapter.DATASET, paths={adapter.WORKBOOK: workbook_path},
            out=out, source_db=adapter.DATASET_NAME, check_only=True,
        )
    )
    return counts


@pytest.fixture(scope="module")
def rows(workbook_path, tmp_path_factory, monkeypatch_module=None):
    """The written ``metadata.csv``, with the genome fetch stubbed out."""
    import pbi.datasets as ds

    out = tmp_path_factory.mktemp("written") / adapter.DATASET_NAME
    out.mkdir(parents=True)
    real = ds.fetch_sequence
    ds.fetch_sequence = lambda spec, cache, echo=print: "ACGT" * 10
    adapter.fetch_sequence = ds.fetch_sequence
    try:
        adapter.convert(
            ConversionContext(
                dataset=adapter.DATASET, paths={adapter.WORKBOOK: workbook_path},
                out=out, source_db=adapter.DATASET_NAME, check_only=False,
            )
        )
    finally:
        ds.fetch_sequence = real
        adapter.fetch_sequence = real
    with (out / "metadata.csv").open(newline="", encoding="utf-8") as handle:
        return out, list(csv.DictReader(handle))


class TestTheColumnsBecomeTheRightMetrics:
    def test_one_plaque_is_one_measurement_of_its_radius(self, rows):
        _out, data = rows
        plaques = [row for row in data if row["Metric"] == "plaque_radius"]
        assert len(plaques) == 4
        assert {row["Unit"] for row in plaques} == {"mm"}
        assert plaques[0]["Observation_Index"] == "plate1_plaque1"

    def test_one_cell_yields_two_measurements(self, rows):
        """The case that forced measurements out of the interaction's identity."""
        _out, data = rows
        cell = [
            row for row in data
            if row["Observation_Index"] == "cell1" and row["assay"] == "adsorption_microscopy"
            and row["Host_ID"] == adapter.UNSEQUENCED_HOST
        ]
        assert sorted(row["Metric"] for row in cell) == [
            "adsorbed_phages_per_cell", "cell_length",
        ]

    def test_the_morphometric_dispersion_is_attached_to_one_metric_only(self, rows):
        """MUTATION: attach the s.e.m. to all four and three standard errors are
        invented. The published table gives one, for the last column."""
        _out, data = rows
        morph = [
            row for row in data
            if row["Metric"] in {"cell_width", "cell_surface", "adsorbed_phages_per_um2"}
            and row["host_state"].startswith("Filament")
        ]
        with_sem = {row["Metric"] for row in morph if row["Dispersion"]}
        assert with_sem == {"adsorbed_phages_per_um2"}, sorted(
            (row["Metric"], row["Dispersion"]) for row in morph
        )

    def test_the_growth_curve_timepoint_is_in_hours(self, rows):
        """``Timepoint_h`` is hours; the sheet is minutes."""
        _out, data = rows
        growth = [row for row in data if row["assay"] == "one_step_growth"]
        assert {row["Timepoint_h"] for row in growth} == {"0.25", "0.5"}

    def test_the_growth_curve_keeps_only_its_summary(self, rows):
        """⚠️ Its per-replicate columns are in two different units across the
        three treatments; only the Mean column means one thing throughout."""
        _out, data = rows
        growth = [row for row in data if row["assay"] == "one_step_growth"]
        assert len(growth) == 3
        assert all(row["N"] == "3" and row["Dispersion_Type"] == "SEM" for row in growth)
        assert all(row["replicate"] == "" for row in growth)


class TestTheOrganismsComeFromTheDeclaration:
    def test_figure_four_is_t5_not_hk620(self, rows):
        """⚠️ The sheet names only the strain. Reading the paper is what
        establishes the phage, and guessing it would have been wrong."""
        _out, data = rows
        assert {row["Phage_ID"] for row in data if row["Host_ID"] == "MG1655"} == {"T5"}
        assert {
            row["Phage_ID"] for row in data if row["Host_ID"] == adapter.UNSEQUENCED_HOST
        } == {"HK620"}

    def test_every_panel_records_where_its_organisms_came_from(self):
        for panel in adapter.PANELS:
            assert panel.organism_source, panel.sheet
            assert len(panel.organism_source) > 10, panel.sheet

    def test_the_declared_sheets_and_the_converted_sheets_agree(self, rows):
        """A panel declared but never read would be a silent omission."""
        _out, data = rows
        assays = {row["assay"] for row in data}
        assert assays == {panel.assay for panel in adapter.PANELS}


class TestTheUndepositedHost:
    def test_it_is_declared_rather_than_renamed(self, rows):
        _out, data = rows
        undeposited = [row for row in data if row["Host_ID"] == adapter.UNSEQUENCED_HOST]
        assert undeposited
        assert {row["Host_Source_DB"] for row in undeposited} == {UNSEQUENCED_SOURCE_DB}
        assert {row["Host_ID"] for row in undeposited} != {"unknown"}

    def test_the_sequenced_host_is_not_declared_undeposited(self, rows):
        _out, data = rows
        assert {row["Host_Source_DB"] for row in data if row["Host_ID"] == "MG1655"} == {""}

    def test_only_the_sequenced_host_gets_a_fasta(self, rows):
        out, _data = rows
        assert [path.name for path in sorted((out / "hosts").iterdir())] == ["MG1655.fna"]

    def test_both_phages_are_written(self, rows):
        out, _data = rows
        headers = [
            line.split()[0][1:]
            for line in (out / "phage.fasta").read_text().splitlines()
            if line.startswith(">")
        ]
        assert sorted(headers) == ["HK620", "T5"]


class TestConditions:
    def test_the_trailing_space_does_not_create_a_second_compound(self, rows):
        """⚠️ ``Fig. 3b; 3c`` writes ``'Ciprofloxacin '``; every other sheet does
        not. Keying on the raw string would make two compounds of one."""
        _out, data = rows
        assert {row["Agent"] for row in data} == {"", "cephalexin", "ciprofloxacin", "ceftazidime"}

    def test_an_untreated_row_records_no_condition(self, rows):
        """So that the control is what reaches ``phage_host_associations``: it is
        the row that says this phage infects this host."""
        _out, data = rows
        untreated = [row for row in data if row["Agent"] == ""]
        assert untreated
        assert {row["Condition_Type"] for row in untreated} == {"none"}
        assert {row["Dose_Qualifier"] for row in untreated} == {""}

    def test_every_dose_is_a_qualifier_with_no_number(self, rows):
        """⚠️ The only numeric doses in the deposit are on the one sheet with no
        phage, so this adapter writes no concentration at all. That is not a
        gap in the conversion, it is what a sublethal dose usually looks like."""
        _out, data = rows
        treated = [row for row in data if row["Agent"]]
        assert {row["Dose_Qualifier"] for row in treated} == {"1/2 MIC"}
        assert "Dose_Value" not in data[0]

    def test_an_unknown_treatment_stops_the_conversion(self):
        """Rather than becoming an unlabelled condition nobody notices."""
        with pytest.raises(SystemExit, match="unknown treatment"):
            adapter._treatment("Meropenem 1/4 MIC")


class TestIdentitiesSharedBetweenSheets:
    """The property ``summary_only=`` exists for."""

    def test_a_condition_mean_lands_on_the_same_interaction_as_its_raw_cells(self, rows):
        _out, data = rows

        def identity(row):
            return compute_interaction_id(
                {key: value for key, value in row.items() if value != ""},
                conditions=None,
            )

        raw = [
            row for row in data
            if row["Host_ID"] == adapter.UNSEQUENCED_HOST
            and row["Metric"] == "adsorbed_phages_per_cell"
            and row["Observation_Index"]
        ]
        summary = [
            row for row in data
            if row["Host_ID"] == adapter.UNSEQUENCED_HOST
            and row["Metric"] == "adsorbed_phages_per_cell"
            and not row["Observation_Index"] and not row["host_state"]
        ]
        assert raw and summary
        shared = {identity(row) for row in raw} & {identity(row) for row in summary}
        assert shared, (
            "the mean of a condition no longer shares its interaction with the cells it "
            "is the mean of, so summary_only= has nothing to separate"
        )

    def test_a_subpopulation_mean_is_a_different_interaction(self, rows):
        """It summarises a *state*, not the population, so ``host_state`` makes
        it a distinct experiment -- which is what that column is for."""
        _out, data = rows
        states = {row["host_state"] for row in data if row["host_state"]}
        assert any(state.startswith("Filament") for state in states), states

    def test_the_micro_sign_is_folded_in_the_state(self, rows):
        """U+00B5 normalises to Greek mu, not ASCII 'u'; this project has been
        caught by that once already."""
        _out, data = rows
        states = {row["host_state"] for row in data if row["host_state"]}
        assert all("µ" not in state and "μ" not in state for state in states), states


class TestTheConversionCounts:
    #: Per sheet, so a changed total says which conversion moved.
    PER_SHEET = {
        "Fig. 1b": 4,          # one row per plaque
        "Fig. 3b; 3c": 3 * 2,  # three cells, two metrics each
        "Fig. 3d": 3,
        "Fig. 3e": 2,
        "Fig. 3f": 1 * 4,      # one morphology, four morphometrics
        "Fig. 4b; 4c": 2 * 2,
        "Fig. 4d": 2,
        "Fig. 4e": 1,
        "Fig. 4f": 1 * 4,
        "Fig. 7": 3,           # three timepoints; the sub-header row is not data
    }

    def test_check_only_counts_without_writing(self, converted):
        assert converted["rows"] == sum(self.PER_SHEET.values()) == 33
        assert converted["plaques"] == self.PER_SHEET["Fig. 1b"]
        assert converted["phages"] == 2 and converted["hosts"] == 2
        assert converted["unsequenced_hosts"] == 1
        assert converted["compounds"] == 3
        assert converted["metrics"] == 7

    def test_a_summary_row_is_one_that_carries_a_dispersion(self, converted):
        summaries = sum(
            self.PER_SHEET[sheet]
            for sheet in ("Fig. 3d", "Fig. 3e", "Fig. 4d", "Fig. 4e", "Fig. 7")
        )
        # The morphometric sheets contribute one summary row each, not four:
        # only the last of their four metrics carries the published s.e.m.
        assert converted["summary_rows"] == summaries + 2 == 13

    def test_the_empty_trailing_rows_are_dropped(self, rows):
        """⚠️ Several real sheets carry 8 to 27 entirely empty trailing rows,
        which openpyxl reports as rows. ``Fig. 3b; 3c`` carries one here, and
        counting it would add two measurements for a cell that does not exist."""
        _out, data = rows
        cells = {
            row["Observation_Index"] for row in data
            if row["assay"] == "adsorption_microscopy"
            and row["Host_ID"] == adapter.UNSEQUENCED_HOST and row["Observation_Index"]
        }
        assert cells == {"cell1", "cell2", "cell3"}, cells
        assert "cellNone" not in cells
