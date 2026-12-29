"""Adapter #2: phage--antibiotic synergy, measured plaque by plaque and cell by cell.

The first public phage--antibiotic synergy dataset this project ingests, and the
one the release's whole interaction schema was designed against. It is **CC0**,
so unlike most of the literature it may be used without a redistribution
constraint -- though, like every adapter here, nothing is copied into this
repository.

    Bulssico, J., Papukashvili, I., Espinosa, L., Gandon, S., & Ansaldi, M.
    (2023). Phage-antibiotic synergy: Cell filamentation is a key driver of
    successful phage predation. PLoS Pathogens, 19(9), e1011602.
    doi:10.1371/journal.ppat.1011602

What it exercises that the *Klebsiella* panel cannot:

* **raw per-observation rows** -- 1,556 individual lysis plaques and 16,429
  individual cells, each an ``Observation_Index`` against one interaction;
* **two metrics on one observation** -- adsorbed phages *and* cell length for
  the same cell, which is the case that forced measurements out of the
  interaction's identity;
* **summary rows beside the raw rows they summarise**, with a dispersion and
  (for most sheets) no N, so ``summary_only=True`` has something to separate;
* **a relative dose** -- every antibiotic here is at ``1/2 MIC``, which has no
  concentration at all and is the standard way to state a sublethal dose;
* **``host_state``** -- ``Filament (> 5.2 um)`` against
  ``Regular-size (< 5.2 um)``, a column shipped before this data was read;
* **a host with no genome** -- *E. coli* TD2158 PL4 is not deposited anywhere,
  which is why ``Host_Source_DB: none`` exists.

⚠️ **Most sheets do not name their organisms; the paper does.** Only four of the
twenty name a strain and only one names a phage, so the phage and host of every
sheet below are transcribed from the figure legends of the paper, not read out
of the file. :data:`PANELS` records that per sheet, because a mapping taken from
prose is a different kind of fact from a mapping read out of a column, and the
one correction it produced is instructive: **Figure 4 is phage T5, not HK620**.

⚠️ **Four sheets are deliberately not ingested, and one of the reasons is
uncomfortable.** See :data:`OMITS`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from . import (
    ConversionContext,
    Dataset,
    FileSpec,
    SequenceSpec,
    fetch_sequence,
    register,
    write_fasta,
    write_metadata,
)

ZENODO_RECORD = "8309868"
WORKBOOK = "Datafile_01092023.xlsx"

#: Reference genomes. Every accession was resolved against NCBI rather than
#: recalled, and each is pinned by the length and checksum of its sequence.
#: ⚠️ HK620 is **GenBank only**: there is no RefSeq record for it.
SEQUENCES = {
    "HK620": SequenceSpec("AF335538", "Bacteriophage HK620", 38297,
                          "2e31993e095a75410f91e77be520a7ca", "phage"),
    "T5": SequenceSpec("NC_005859", "Enterobacteria phage T5", 121750,
                       "3680f4c8ba9e8011fb58da115f7f704f", "phage"),
    "MG1655": SequenceSpec("NC_000913", "Escherichia coli K-12 MG1655", 4641652,
                           "482a2b04485ec8c4b5f4eaba2c2002da", "host"),
}

#: The host that is not deposited anywhere. ``assembly``, ``nuccore`` and
#: ``biosample`` each return zero hits for it, which is not a search to retry:
#: the strain simply is not there. It is recorded with ``Host_Source_DB: none``,
#: so the experiments on it exist in the database and form no association.
UNSEQUENCED_HOST = "TD2158_PL4"
UNSEQUENCED_HOST_NAME = "Escherichia coli TD2158 PL4"


@dataclass(frozen=True)
class Panel:
    """One figure panel: which organisms it used, and where that came from."""

    sheet: str
    phage: str
    host: str
    host_name: str
    assay: str
    #: ``data`` when the sheet names the organism in a column, otherwise the
    #: figure legend it was transcribed from. §6.5 of the design: a transcribed
    #: fact is not a downloaded one and must not look like one.
    organism_source: str


#: ⚠️ Transcribed from the figure legends of doi:10.1371/journal.ppat.1011602,
#: read 2026-12-29. The *host* of the two large sheets is independently
#: confirmed by their own ``Strain`` column; everything else rests on the paper.
PANELS: Tuple[Panel, ...] = (
    Panel("Fig. 1b", "HK620", UNSEQUENCED_HOST, UNSEQUENCED_HOST_NAME,
          "plaque_assay", "Fig 1a legend names HK620 and TD2158 PL4"),
    Panel("Fig. 3b; 3c", "HK620", UNSEQUENCED_HOST, UNSEQUENCED_HOST_NAME,
          "adsorption_microscopy", "Fig 3a legend; host also in the sheet's Strain column"),
    Panel("Fig. 3d", "HK620", UNSEQUENCED_HOST, UNSEQUENCED_HOST_NAME,
          "adsorption_microscopy", "Fig 3 legend"),
    Panel("Fig. 3e", "HK620", UNSEQUENCED_HOST, UNSEQUENCED_HOST_NAME,
          "adsorption_microscopy", "Fig 3 legend"),
    Panel("Fig. 3f", "HK620", UNSEQUENCED_HOST, UNSEQUENCED_HOST_NAME,
          "adsorption_microscopy", "Fig 3 legend"),
    Panel("Fig. 4b; 4c", "T5", "MG1655", "Escherichia coli K-12 MG1655",
          "adsorption_microscopy", "Fig 4a legend names T5; host also in the sheet"),
    Panel("Fig. 4d", "T5", "MG1655", "Escherichia coli K-12 MG1655",
          "adsorption_microscopy", "Fig 4 legend"),
    Panel("Fig. 4e", "T5", "MG1655", "Escherichia coli K-12 MG1655",
          "adsorption_microscopy", "Fig 4 legend"),
    Panel("Fig. 4f", "T5", "MG1655", "Escherichia coli K-12 MG1655",
          "adsorption_microscopy", "Fig 4 legend"),
    Panel("Fig. 7", "HK620", UNSEQUENCED_HOST, UNSEQUENCED_HOST_NAME,
          "one_step_growth", "Fig 7 legend names HK620 and TD2158 PL4"),
)

PANEL_BY_SHEET = {panel.sheet: panel for panel in PANELS}

#: What is left out, and why. Printed by ``pbi datasets show``: a reader
#: comparing the row count against the paper is owed the reason.
OMITS: Tuple[Tuple[str, str], ...] = (
    ("Fig. 1c, 2a, 2b, 2c (160 rows, ~130 time columns each)",
     "wide time-course growth curves. Converting them needs the wide-to-long step "
     "that is planned but not in this release; the schema would hold them unchanged"),
    ("Fig. 5b, 5c (54 rows: MOI series)",
     "the phage is a reporter strain carrying a genomic insertion "
     "(HK620 hkcEF::P_rrnB-gfp) with no deposited genome of its own. Recording it as "
     "HK620 would attribute the measurements to a sequence that is not the one assayed. "
     "This is the phage-side counterpart of the undeposited host, and it is the one case "
     "the schema deliberately refuses: a phage with no sequence is a row with nothing in it. "
     "⚠️ It costs the only MOI series in the dataset"),
    ("Fig. 6b (49 rows)",
     "the phage is T7::parS, an engineered derivative with no deposited genome"),
    ("Fig. 10a (9 rows), Fig. 10c (1,820 rows)",
     "the paper does not name the bacterial strain in either legend. Inferring it would be "
     "a guess written into a database as a fact"),
    ("Fig. 10b (30 rows: the only numeric doses in the dataset, 2.5-20 ng/mL)",
     "an antibiotic-only dose-response with no phage at all. An interaction is a phage and a "
     "host, so the schema has no row for it. ⚠️ Consequently every dose this adapter writes is "
     "the qualifier '1/2 MIC' with no concentration"),
    ("Fig. 7's per-replicate columns (108 values)",
     "the three treatments' raw columns are in two different units -- untreated and "
     "ciprofloxacin are already relative to the 15 min timepoint, cephalexin is absolute "
     "PFU -- while the Mean column is relative throughout. Only the summary is ingested, "
     "so the stored metric means one thing"),
)

#: Treatment label -> (compound, dose qualifier). ⚠️ ``Fig. 3b; 3c`` writes
#: ``'Ciprofloxacin '`` with a trailing space while every other sheet writes it
#: without; keying a dictionary on the raw string would silently create two
#: compounds, so the label is stripped and lowercased first.
TREATMENTS = {
    "untreated": (None, None),
    "cephalexin": ("cephalexin", "1/2 MIC"),
    "ciprofloxacin": ("ciprofloxacin", "1/2 MIC"),
    "ceftazidime": ("ceftazidime", "1/2 MIC"),
    "cephalexin 1/2 mic": ("cephalexin", "1/2 MIC"),
    "ciprofloxacin 1/2 mic": ("ciprofloxacin", "1/2 MIC"),
    "ceftazidime 1/2 mic": ("ceftazidime", "1/2 MIC"),
}

#: ``Morphology`` / ``Subpopulation`` values map onto ``host_state``, an
#: identity column that shipped before this dataset was read in detail. The
#: micro sign is folded here because the workbook writes U+00B5 and this project
#: learned the hard way that it does not normalise to ASCII ``u``.
_MICRO = re.compile("[µμ]")


def _state(value: object) -> str:
    text = _MICRO.sub("u", str(value or "").strip())
    return "" if text.lower() in {"", "none", "total"} else text


def _treatment(value: object) -> Tuple[Optional[str], Optional[str]]:
    key = str(value or "").strip().lower()
    if key not in TREATMENTS:
        raise SystemExit(
            f"unknown treatment {value!r}. The sheet's vocabulary has changed; add it to "
            "TREATMENTS with the compound and dose it denotes rather than letting it "
            "become an unlabelled condition."
        )
    return TREATMENTS[key]


# The columns this adapter writes. Fixed here rather than per sheet, so every
# row of metadata.csv has the same shape and a reader can see the whole
# vocabulary in one place.
COLUMNS = [
    "Phage_ID", "Host_ID", "Host_name", "Source_DB", "interaction",
    "Host_Source_DB",
    "assay", "model_system", "host_state", "replicate", "Timepoint_h",
    "effect",
    "Condition_Type", "Agent", "Dose_Qualifier", "Role",
    "Metric", "Metric_Definition", "Value", "Unit",
    "Dispersion", "Dispersion_Type", "N", "Observation_Index", "Readout",
]


def _row(
    panel: Panel,
    *,
    treatment: object,
    metric: str,
    value: object,
    unit: str,
    definition: str,
    host_state: str = "",
    observation: object = "",
    replicate: object = "",
    timepoint: object = "",
    dispersion: object = "",
    dispersion_type: str = "",
    n: object = "",
) -> List[object]:
    agent, qualifier = _treatment(treatment)
    return [
        panel.phage,
        panel.host,
        panel.host_name,
        DATASET_NAME,
        # Every row here is an observed infection: the experiments measure how
        # well a phage that does infect its host does so under an antibiotic.
        # The *effect* of the antibiotic is the measurement, not the label.
        "infection",
        "none" if panel.host == UNSEQUENCED_HOST else "",
        panel.assay,
        "in_vitro",
        host_state,
        replicate,
        timepoint,
        "phage_antibiotic_synergy" if agent else "",
        "compound" if agent else "none",
        agent or "",
        qualifier or "",
        "antibiotic" if agent else "",
        metric,
        definition,
        value,
        unit,
        dispersion,
        dispersion_type,
        n,
        observation,
        "microscopy" if "microscopy" in panel.assay else "plaque_count",
    ]


def _sheet(workbook, title: str) -> List[Tuple]:
    """Rows of one sheet, header dropped and all-empty trailing rows removed.

    Several sheets carry 8 to 27 entirely empty trailing rows, which openpyxl
    reports as rows; counting them as data would make every expected count wrong
    in a way that looks like a conversion bug.
    """
    rows = list(workbook[title].iter_rows(min_row=2, values_only=True))
    return [row for row in rows if any(cell is not None and cell != "" for cell in row)]


def _plaque_radii(workbook) -> Iterator[List[object]]:
    panel = PANEL_BY_SHEET["Fig. 1b"]
    for plate, plaque, treatment, radius in _sheet(workbook, "Fig. 1b"):
        yield _row(
            panel,
            treatment=treatment,
            metric="plaque_radius",
            value=radius,
            unit="mm",
            definition="Radius of one lysis plaque, measured from a plate image",
            observation=f"plate{plate}_plaque{plaque}",
        )


def _adsorption_cells(workbook, title: str) -> Iterator[List[object]]:
    """Two metrics per cell, which is why measurements are not in the identity."""
    panel = PANEL_BY_SHEET[title]
    for _strain, treatment, cell, phages, length in _sheet(workbook, title):
        observation = f"cell{cell}"
        yield _row(
            panel, treatment=treatment, metric="adsorbed_phages_per_cell",
            value=phages, unit="phages/cell",
            definition="Fluorescent phage particles counted on one cell",
            observation=observation,
        )
        yield _row(
            panel, treatment=treatment, metric="cell_length",
            value=length, unit="um",
            definition="Length of the same cell, from the same image",
            observation=observation,
        )


def _mean_per_cell(workbook, title: str) -> Iterator[List[object]]:
    """Fig. 3d / 4d: the mean of the raw sheet above, as a summary row.

    These land on the **same ``Interaction_ID``** as the raw rows they
    summarise, because nothing distinguishes them in the identity -- which is
    the point of ``summary_only=``.
    """
    panel = PANEL_BY_SHEET[title]
    for treatment, mean, sem in _sheet(workbook, title):
        yield _row(
            panel, treatment=treatment, metric="adsorbed_phages_per_cell",
            value=mean, unit="phages/cell",
            definition="Mean over every cell measured in this condition",
            dispersion=sem, dispersion_type="SEM",
        )


def _mean_per_state(workbook, title: str) -> Iterator[List[object]]:
    """Fig. 3e / 4e: the same mean, split by cell morphology."""
    panel = PANEL_BY_SHEET[title]
    for treatment, morphology, mean, sem in _sheet(workbook, title):
        yield _row(
            panel, treatment=treatment, metric="adsorbed_phages_per_cell",
            value=mean, unit="phages/cell",
            definition="Mean over the cells of this morphology in this condition",
            host_state=_state(morphology), dispersion=sem, dispersion_type="SEM",
        )


#: Fig. 3f / 4f: four metrics, and ⚠️ **one dispersion column, for the last of
#: them**. Attaching it to all four would invent three standard errors.
_MORPHOMETRICS = (
    ("cell_width", "um", "Mean cell width over the cells of this morphology", False),
    ("cell_length", "um", "Mean cell length over the cells of this morphology", False),
    ("cell_surface", "um2", "Mean cell surface area over the cells of this morphology", False),
    ("adsorbed_phages_per_um2", "phages/um2",
     "Mean adsorbed phages per unit cell surface", True),
)


def _morphometrics(workbook, title: str) -> Iterator[List[object]]:
    panel = PANEL_BY_SHEET[title]
    for treatment, morphology, width, length, surface, per_area, sem in _sheet(workbook, title):
        values = (width, length, surface, per_area)
        for (metric, unit, definition, carries_sem), value in zip(_MORPHOMETRICS, values):
            yield _row(
                panel, treatment=treatment, metric=metric, value=value, unit=unit,
                definition=definition, host_state=_state(morphology),
                dispersion=sem if carries_sem else "",
                dispersion_type="SEM" if carries_sem else "",
            )


def _one_step_growth(workbook) -> Iterator[List[object]]:
    """Fig. 7: burst over time, summary rows only (see :data:`OMITS`)."""
    panel = PANEL_BY_SHEET["Fig. 7"]
    rows = _sheet(workbook, "Fig. 7")
    # Row 2 of the sheet is a second header naming the three replicate columns.
    rows = [row for row in rows if row[0] is not None]
    for treatment, minutes, _r1, _r2, _r3, mean, sem in rows:
        yield _row(
            panel, treatment=treatment, metric="pfu_per_cell_relative_to_15min",
            value=mean, unit="relative to the 15 min timepoint",
            definition=(
                "Mean over three biological replicates of PFU per infected cell, each "
                "replicate expressed relative to its own 15 min value. The published "
                "per-replicate columns are not ingested: they are absolute counts for "
                "cephalexin and already relative for the other two treatments"
            ),
            timepoint=round(minutes / 60.0, 6), dispersion=sem, dispersion_type="SEM", n=3,
        )


def convert(ctx: ConversionContext) -> Dict[str, int]:
    import openpyxl

    workbook = openpyxl.load_workbook(ctx.paths[WORKBOOK], read_only=True, data_only=True)
    try:
        missing = [panel.sheet for panel in PANELS if panel.sheet not in workbook.sheetnames]
        if missing:
            raise SystemExit(
                f"the workbook no longer has the sheets {missing}. The deposit has changed "
                "shape; the pinned MD5 should have caught that first."
            )

        rows: List[List[object]] = []
        rows.extend(_plaque_radii(workbook))
        for title in ("Fig. 3b; 3c", "Fig. 4b; 4c"):
            rows.extend(_adsorption_cells(workbook, title))
        for title in ("Fig. 3d", "Fig. 4d"):
            rows.extend(_mean_per_cell(workbook, title))
        for title in ("Fig. 3e", "Fig. 4e"):
            rows.extend(_mean_per_state(workbook, title))
        for title in ("Fig. 3f", "Fig. 4f"):
            rows.extend(_morphometrics(workbook, title))
        rows.extend(_one_step_growth(workbook))
    finally:
        workbook.close()

    phage_column = COLUMNS.index("Phage_ID")
    host_column = COLUMNS.index("Host_ID")
    counts = {
        "rows": len(rows),
        "plaques": sum(1 for row in rows if row[COLUMNS.index("Metric")] == "plaque_radius"),
        "summary_rows": sum(1 for row in rows if row[COLUMNS.index("N")] != ""
                            or row[COLUMNS.index("Dispersion")] != ""),
        "phages": len({row[phage_column] for row in rows}),
        "hosts": len({row[host_column] for row in rows}),
        "unsequenced_hosts": len(
            {row[host_column] for row in rows
             if row[COLUMNS.index("Host_Source_DB")] == "none"}
        ),
        "compounds": len({row[COLUMNS.index("Agent")] for row in rows} - {""}),
        "metrics": len({row[COLUMNS.index("Metric")] for row in rows}),
    }

    if ctx.check_only:
        _report(counts)
        return counts

    cache = ctx.paths[WORKBOOK].parent
    sequences = {key: fetch_sequence(spec, cache) for key, spec in SEQUENCES.items()}

    (ctx.out / "hosts").mkdir(parents=True, exist_ok=True)
    write_fasta(
        ctx.out / "phage.fasta",
        [
            (key, f"{SEQUENCES[key].organism} | {SEQUENCES[key].accession} | "
                  f"Source: {ctx.source_db}", sequences[key])
            for key in sorted(k for k, spec in SEQUENCES.items() if spec.role == "phage")
        ],
    )
    for key, spec in SEQUENCES.items():
        if spec.role != "host":
            continue
        write_fasta(
            ctx.out / "hosts" / f"{key}.fna",
            [(key, f"{spec.organism} | {spec.accession} | Source: {ctx.source_db}",
              sequences[key])],
        )

    written = write_metadata(ctx.out, COLUMNS, rows)
    if written != counts["rows"]:
        raise SystemExit(f"wrote {written} rows, counted {counts['rows']}")

    (ctx.out / "SOURCE.md").write_text(_source_note(ctx, counts), encoding="utf-8")
    _report(counts)
    return counts


def _source_note(ctx: ConversionContext, counts: Dict[str, int]) -> str:
    omitted = "\n".join(f"| {what} | {why} |" for what, why in OMITS)
    panels = "\n".join(
        f"| {panel.sheet} | {panel.phage} | {panel.host} | {panel.organism_source} |"
        for panel in PANELS
    )
    return f"""# {ctx.source_db} - phage-antibiotic synergy, as a private source

Built by `pbi datasets fetch {ctx.source_db}`. **Not redistributed here**: the
command downloads the deposit and fetches the reference genomes, so this
directory is reproducible but is nobody's archive.

| | |
|---|---|
| Data | Zenodo doi:{DATA_DOI} (CC0 1.0) |
| Paper | Bulssico *et al.* (2023), PLoS Pathogens 19(9), e1011602, doi:{PAPER_DOI} |
| Rows | {counts['rows']:,} across {counts['metrics']} metrics |
| Organisms | {counts['phages']} phages, {counts['hosts']} hosts ({counts['unsequenced_hosts']} not deposited anywhere) |
| Compounds | {counts['compounds']} antibiotics, all at `1/2 MIC` |

## Which organism each sheet used

⚠️ Transcribed from the paper's figure legends, not read out of the file: only
four of the twenty sheets name a strain and only one names a phage.

| Sheet | Phage | Host | Where that came from |
|---|---|---|---|
{panels}

## Deliberately not ingested

| What | Why |
|---|---|
{omitted}

Rebuild: `pbi datasets fetch {ctx.source_db} --into {ctx.out.parent}`
"""


def _report(counts: Dict[str, int]) -> None:
    print(f"\n  rows                    {counts['rows']:,} across {counts['metrics']} metrics")
    print(f"  of which summary        {counts['summary_rows']:,}")
    print(f"  individual plaques      {counts['plaques']:,}")
    print(
        f"  organisms               {counts['phages']} phages, {counts['hosts']} hosts "
        f"({counts['unsequenced_hosts']} not deposited anywhere)"
    )
    print(f"  antibiotics             {counts['compounds']}, all at 1/2 MIC")


DATASET_NAME = "bulssico_pas"
DATA_DOI = "10.5281/zenodo.8309868"
PAPER_DOI = "10.1371/journal.ppat.1011602"

DATASET = register(
    Dataset(
        name=DATASET_NAME,
        title="Phage-antibiotic synergy by cell filamentation (Bulssico et al. 2023)",
        licence="CC0-1.0",
        citation=(
            "Bulssico, J., Papukashvili, I., Espinosa, L., Gandon, S., & Ansaldi, M. (2023). "
            "Phage-antibiotic synergy: Cell filamentation is a key driver of successful phage "
            "predation. PLoS Pathogens, 19(9), e1011602."
        ),
        paper_doi=PAPER_DOI,
        data_doi=DATA_DOI,
        files={
            WORKBOOK: FileSpec(
                f"https://zenodo.org/api/records/{ZENODO_RECORD}/files/{WORKBOOK}/content",
                803385,
                "fc597397fc2dc822c77f655c4915db1b",
            ),
        },
        sequences=SEQUENCES,
        # Measured, not predicted: 1,556 plaques + 2 x 11,463 adsorption cells
        # (Fig. 3b; 3c) + 2 x 4,966 (Fig. 4b; 4c) + 6 condition means + 8 means
        # per morphology + 2 x 16 morphometrics + 36 growth-curve points.
        expected={
            "rows": 34_496,
            "plaques": 1_556,
            "summary_rows": 58,
            "phages": 2,
            "hosts": 2,
            "unsequenced_hosts": 1,
            "compounds": 3,
            "metrics": 7,
        },
        description=(
            "Lysis plaque radii and single-cell phage adsorption under sublethal cephalexin, "
            "ciprofloxacin and ceftazidime. Raw per-observation rows with the summaries beside "
            "them; one host is not deposited anywhere."
        ),
        convert=convert,
        needs=("openpyxl",),
        omits=OMITS,
        notes=(
            "Fig. 3b; 3c writes 'Ciprofloxacin ' with a trailing space while every other sheet "
            "writes it without; keying on the raw string would create two compounds.",
            "The workbook's column headers use U+00B5 MICRO SIGN, which normalises to Greek mu "
            "rather than to ASCII 'u'.",
            "Several sheets carry entirely empty trailing rows, which a row count must drop.",
        ),
    )
)
