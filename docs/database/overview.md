# Database Overview

PBI-Scope stores metadata and sequence assets in complementary layers.

!!! info "Database Reports"
    For a quick visual overview of all PhageScope tables and data quality, see the [Database Validation Report](../reports/database_validation.html) and [Phage Metadata Report](../reports/phage_metadata_report.html).

## Current Statistics

Figures from the 2026-12 build (public sources plus the five-record synthetic `test_private` set).

| Metric | Value |
|--------|-------|
| Phage records in DB `(Phage_ID, Source_DB)` | 1,350,640 |
| Protein records in DB | 71,971,209 |
| Host genomes in DB | 5,530 (5,527 public, 3 private) |
| Phage–host associations | 1,252,358 |
| Phage sequences (indexed) | 1,327,915 |
| Protein sequences (indexed) | 70,523,353 |
| Public host genomes (indexed FASTA) | 5,515 |

Fewer sequences than records is expected: sequences are stored once per identifier, see
[Identifiers shared between sources](#identifiers-shared-between-sources). Notebook
[`00_pipeline_logs`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/00_pipeline_logs.ipynb)
reconciles every count on this page from the build's logs, and
[`01_database_exploration`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/01_database_exploration.ipynb)
walks through the structure below.

## Core structure

- **DuckDB**: phage-centric star schema for analytical metadata queries
- **Indexed FASTA files**: phage/protein sequences and host genomes
- **GFF3 annotations**: phage gene annotations with index
- **BLAST databases** (`blast_db/`): pre-built `phages`, `proteins`, `hosts`, `private`, and `combined` databases for sequence similarity search
- **Link/mapping files**: host and private-source resolution paths

## Schema (DuckDB)

Every table that describes a phage is keyed on **`(Phage_ID, Source_DB)`** — never `Phage_ID` alone.
Every table with a `source_type` column uses exactly two values, `public` and `private` (databases built
before 2026-12-04 label public dimension rows and hosts `phagescope`; `pbi` treats anything other than
`private` as public).

```text
                     dim_proteins -------------------+
                  dim_terminators -------------------+
                  dim_anti_crispr -------------------+
             dim_virulent_factors -------------------+   (Phage_ID, Source_DB)
       dim_transmembrane_proteins -------------------+--> fact_phages
                   dim_trna_tmrna -------------------+
dim_antimicrobial_resistance_genes ------------------+
                 dim_crispr_arrays ------------------+
             dim_phage_host_links -------------------+
              dim_host_provenance -------------------+

VIEW phage_host_associations (Phage_ID, Source_DB, Host_ID, Host_Evidence, Host_Method,
                              Provenance_Match_Status, Phage_Source_DB)
        └── Host_ID ──> dim_hosts ── Assembly_Accession ──> dim_assembly_metadata

dataset_provenance, pipeline_run_provenance,     (build identity; see notebook 06_reproducibility)
database_build_provenance
private_interactions, private_phage_host_associations, private_entity_attributes
  (private_phage_host_associations.asserts_interaction = false keeps a tested
   non-interaction out of phage_host_associations; the row is still recorded.
   It is also built from condition-free interactions only - see below)
private_interaction_conditions, private_interaction_measurements, dim_compound
  (what was applied to the bacterium, what was measured, and the molecule;
   all three new in 0.10.0)
```

### Conditions, measurements and the compound dimension

One row of `private_interactions` is one *observation*, addressed by its
`Interaction_ID`. Two tables hang off it:

- **`private_interaction_conditions`** — what was applied. `Condition_Type` is
  `compound`, `genetic`, `physical` or `none`, because a host perturbed
  genetically is perturbed all the same. A named `Agent` is resolved against
  `dim_compound`, so `ciprofloxacin` carries an InChIKey and two laboratories
  that wrote the name join. The dose is kept verbatim with `Dose_mg_L` beside it
  where the conversion is meaningful.
- **`private_interaction_measurements`** — the readout, long rather than wide, so
  a new metric is a new row. It holds a summary (`N`, `Dispersion`,
  `Dispersion_Type`) and the raw per-observation rows behind it, and stores a
  `Call` of `synergy` together with the `Threshold_Synergy` that produced it,
  because published work does not agree on the cutoffs.

`dim_compound` is keyed on `Compound_Key`: the InChIKey when one is known,
otherwise `name:<slug>`, which joins only with rows that spelled the name the
same way. It carries no `source_type` — a compound is shared, only a measurement
made with it is confidential — so it is the one table in the private layer that
can be handed to a colleague.

!!! warning "`phage_host_associations` holds condition-free interactions only"
    A pair that clears infection only under a perturbation has not been shown to
    interact on its own, so including it would give every consumer a positive
    pair the phage did not earn. **The untreated control row is the one that
    says the phage infects the host.**

    Two sets follow, deliberately different: the *positive* set labels a
    training set and holds condition-free pairs; the *exclusion* set used by
    `exclude_known_positives` is wider and also holds pairs that interact under
    any condition, since such a pair is a poor sampled negative.

Host genome **metadata** is in `dim_hosts`; host **sequences** stay in indexed FASTA files, located through
`host_fasta_mapping.json`.

## Identifiers shared between sources

IMG/VR and MetaVR distribute 22,720 genomes under the same `IMGVR_UViG_*` accessions. They are kept as
separate records — their metadata and host evidence differ — so always join on `(Phage_ID, Source_DB)`.
Sequences are stored once per identifier in the merged FASTA, with the first copy kept (IMG/VR precedes
MetaVR in the merge order):

| | Shared identifiers | Identical sequences | Different sequences | Served sequence |
|---|---|---|---|---|
| Phage genomes | 22,720 | 22,720 | 0 | the common sequence — correct for both records |
| Proteins | 1,445,838 | 6,797 | 1,439,041 | IMG/VR's |

!!! warning "Known limitation: MetaVR proteins of shared genomes"
    The two sources' protein sets for a shared genome come from separate gene calls that reuse the same
    identifiers (`<accession>_1`, `_2`, …), so most differ. `dim_proteins` holds both sources' metadata,
    but the protein FASTA serves IMG/VR's sequence for every shared identifier, so a MetaVR protein of a
    shared genome is paired with IMG/VR's sequence. This affects under 2% of genomes. Until protein
    sequences are keyed on `(Protein_ID, Source_DB)`, exclude `Source_DB = 'MetaVR'` proteins whose
    `Phage_ID` also occurs under `IMGVR` from protein-level work, or use the IMG/VR records. The skipped
    copies are listed in `pipeline_logs/reports/all_proteins_duplicates.html`.

## Host/private link files

- `phage_host_candidates.csv`
- `phage_host_assemblies.csv`
- `phage_host_links.csv`
- `host_metadata.csv`
- `host_fasta_mapping.json`
- `private_phage_mapping.json` (if private sources are enabled)
- `public_data_manifest.json/.csv`
- `pipeline_run_provenance.json/.csv`

## Data sources

- Public phage data via PhageScope
- Optional private source folders from `private_data/`
- Host assemblies from NCBI RefSeq
