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

### 🔬 `02_sequence_retrieval.ipynb` — Sequence Retrieval with the PBI Package
Complete guide to retrieving data using the `pbi` Python package:
- Connecting to the database with `pbi.quick_connect()`
- Querying phage and host metadata with filtering
- LIMIT / OFFSET pagination
- Retrieving DNA sequences (phage, host, protein)
- Phage-host pairs with sequences as DataFrames
- Batch iteration for large datasets

### 🤖 `03_ml_streaming.ipynb` — AI/ML with Phage-Host Data
End-to-end machine learning workflow from raw data to model training:
- **Part 1 (DataFrame approach):** EDA, feature engineering, negative example generation, Random Forest baseline
- **Part 2 (Streaming approach):** Memory-efficient `PhageHostStreamingDataset`, `PhageHostIndexedDataset`, batch iterators, custom transforms, train/test splitting

### 📦 `04_data_release_exploration.ipynb` — Data Release Exploration
Standalone release-consumer notebook distributed alongside the Zenodo data release (no PBI package required — only `duckdb` and `pandas`):
- Structured introduction: purpose, expected inputs, requirements
- Connect to the DuckDB database in read-only mode and verify all tables
- Explore phage metadata: source distribution, genome length, GC content, lifestyle, host organisms
- Inspect annotation coverage per phage (proteins, terminators, AMR genes, CRISPR, etc.)
- Browse all CSV files in `phages/` and `hosts/` with row counts and column previews
- Host download status from JSON files
- Clickable links to HTML data-merging and validation reports in `reports/`
- Example cross-table SQL queries (marked as optional)

### 🗺️ `05_end_to_end_walkthrough.ipynb` — End-to-End Walkthrough
Guided, user-oriented journey through the full PBI data path in one notebook — ideal as a first read:
1. Pipeline provenance check (did the pipeline run? which snapshot?)
2. Database at a glance (counts, coverage)
3. Query a biologically meaningful phage–host subset
4. Retrieve phage DNA sequences with O(1) FASTA access
5. Downstream analysis snapshot (genome length / GC distribution)
- Connects the dots between all other notebooks
- Outputs saved under `<results>/05_end_to_end_walkthrough/`

### 🔒 `06_reproducibility.ipynb` — Reproducibility: how a build is identified, verified and repeated
Explains and checks the three pillars of a reproducible build:
- **Code identity:** `pbi_version` and `git_commit` stamped into the database; partial rebuilds made visible
- **Input identity:** per-file SHA-256 and schema fingerprints, re-hashed against the files on disk;
  versioned NCBI accessions and the resolution cache; the pinned host-evidence snapshot
- **Deterministic processing:** seeded negative sampling demonstrated (same seed → same set, fingerprinted)
- Recorded software and hardware, an explicit table of what is *not* reproducible and how it is mitigated,
  rebuild commands, and what to report with a result

### 🧬 `07_gff3_annotations.ipynb` — GFF3 Gene Annotations
Working with phage gene annotations stored in GFF3 format:
- Initialize `GFF3Retriever` and explore the index
- Retrieve raw GFF3 content for specific phages
- Parse GFF3 into structured DataFrames (CDS features, products)
- Memory-efficient line iteration for large files
- Integration with phage metadata from DuckDB

### 🌐 `08_api_client.ipynb` — API Client
Querying the database through the REST API without loading the full `pbi` package locally:
- Health checks and database statistics
- Filtered phage/host metadata queries
- Single sequence retrieval and SQL exploration
- Remote access via SSH tunnel

### 🔍 `09_blast_search.ipynb` — BLAST Search
Sequence similarity search against the pre-built BLAST databases:
- Check database build status with `BlastSearcher.list_databases()`
- Nucleotide (`blastn`) and protein (`blastp`) searches
- Custom timeouts and threading for large databases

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
