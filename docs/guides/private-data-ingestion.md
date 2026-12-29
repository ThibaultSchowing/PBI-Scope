# Private Data Ingestion

PBI-Scope can ingest private sources from `private_data/` in addition to public PhageScope data.

!!! danger "Example data is ingested — remove it before running"
    The repository ships a tiny synthetic dataset under `private_data/test_private/` (`metadata.csv`, `phage.fasta`, `hosts/`) so the notebooks can demonstrate private-data ingestion end to end. Observe its structure to model your own sources, then **rename the folder, empty it, or delete it before running the pipeline** — otherwise the synthetic phages/hosts WILL be ingested alongside your real data. (Alternatively, exclude it explicitly in your queries, e.g. `WHERE Source_DB != 'test_private'`.)

!!! warning "Delete the manifest after changing private data"
    After adding, removing, or modifying private data sources, you **must** delete the manifest file to force the pipeline to re-scan your data:

    ```bash
    rm private_data/private_manifest.json      # on the host; /private-data/… inside the containers
    ```

    Without this step, the pipeline will reuse the cached manifest and your changes will be ignored.

## A real worked example, from public data

`private_data/test_private/` is synthetic and deliberately tiny — five phages, three hosts — so it
shows the layout but exercises nothing. For a real one, build the published *Klebsiella* host-range
panel of Boeckaerts *et al.* (2024) into a private source:

```bash
python3 scripts/fetch_klebsiella_panel.py        # ~357 MB download, a few minutes
```

It downloads the data from Zenodo ([doi:10.5281/zenodo.11061100](https://doi.org/10.5281/zenodo.11061100),
CC BY 4.0), verifies each file against a pinned MD5, converts it to the layout below, and asserts the
result: **10,006 laboratory-tested pairs** (333 interactions and 9,673 tested non-interactions) over
105 phages and 200 host strains. The data are **not redistributed** with PBI-Scope — the script
fetches them, so the result is reproducible without anyone re-hosting somebody else's archive. Output
goes to `private_data/klebsiella_panel/`, which `.gitignore` excludes like any other private source.

Two things make this panel worth having as the worked example:

- **It records tested non-interactions**, which no public phage aggregation does. PhageScope records
  interactions, observed or predicted, and has no category for a pair that was tested and did not
  interact. So it is the only way to check the negative-sampling behaviour against real negatives —
  see [`scripts/compare_negative_strategies.py`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/scripts/compare_negative_strategies.py).
- **Its hosts are draft assemblies of clinical isolates**, a median of 93.5 contigs each, where the
  public build is almost all complete reference genomes. That is the shape of data a laboratory
  actually has, and it is what exercises the contig handling described under
  [Mandatory rules](#mandatory-rules).

The script's docstring sets out the three conversions any such dataset needs — host contigs renamed
to the `Host_ID`, records newline-terminated before concatenation, and outcomes given a label from
[`NON_INTERACTION_LABELS`](#labels-that-deny-an-interaction) — plus the two traps in the published
archives (BLAST index files beside the FASTA files, and macOS resource forks).

## Directory structure

Each private source is a subdirectory under the private data root. There are two modes:

### Phage + Host mode (full)

```text
private_data/
  <Source_DB>/
    metadata.csv
    phage.fasta
    hosts/
      <Host_ID>.fna
```

### Phage-only mode

```text
private_data/
  <Source_DB>/
    metadata.csv
    phage.fasta
```

When you do not have host genomes, use **phage-only mode**. Set `Host_ID` and `Host_name` to `unknown` in `metadata.csv` and omit the `hosts/` directory entirely.

### Referencing mode — a second source about the same strains

A host-range panel usually comes first and the synergy work follows months
later, against the same phages and the same strains. Rather than copying every
assembly into a second directory, the second source **points at the first**:

```text
private_data/
  lab_hostrange/        # the panel, as above
    metadata.csv
    phage.fasta
    hosts/
      TD2158.fna
  lab_pas/              # the follow-up: no sequences of its own
    metadata.csv
    source.yaml
```

`source.yaml` declares what the source resolves against:

```yaml
references:
  - lab_hostrange
```

and each row says where its entities live, with two optional columns:

| Column | Description |
|---|---|
| `Phage_Source_DB` | The source that holds this phage. Defaults to the row's own `Source_DB`. |
| `Host_Source_DB` | The source that holds this host. Defaults to the row's own `Source_DB`. |

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction,Phage_Source_DB,Host_Source_DB,Agent,Dose_Value,Dose_Unit
HK620,TD2158,Escherichia coli TD2158,lab_pas,infection,lab_hostrange,lab_hostrange,cephalexin,10,ng/mL
```

Three kinds of source follow, and you can mix them:

| Kind | `phage.fasta` | `hosts/` | Example |
|---|---|---|---|
| **self-contained** | required | required unless every `Host_ID` is `unknown` | a host-range panel |
| **referencing** | absent | absent | a synergy follow-up |
| **mixed** | the new phages only | the new hosts only | a panel adding three isolates to an existing set |

!!! warning "Name the directory, not a prefixed identifier"
    A reference names a sibling **directory** inside the private root — the same
    rule `Source_DB` follows. Writing `lab_hostrange:HK620` as a `Phage_ID`
    is not supported and never will be: it makes the identifier non-atomic and
    smuggles a second field into the key column.

Two things follow from the declaration being read rather than guessed:

- **Sources are ingested in dependency order**, not alphabetically, so
  `aaa_synergy` may reference `zzz_hostrange`. A missing reference or a cycle is
  reported by name.
- **A referenced source cannot be quietly removed.** Delete
  `lab_hostrange/` while `lab_pas/` still declares it and the build
  refuses the deletion and says which source is holding it, rather than leaving
  the synergy rows pointing at nothing. It also folds each referenced source's
  fingerprint into the referrer's, so changing the panel marks the follow-up
  stale.

A naming convention, suggested and not enforced: give related sources a common
prefix, so that listing the private root reads as a project.

#### Measuring against a public genome

`Phage_Source_DB` is just a `Source_DB`, so a row may point at a **public**
source — a laboratory recording its own measurement against a PhageScope genome
without copying it. Declare it separately, because a public source cannot be
resolved against the private root:

```yaml
public_references:
  - RefSeq
```

!!! warning "The sequence is public, the measurement is yours"
    The observation stays `source_type = 'private'` whatever the entity is, and
    the public phage keeps its single `fact_phages` row. The pointer is checked
    against the build at ingestion rather than at validation, because the
    database does not exist yet when the private manifest is written — so a
    `Phage_ID` that is not in your build makes the source skipped, with the
    identifier named.

#### A strain that was tested but never sequenced

Some strains have no public genome at all, and a panel often mixes them with
strains that do. Set `Host_Source_DB` to **`none`** on those rows:

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction,Host_Source_DB
HK620,MG1655,Escherichia coli K-12 MG1655,lab_panel,infection,
HK620,TD2158,Escherichia coli TD2158,lab_panel,infection,none
```

`none` answers *nowhere*, where a reference answers *in that source* and a blank
answers *here*. It is per row, so `hosts/MG1655.fna` is still required and
`hosts/TD2158.fna` is never looked for.

What such a row gets:

| | |
|---|---|
| `private_interactions` | a row, with `Host_Source_DB = 'none'` |
| `dim_hosts` | a row carrying `Species_Name`, with no genome measurements |
| `phage_host_associations` | **nothing** |
| Negative sampling | the phage is a candidate; the pair is not |

!!! info "`Host_Source_DB: none` is not `Host_ID: unknown`"
    They say different things. `unknown` means *I did not record which strain*,
    and collapses every such host into one. `none` means *this strain is not
    deposited anywhere*, and keeps two undeposited strains distinguishable —
    which is what a laboratory that knows it tested TD2158 needs. Both keep
    working; phage-only mode is unchanged.

!!! warning "No association is written, on purpose"
    The experiment happened and is stored, but a pair whose host genome cannot
    be fetched is not something a consumer can train on. Writing it into
    `phage_host_associations` would hand every downstream join a `Host_ID` it
    cannot resolve. Reach these rows through `get_interactions()` or
    `/interactions` instead.

    A private source may not be **named** `none`, since `Host_Source_DB: none`
    would then be ambiguous.

## metadata.csv format

### Required columns

| Column | Description |
|---|---|
| `Phage_ID` | Unique phage identifier (must exist in `phage.fasta`) |
| `Host_ID` | Host identifier (`unknown` when no host is available) |
| `Host_name` | Host species name (`unknown` when no host is available) |
| `Source_DB` | Must match the source directory name exactly |
| `interaction` | Interaction label, free text (lower-cased on ingestion). Use `virulent` / `temperate` to match the public `Lifestyle` values, or your own labels — including explicit negatives such as `no_infection` |

### Optional columns that identify an observation

A row used to be addressed by its phage–host pair, so the same pair tested two
ways could not be told apart: two rows for one pair were deduplicated to the
first. Each row now carries an `Interaction_ID`, computed from its content, and
these optional columns are what distinguish one observation from another.

| Column | Description |
|---|---|
| `assay` | How it was measured: `plaque_assay`, `time_kill`, `checkerboard`, `growth_endpoint`, … — free text |
| `model_system` | Where: `in_vitro`, `ex_vivo`, `galleria`, `mouse`, `rat`, `clinical`, … — free text |
| `host_state` | `lawn`, `planktonic`, `biofilm`, `microcolony`, … — free text |
| `replicate` | Label separating repeated measurements that are otherwise identical |
| `MOI` | Multiplicity of infection (a number) |
| `Timepoint_h` | Hours after infection (a number) |
| `Interaction_ID` | Your own identifier. Supply it and it is used as given, so rows can be joined back to your LIMS |
| `Phage_Source_DB` / `Host_Source_DB` | The source that owns the phage or host, when it is not this one. Default to this source's own name |

Every one is optional, and a file with none of them is identified exactly as it
was before these columns existed — so the five-column format above is unchanged.
Any column that is *not* in either table is stored as an entity attribute,
keyed on the `Interaction_ID` and typed as a number where its value is one.

Three things are worth knowing before using them:

- **Fill a column on every row of a source, or on none.** A column set on some
  rows and empty on others puts those rows in two different identity spaces, so
  interactions that should be comparable are not. Validation warns about this.
- **Two rows with nothing to tell them apart are deduplicated**, with a warning.
  If they are repeated measurements, give them a `replicate` value.
- **A different model system is a different experiment; a different readout is a
  different measurement of the same one.** That is the rule for which columns
  belong here.

### Optional columns for an antibiotic, a dose and a readout

A phage–antibiotic synergy assay is a phage, a host, **a compound at a
concentration**, and an outcome. These columns record the last two. All are
optional; a file with none of them behaves exactly as the five-column format
does.

**What was applied** — stored in `private_interaction_conditions`:

| Column | Description |
|---|---|
| `Condition_Type` | `compound`, `genetic`, `physical`, or `none`. Inferred when omitted: `compound` if the agent resolves to a molecule, `genetic` if a `Target` is named |
| `Agent` | What was applied: `ciprofloxacin`, `anhydrotetracycline`, … — free text, kept verbatim |
| `Compound_Key` | An InChIKey, if you have one. Usually left empty: a named agent is looked up for you |
| `Target` | The gene a genetic condition perturbs: `ftsZ`, `mreB` |
| `Dose_Value` / `Dose_Unit` | The dose as you recorded it: `15` and `ng/mL` |
| `Dose_Qualifier` | A relative dose with no number: `sublethal`, `sub-MIC`, `1/2 MIC` |
| `Role` | `antibiotic`, `inducer`, `control`, … — free text |

**What was measured** — stored in `private_interaction_measurements`:

| Column | Description |
|---|---|
| `Metric` | `plaque_radius_mm`, `cell_length_um`, `MIC`, `FICI`, `Bliss`, `log10_reduction`, `survival`, … — free text |
| `Metric_Definition` | How you defined it, in words: *"PAS defined as a larger plaque radius"* |
| `Value` / `Unit` | The number and its unit |
| `Value_Text` | A non-numeric outcome, such as a bare `yes` / `no` |
| `Dispersion` / `Dispersion_Type` | The ± figure and what it is: `SD`, `SEM`, `CI95`, `IQR` |
| `N` | How many observations are behind it: 414 plaques, 2,684 cells, 3 replicates |
| `Observation_Index` | Set on one raw observation; leave empty on a summary row |
| `Applies_To` | Empty for the combination; a `Compound_Key` or `phage` for an agent-alone value such as an MIC |
| `Call` | `synergy`, `additive`, `indifferent`, `antagonistic` |
| `Threshold_Synergy` / `Threshold_Antagonism` | The cutoffs that produced the call |
| `Readout` | `plaque`, `OD600`, `CFU`, `PFU`, `microscopy`, `survival` |

And on the interaction itself: `effect` (`lysis`, `resensitization`,
`biofilm_removal`, `survival`, … — free text), `Phage_Titre_PFU_mL`, and
`Cocktail_ID` (one identifier shared by the rows of a phage cocktail).

!!! warning "Record your controls, or your pairs disappear"
    `phage_host_associations` is built from **condition-free interactions
    only**. A pair that clears infection only when the bacterium is perturbed
    has not been shown to interact on its own, so folding it in would give every
    consumer a positive pair the phage did not earn.

    In practice this means **the untreated row is the one that says the phage
    infects the host**. A source that submits only treated conditions appears in
    `private_interactions` and in the two new tables, but contributes no pairs at
    all. Validation warns when a pair has no condition-free row.

    Condition-bearing pairs are still excluded from *sampled negatives*, which is
    a deliberately wider set — a pair known to interact under a perturbation is a
    poor negative even though it is not a positive.

!!! note "Store the threshold with the call"
    Published work does not agree on the FICI cutoffs for synergy, so a stored
    `Call` of `synergy` means nothing without the `Threshold_Synergy` that
    produced it. Fill both or neither.

#### Example: a plaque assay under a sublethal antibiotic dose

Two rows for one pair: the untreated control, then the same assay under a
sublethal dose of ciprofloxacin.

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction,effect,assay,model_system,host_state,Condition_Type,Agent,Dose_Value,Dose_Unit,Dose_Qualifier,Role,Metric,Value,Dispersion,Dispersion_Type,N,Unit,Readout,Metric_Definition
T5,MG1655,Escherichia coli MG1655,lab_pas,infection,lysis,plaque_assay,in_vitro,lawn,none,,,,,,plaque_radius_mm,0.62,0.19,SD,497,mm,plaque,PAS defined as a larger plaque radius
T5,MG1655,Escherichia coli MG1655,lab_pas,infection,lysis,plaque_assay,in_vitro,lawn,compound,ciprofloxacin,15,ng/mL,sublethal,antibiotic,plaque_radius_mm,0.88,0.26,SD,414,mm,plaque,PAS defined as a larger plaque radius
```

`ciprofloxacin` resolves to `MYSWGUAQZAJSOK-UHFFFAOYSA-N` from the shipped
compound seed, so another laboratory that also wrote the name joins to the same
molecule. `15 ng/mL` is stored verbatim and as `Dose_mg_L = 0.015`.

#### Example: a genetic perturbation

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction,assay,Condition_Type,Agent,Target,Dose_Value,Dose_Unit,Dose_Qualifier,Role,Metric,Value,Dispersion,Dispersion_Type,N,Unit,Readout
T7,LC-E75,Escherichia coli LC-E75,lab_pas,infection,plaque_assay,genetic,anhydrotetracycline,mreB,30,ng/mL,sublethal,inducer,cell_width_um,2.54,0.44,SEM,2684,um,microscopy
```

#### Example: two readouts of one experiment

Both rows carry the same phage, host, assay and condition, so they are **one
interaction with two measurements** — not two interactions, and not a duplicate.
The plaque radius and the cell length come from the same assay.

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction,assay,Condition_Type,Agent,Dose_Value,Dose_Unit,Metric,Value,Dispersion,Dispersion_Type,N,Unit
T5,MG1655,Escherichia coli MG1655,lab_pas,infection,plaque_assay,compound,ciprofloxacin,15,ng/mL,plaque_radius_mm,0.88,0.26,SD,414,mm
T5,MG1655,Escherichia coli MG1655,lab_pas,infection,plaque_assay,compound,ciprofloxacin,15,ng/mL,cell_length_um,4.11,0.44,SEM,2684,um
```

A **different dose**, by contrast, is a different interaction: what was done to
the bacterium changed. So is a different `model_system` — the same pair in a
dish and in a rat are two results, not two replicates of one.

#### Example: an *in vivo* row with a text outcome

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction,effect,assay,model_system,host_state,Agent,Dose_Qualifier,Role,Metric,Value_Text,Readout
Sb-1,AW7,Staphylococcus aureus AW7,some_lab,infection,survival,time_kill,rat,planktonic,daptomycin,sub-MIC,antibiotic,survival,no,survival
```

#### Several agents, or a phage cocktail

Both tables hold any number of rows per interaction, so a three-antibiotic test
is one interaction with three condition rows and a cocktail is one
`Cocktail_ID` shared across rows. Writing those in `metadata.csv` means
repeating the interaction's columns on each row; a separate `conditions.csv`
and `measurements.csv` joined on a user-supplied `Interaction_ID` is the planned
ergonomic alternative and is not in this release. Nothing about the schema has
to change for it — which is why `Compound_Key` is on the condition row and not
on the interaction.

### Example: an interaction measured two ways

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction,assay,model_system,MOI
MyPhage_1,Escherichia_coli_K12,Escherichia coli,MyPrivateDB,infection,plaque_assay,in_vitro,0.1
MyPhage_1,Escherichia_coli_K12,Escherichia coli,MyPrivateDB,infection,time_kill,in_vitro,0.1
```

### Example: Phage + Host

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction
MyPhage_1,Escherichia_coli_K12,Escherichia coli,MyPrivateDB,virulent
MyPhage_2,Escherichia_coli_K12,Escherichia coli,MyPrivateDB,temperate
```

### Example: Phage-only

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction
MyPhage_1,unknown,unknown,MyPrivateDB,virulent
MyPhage_2,unknown,unknown,MyPrivateDB,temperate
```

## Mandatory rules

- `metadata.csv` is required
- `phage.fasta` is required
- `hosts/` directory is optional — required only when `Host_ID` values are real identifiers
- When `Host_ID` and `Host_name` are both `unknown`, no `hosts/` directory is needed
- A row whose `Host_Source_DB` is `none` needs no host FASTA, whatever its neighbours do
- Every `Phage_ID` in metadata must exist in `phage.fasta`
- A source directory may not be named `none`, and `Phage_Source_DB` may not be `none`

## Validate before pipeline

```bash
pbi validate-private
```

## Runtime behavior

- Valid private sources are ingested and linked with `source_type=private`
- Invalid sources are skipped (public pipeline still completes)
- Re-running pipeline synchronizes removals/additions
- `Source_DB` in `metadata.csv` must match the source folder name exactly
- Phage-only sources (no host genomes) are ingested without host mapping entries in `dim_hosts`

## Validate what was ingested

Use DuckDB (or `SequenceRetriever`) to inspect available source labels:

```sql
SELECT Source_DB, source_type, COUNT(*) AS phage_count
FROM fact_phages
GROUP BY Source_DB, source_type
ORDER BY source_type, Source_DB;
```

If you filter `Source_DB = 'test_private'` and get `0`, first check this query to confirm the exact source name currently present (for example `test_private_2`).

### What private rows carry

Ingestion measures the sequences you supply, so a private row is comparable with a public one:

| Column | Value |
|---|---|
| `fact_phages.Length`, `fact_phages.GC_content` | measured from `phage.fasta` |
| `dim_hosts.Genome_Length`, `dim_hosts.GC_Content` | measured from the host's file, **all contigs pooled** |
| `dim_hosts.Assembly_Level` | `Complete Genome (private)` for a single-record file, `Contig (private)` otherwise |
| `fact_phages.Taxonomy`, `Completeness`, `Cluster`, `Subcluster` | `NULL` (not applicable) |
| `dim_hosts.Assembly_Accession`, `RefSeq_Category` | `NULL` (not an NCBI assembly) |

Length counts every base, ambiguous ones included, and GC is `(G + C) / length × 100` — the
convention PhageScope uses for its own `GC_content`, so the two are on the same scale. Reading the
files costs a few seconds per gigabyte at ingestion.

This matters beyond tidiness: the negative generators draw from "every phage that has a length and
a GC value", so before this was measured no private phage could ever be drawn, and a query filtering
or ordering on `Length` or `GC_content` left private records out without saying so.

The label is stored as the phage's `Lifestyle` in `fact_phages` and as `interaction` in
`private_interactions`. Every private association has `Host_Evidence = 'private_user_supplied'`, so
`host_evidence=["private_user_supplied"]` selects exactly your pairs.

### Labels that deny an interaction

A label that *denies* an interaction is not served as one. These labels are read as a denial
(case, spaces, hyphens and slashes are ignored):

```
no_infection   no_interaction   non_host   not_host   no_lysis   no_plaque
no_growth      negative         resistant  not_infective  not_susceptible  no  false  0
```

Such a pair is **kept** — in `private_interactions`, and in
`private_phage_host_associations` with `asserts_interaction = false` — but it is left out of the
`phage_host_associations` view, so it is not returned as a positive by `get_phage_host_pairs` and
*is* available to the negative generators. A pair tested more than once counts as an interaction if
any of its rows asserts one.

Anything else, including an empty label, is read as an asserted interaction, so a dataset ingested
before this existed keeps the meaning it had.

Read your own labels back with `get_private_interactions()`:

```python
import pbi
r = pbi.quick_connect()

all_rows  = r.get_private_interactions(source_db="MyLab")                      # both outcomes
positives = r.get_private_interactions(source_db="MyLab", asserts_interaction=True)
negatives = r.get_private_interactions(source_db="MyLab", asserts_interaction=False)
```

Each row carries its `Interaction_ID`, so a pair measured more than once comes back as several rows
rather than one — use that column, not the pair, to refer to a single observation. It is `None` for
rows ingested before PBI-Scope 0.10.0; re-ingest the source to fill it.

Laboratory-tested negatives are worth more than sampled ones: they say a phage was *tried* on a
strain and failed. PhageScope carries no category for that, so none of the aggregated public records
holds one. Train on them in preference to generated
negatives where you have them — see
[Machine Learning](machine-learning.md).

### Reading conditions, measurements and compounds back

Four accessors read what the optional columns recorded. Each one is keyed on `Interaction_ID`, so
they compose: take an interaction, then ask what was applied to it and what came out.

```python
import pbi
r = pbi.quick_connect()

# Observations made under a perturbation. These are deliberately absent from
# phage_host_associations, so this is the only way to reach them.
treated = r.get_private_interactions(source_db="MyLab", has_condition=True)
observation = treated["Interaction_ID"].iloc[0]

r.get_interaction_conditions(interaction_id=observation)    # what was applied
r.get_interaction_measurements(interaction_id=observation)  # what was measured
r.get_interaction_attributes(interaction_id=observation)    # columns with no column of their own
r.get_compounds(used_only=True)                             # the molecules this build refers to
```

What each one is for:

| Accessor | Returns | Useful filters |
|---|---|---|
| `get_interaction_conditions()` | one row per agent applied, with the compound's name, InChIKey and molecular weight joined in | `agent=`, `compound=` (a resolved key), `condition_type=` |
| `get_interaction_measurements()` | one row per metric; a summary row carries `N` and `Dispersion`, a raw row an `Observation_Index` | `metric=`, `call=`, `summary_only=True` |
| `get_interaction_attributes()` | every column your `metadata.csv` carried that PBI-Scope does not model, as text plus a parsed number where it parsed | `attribute_key=`, `numeric_only=True` |
| `get_compounds()` | the compound dimension — shareable, since a molecule is not confidential | `used_only=True`, `key_type="name"` |

Three things worth knowing before you rely on them:

- **Filter on the resolved compound, not the spelling.** `compound=` matches `Compound_Key`, so it
  finds rows however the dataset wrote the name. `get_compounds(key_type="name")` is the quickest
  way to see what failed to resolve to a structure — those keys join only with rows that spelled
  the name identically.
- **A `Call` is only meaningful beside its thresholds**, which is why they are returned with it:
  published work does not agree on the FICI cutoffs, so `synergy` alone does not say what was meant.
- **`get_interaction_attributes()` is new in 0.10.0**, and it is the first thing that ever read that
  table. A value put there before 0.10.0 was stored and never readable, was keyed on the pair rather
  than the observation, and was typed `string` whatever it contained.

!!! tip "These work on an older database"
    Each accessor returns an empty frame **with its full column list** when the table is not there,
    so a notebook written against 0.10.0 runs against a 0.9.0 build without a `try`/`except`.

## Output mappings

- `private_phage_mapping.json` routes private phage retrieval
- `host_fasta_mapping.json` includes host paths (public + private)

Private sequences are read from `private_data/` itself, which is mounted into the `pipeline` and
`analysis` containers only. The REST API therefore answers metadata queries about private phages but
returns `404` for their sequences; notebook
[`08_api_client`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/08_api_client.ipynb)
shows the compose change that enables it. Notebooks
[`02_sequence_retrieval`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/02_sequence_retrieval.ipynb)
and [`09_blast_search`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/09_blast_search.ipynb)
use the bundled `test_private` source.

## Logs

In Docker runs, logs/reports are available in `./pipeline_logs/`.

Private-source validation details are written to:

- `private_data/private_manifest.json` (host path)
- `/private-data/private_manifest.json` (inside container)

This manifest explicitly lists:

- `is_valid` per source
- validation `errors`
- skipped/ingested source counts

For provenance/version-pinning details and public-source diagnostics, see:

- [How It Works](how-it-works.md#what-a-build-records-about-itself)
