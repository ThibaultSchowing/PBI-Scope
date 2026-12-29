# PBI-Scope Jupyter Notebooks

This directory contains Jupyter notebooks for exploring and analyzing the PBI-Scope phage genomics database.

## Main Notebooks

These notebooks form a progressive, user-oriented guide for working with PBI-Scope data.
Run them in order for a complete introduction, or jump to the notebook that suits your goal.

### 📄 `00_pipeline_logs.ipynb` — Pipeline logs: what ran, what was checked, what was corrected
Parses the logs and reports under `/pipeline-logs` and cross-checks numbers that different steps report
independently; every cross-check is recorded as an invariant and tabulated at the end:
- Run overview (steps completed, failures) and the download manifest as a source × feature grid
- Merge and index accounting: *merged = written + duplicates* for phage and protein FASTA
- **Sequence collisions:** IMG/VR and MetaVR share 22,720 accessions — identical genomes stored once;
  their protein sets differ and the IMG/VR copy is served (a documented limitation)
- Host resolution on the `(Phage_ID, Source_DB)` key, confidence × resolution path, the `Ambiguous` flag
- `host_download.log` grouped by message type, including the "ambiguous" boilerplate trap and an hourly timeline
- Host FASTA QC, host-evidence reconciliation, database validation report, and the run's resource profile

### 📊 `01_database_exploration.ipynb` — Database structure and exploration
The database's structure first, then a measured tour of its contents:
- Every table and view, grouped by role, with row counts and whether it carries the `(Phage_ID, Source_DB)` key
- Key diagram and a worked example of why joining on `Phage_ID` alone duplicates rows
- Phages by source, completeness, lifestyle (incl. MetaVR's `-` / `filtered`), length and GC
- Host genomes, host concentration, associations and their **host evidence** (`predicted` vs source-provided), the `host_evidence` filter
- Coverage funnel from all records to source-provided, high-quality pairs
- Sequence spot-check: served sequences vs. `Length` / `GC_content`, host genomes vs. `Genome_Length`
- Private data in brief

### 🔬 `02_sequence_retrieval.ipynb` — Retrieving sequences with the `pbi` package
How the package is used, and where its identifiers bite:
- What `pbi.quick_connect()` resolved (paths, indexes, host mapping) and the lazy FASTA loading
- Metadata queries, `where_clause` with `ORDER BY` / `LIMIT` / `OFFSET`, and sequences one at a time
- **Verifying what came back:** 300 phages checked against their recorded `Length` and `GC_content`
  (note PhageScope's GC denominator includes ambiguous bases)
- Batch shapes: query-based retrieval, phage–host pairs with sequences, and the batch iterator
- **Identifier pitfalls:** `(Phage_ID, Source_DB)` and the cost of the `Phage_ID`-only join; shared
  `Protein_ID`s between IMG/VR and MetaVR, with the stored FASTA header showing which source won
- Private data, including the metadata that private rows do *not* carry (`Length`, `GC_content`)
- ⏱ Expect ~20 minutes: the protein-identifier section opens the 70-million-record protein index

### 🤖 `03_ml_streaming.ipynb` — Building an ML dataset, and measuring what it leaks
Dataset construction for machine learning, with the methodological traps measured rather than asserted:
- Positives and their **host evidence** — about two thirds of phage–host links are computational
  predictions (BLAST, DeepHost); the `host_evidence` filter restricts training to source-provided links
- Negative generation: random, GC-based (`min_gc_difference`) and taxonomy-based, all seeded
  (`seed=`) so a dataset can be rebuilt exactly
- **Leakage, quantified:** the same model trained with and without GC features, on negatives sampled by
  GC difference — near-perfect ROC-AUC collapses once the sampling criterion is removed from the
  features — and a random split compared against a host-disjoint split
- Streaming at sequence scale: `PhageHostStreamingDataset`, `PhageHostIndexedDataset`, the
  `missing_hosts_csv` record of skipped pairs, and a guard against evidence-filtered positives
  reappearing as negatives

### 📦 `04_data_release_exploration.ipynb` — Data Release Exploration
> ⚠️ **Out of date.** The release layout changed after this notebook was written; it will be updated
> with the next data release and is the one notebook committed with failing cells.

Standalone release-consumer notebook distributed alongside the Zenodo data release (no PBI package required — only `duckdb` and `pandas`):
- Structured introduction: purpose, expected inputs, requirements
- Connect to the DuckDB database in read-only mode and verify all tables
- Explore phage metadata: source distribution, genome length, GC content, lifestyle, host organisms
- Inspect annotation coverage per phage (proteins, terminators, AMR genes, CRISPR, etc.)
- Browse all CSV files in `phages/` and `hosts/` with row counts and column previews
- Host download status from JSON files
- Clickable links to HTML data-merging and validation reports in `reports/`
- Example cross-table SQL queries (marked as optional)

### 🗺️ `05_end_to_end_walkthrough.ipynb` — End-to-end walkthrough
One pass through the whole data path, in the order a new user should ask the questions — the best first read:
1. Can this build be trusted? — provenance, snapshot date, code revision
2. What is in it? — records, hosts, associations and their evidence
3. One question, asked properly — a phage–host subset on `(Phage_ID, Source_DB)`, filtered by evidence
4. Sequences, verified against the metadata they are supposed to match
5. A small analysis, then the same thing at scale through the streaming datasets
- Every step's result recorded as a pass/fail check; outputs under `<results>/05_end_to_end_walkthrough/`

### 🔒 `06_reproducibility.ipynb` — Reproducibility: how a build is identified, verified and repeated
Explains and checks the three pillars of a reproducible build:
- **Code identity:** `pbi_version` and `git_commit` stamped into the database; partial rebuilds made visible
- **Input identity:** per-file SHA-256 and schema fingerprints, re-hashed against the files on disk;
  versioned NCBI accessions and the resolution cache; the pinned host-evidence snapshot
- **Deterministic processing:** seeded negative sampling demonstrated (same seed → same set, fingerprinted)
- Recorded software and hardware, an explicit table of what is *not* reproducible and how it is mitigated,
  rebuild commands, and what to report with a result

### 🧬 `07_gff3_annotations.ipynb` — GFF3 gene annotations, and how much of the data they cover
Working with phage gene annotations stored in GFF3 format:
- How the index works: `phage_id → (file, byte offset, length)`, so one annotation is one seek
- Retrieving and parsing one phage's GFF3 into a DataFrame; memory-efficient line iteration
- **Coverage audit:** 95.9% of phage records have an indexed annotation — the notebook identifies
  which sources are missing and why (NCBI-format files, header keys with trailing text, and shared
  IMG/VR / MetaVR accessions collapsing to one entry), all of them index-builder limitations
- Cross-check of GFF3 CDS features against `dim_proteins`

### 🌐 `08_api_client.ipynb` — The REST API, and what the HTTP hop costs
Everything the API offers, with the boundary measured rather than assumed:
- Health, metadata queries and the `host_evidence` filter over HTTP (including the `400` answers)
- Sequences one at a time, by SQL batch and by identifier list; FASTA endpoints; genomes; GFF3
- Read-only enforcement (a write statement is refused)
- **What the API does not serve:** private sequences stay out of the data volume, so a private phage's
  metadata answer while its sequence is a `404` — shown, with the compose change that would enable it
- BLAST over HTTP, and a measured comparison of one-request-per-sequence vs a batched request vs the
  `pbi` package reading the FASTA index directly
- Remote access via SSH tunnel

### 🔍 `09_blast_search.ipynb` — BLAST search, verified against the data it came from
Sequence similarity search against the five pre-built databases, each search checked rather than shown:
- Database inventory and sizes; `blastn` and `blastp` self-hit verification (a known sequence must find
  its own record, full length, 100% identity)
- **What the hit identifiers mean:** `sseqid` is the first FASTA header token, so phage hits carry the
  `Phage_ID` (not unique across sources) and *protein* hits carry the **phage** identifier — resolved
  back to proteins through `dim_proteins`
- `search_and_annotate`'s `source_db` is a guess from the identifier, contrasted with the real join
- Multi-sequence FASTA searches, the `private` and `combined` databases, an e-value sweep, and
  `query_hash` for caching
- Timeouts and `num_threads` for the large databases

### 🧪 `10_interactions_and_compounds.ipynb` — The interaction schema, checked against itself
What replaced "one free-text label on a pair" in 0.10.0: an identity, three tables and an escape hatch.
Unlike the others, **this notebook builds its own small database** — a contract is better shown on two rows
a reader can see in full than on 1.35 million they cannot, and it therefore runs on a laptop with no
pipeline run, no Docker volume and no download:
- `Interaction_ID` as a **content hash of the row**: recomputed from the CSV alone, idempotent on
  re-ingestion, and what keeps two assays of one pair apart
- Conditions, compounds and doses: a free-text agent name resolved to an **InChIKey** with its PubChem
  cross-references, and a dose stored both as written and normalised to mg/L where that is meaningful
- **What reaches `phage_host_associations` and what deliberately does not** — a conditioned observation
  stays out of it, which is why the recommended layout pairs a control with each treated row
- A tested **non**-interaction: the denial travels with the row as a flag rather than deleting it, because
  a laboratory-verified negative is the best negative there is
- `Host_Source_DB: none` — a strain tested but never deposited, recorded without handing every downstream
  join a `Host_ID` it cannot resolve
- Two sources about the same strains, with no copied sequences, and the `source.yaml` declaration that
  makes the reference legal

### 💊 `11_antibiotic_synergy_dataset.ipynb` — A published synergy dataset, end to end
The same walk on real data: the phage–antibiotic synergy deposit of Bulssico *et al.* (2023), fetched from
its archive, converted, validated, ingested and queried. Downloads one 0.8 MB workbook and three reference
genomes (~5 MB); needs `openpyxl` and builds its own database.
- `pbi datasets list / show / fetch`, the **licence gate that fails closed**, and why the *version* DOI and
  the **sequence** checksum are what get pinned
- 34,496 measurements resolving to a countable set of observations, with the published values beside the
  raw plaques and cells they summarise — including **24 values the paper reports bare**, stored bare
- Two metrics measured on one microscope image, recombinable through `Readout` + `Observation_Index`
- **One question answered in SQL:** does sublethal ciprofloxacin change the plaque radius? (It does, and so
  does cephalexin — recomputed from 1,556 individual plaques)
- What the adapter deliberately omits and why, and the traps in the workbook: a compound name with a
  trailing space, headers in U+00B5 MICRO SIGN, and a figure whose phage is **T5, not HK620**

## Subdirectories

### `_shared/`
Shared Python utilities imported by the notebooks:
- `notebook_utils.py` — `print_env_info()`, `get_results_dir()`, `print_provenance()` helpers

### `exploration/`
Development notebooks used while building the database. Useful as historical reference:
- `expl_1_Fasta.ipynb` — Initial FASTA file exploration
- `expl_2_TestDB.ipynb` — Database testing and validation
- `expl_3_hostgenomes.ipynb` — Host genome retrieval and processing

### `bin/`
Previous versions of the main notebooks, kept for reference:
- `quality_control.ipynb` — Predecessor to `01_database_exploration.ipynb`
- `use_1_pbi.ipynb` — Predecessor to `02_sequence_retrieval.ipynb`
- `ml_1_phage_host_dataset.ipynb` — Predecessor to `03_ml_streaming.ipynb` (ML part)
- `example_streaming_ml.ipynb` — Predecessor to `03_ml_streaming.ipynb` (streaming part)
- `analysis_direct_access_guide.ipynb` — Direct DuckDB access guide

## Getting Started

### Using the Analysis Docker Service (Recommended)

```bash
# Start the analysis container
docker compose up -d analysis

# Access Jupyter Lab at http://localhost:8888
```

Container paths:
- Notebooks workspace (editable): `/workspace` (mounted from `./notebooks`)
- Durable analysis outputs: `/results` (mounted from `./outputs`)
- Pipeline logs (read-only): `/pipeline-logs` (mounted from `./pipeline_logs`)

> ⚠️ **Security Note**: The analysis service runs Jupyter Lab without authentication for local development convenience. Do not expose port 8888 to untrusted networks. For remote access, use SSH tunneling.

### Local Development

```bash
# Install the `pbi` package
pip install -e .

# Start Jupyter Lab from the project root
jupyter lab

# Navigate to the notebooks/ directory
```

## Key Concepts

### Missing Sequences
When iterating over phage-host pairs, warnings like the following are expected:
```
⚠️  Host sequence not found for ID: GCF_979243125_1
```
This happens because not every phage has a host genome downloaded. The code automatically **skips** such pairs while keeping the warning. This is the correct behavior — a stream of phage-host pairs must have both sequences available.

### Connection Pattern
All notebooks use the same connection pattern:
```python
import pbi
retriever = pbi.quick_connect()  # auto-detects database and FASTA paths
# ... work with retriever ...
retriever.close()
```

## Troubleshooting

### Kernel Crashes / Out of Memory
- Use `LIMIT` to work with smaller datasets first
- Use the streaming/batch iterator approach for large datasets
- Use DuckDB aggregations instead of loading everything into pandas

### Database Lock Error
Always use read-only connections (the `pbi` package does this by default):
```python
conn = duckdb.connect(db_path, read_only=True)
```

### Path Not Found
- **In Docker:** Paths like `/data/processed/...` are set automatically via `DATA_PATH`
- **Locally:** Set the `DATA_PATH` environment variable or use project-relative paths

## Analysis Output Structure (`/results`)

Notebooks save generated artifacts outside `./notebooks` to keep notebook sources clean.
Recommended structure:

```
/results/
  05_end_to_end_walkthrough/
  06_reproducibility/
  07_gff3_annotations/
  01_database_exploration/
    tables/
    figures/
  02_sequence_retrieval/
    tables/
    figures/
  03_ml_streaming/
    tables/
    figures/
  04_data_release_exploration/
    tables/
    figures/
```

In the repository this maps to `./outputs/`.

## Additional Resources

- [PBI Package Guide](../docs/guides/pbi-package.md)
- [Analysis Guide](../docs/guides/analysis-guide.md)
- [Machine Learning Guide](../docs/guides/machine-learning.md)
- [Docker Guide](../docs/guides/docker-guide.md)
- [PBI-Scope Documentation](https://thibaultschowing.github.io/PBI-Scope/)
