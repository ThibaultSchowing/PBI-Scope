# Notebooks

The notebooks in [`notebooks/`](https://github.com/ThibaultSchowing/PBI-Scope/tree/main/notebooks)
are worked examples **and** checks. Each one runs against a real build and is committed with its
outputs, and most end with a table of pass/fail checks — so reading a notebook on GitHub tells you
both how to do something and that it worked on the build it was run against.

## Which notebook answers my question?

| I want to… | Notebook | Takes |
|---|---|---|
| see the whole data path once, start to finish — **best first read** | [`05_end_to_end_walkthrough`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/05_end_to_end_walkthrough.ipynb) | minutes |
| understand the tables, keys and joins, and what the data contain | [`01_database_exploration`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/01_database_exploration.ipynb) | minutes |
| retrieve phage, protein and host sequences with `pbi` | [`02_sequence_retrieval`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/02_sequence_retrieval.ipynb) | ~20 min (opens the protein index) |
| build a machine-learning dataset without leaking the answer into it | [`03_ml_streaming`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/03_ml_streaming.ipynb) | minutes |
| know which code and inputs made a build, and rebuild it identically | [`06_reproducibility`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/06_reproducibility.ipynb) | minutes |
| check what the last pipeline run did and whether its numbers agree | [`00_pipeline_logs`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/00_pipeline_logs.ipynb) | minutes |
| work with gene annotations (GFF3) | [`07_gff3_annotations`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/07_gff3_annotations.ipynb) | minutes |
| use the REST API from Python, and know what HTTP costs | [`08_api_client`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/08_api_client.ipynb) | minutes; needs the `api` service |
| search sequences with BLAST and read the hits correctly | [`09_blast_search`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/09_blast_search.ipynb) | minutes to an hour, per database |
| record an interaction that was *measured* — under an antibiotic, on a strain with no genome, or by a second laboratory | [`10_interactions_and_compounds`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/10_interactions_and_compounds.ipynb) | seconds; needs no build |
| turn a published dataset into a private source and query it | [`11_antibiotic_synergy_dataset`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/11_antibiotic_synergy_dataset.ipynb) | a minute; downloads ~6 MB |

Notebooks **10** and **11** are the exception to "these read the real build": they build their own small
database, so they run on a laptop with no pipeline run and no Docker volume. That is deliberate — they
describe a *contract* rather than a dataset, and a contract is better shown on rows a reader can see in full.

`04_data_release_exploration` explores a published data-release archive (the database without the
sequence files). The release layout has changed since it was written; it will be updated with the
next release and is the one notebook currently committed with failing cells.

## What each one establishes

The facts below are measured in the notebooks, on the build they were last run against; rerun a
notebook to get the figures for yours.

- **00 — pipeline logs.** Twenty cross-checks between numbers that different pipeline steps report
  independently: merge accounting, host-resolution totals, host-evidence reconciliation, resource use.
- **01 — database.** Every table with its row count and key; why joining on `Phage_ID` alone
  duplicates rows; the share of host associations that are predictions (about two thirds); served
  sequences spot-checked against their recorded `Length` and `GC_content`.
- **02 — sequences.** 300 phages checked against their metadata; batch and iterator shapes; the
  identifiers that are not unique (`Phage_ID` across IMG/VR and MetaVR, `Protein_ID` likewise) and
  which copy is served.
- **03 — machine learning.** Positives chosen by host evidence; seeded negatives that never contain
  a recorded interaction; the same model with and without GC features on GC-sampled negatives
  (≈ 1.00 vs ≈ 0.71 ROC-AUC) and a random against a host-disjoint split. See
  [Machine-learning datasets](guides/machine-learning.md).
- **05 — walkthrough.** Can this build be trusted, what is in it, one question asked properly, the
  answer's sequences verified, then the same at scale through the streaming datasets.
- **06 — reproducibility.** Code identity (`pbi_version`, `git_commit`), input identity (SHA-256 of
  every downloaded file, re-hashed), deterministic sampling, and what is *not* reproducible.
- **07 — GFF3.** How the byte-offset index works, and a coverage audit: 95.9% of phage records have
  an annotation, with the causes of the gaps identified.
- **08 — REST API.** Every endpoint family, the `400` answers for bad filters, read-only
  enforcement, why private sequences are not served, and per-request vs batched vs local timings.
- **09 — BLAST.** Self-hit verification on each database, what `sseqid` means (protein hits carry
  the *phage* identifier), and timeouts and threads for the large databases.
- **10 — interactions.** `Interaction_ID` recomputed from the CSV row alone and idempotent on
  re-ingestion; a free-text agent name resolved to an InChIKey with its PubChem cross-references; a
  conditioned observation deliberately absent from `phage_host_associations` while still readable; a
  tested non-interaction kept with its denial as a flag; `Host_Source_DB: none` recorded without a
  dangling join; and a second source referencing the first with no copied sequences.
- **11 — a published synergy dataset.** The licence gate failing closed on an unrecognised licence;
  every published count reproduced exactly; 34,496 measurements over 7 metrics, with 24 values the
  paper reports bare stored bare; two metrics per microscope image; and sublethal ciprofloxacin and
  cephalexin both enlarging the plaques, recomputed from 1,556 individual plaques in one SQL join.

## Running them

In the analysis container (see [Analysis Container](guides/analysis-guide.md)):

```bash
docker compose up -d analysis      # Jupyter Lab on http://localhost:8888
```

The notebooks write results under `/results/<notebook name>/` (`./outputs` on the host; set
`PBI_RESULTS_DIR` to change it).

The notebooks' [README](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/README.md)
lists every section of every notebook.
