# Architecture

## Purpose
Build an ML-ready phage–host interaction data product from:
1. PhageScope public data (26 sources: Genbank, RefSeq, PhagesDB, IMGVR, MetaVR, …)
2. Optional private datasets in `private_data/<Source_DB>/`
3. Host genomes resolved from host names → NCBI Assembly (RefSeq `GCF_` preferred)

## Containers (`docker-compose.yml`)

| Service | Image | Mounts | Port |
|---------|-------|--------|------|
| `pipeline` | `workflow/Dockerfile` (Snakemake + conda envs) | `pbi-data`→`/data` rw, `pbi-cache`→`/cache` rw, `./private_data`→`/private-data` rw, `./pipeline_logs`→`/pipeline-logs` rw | — |
| `analysis` | `Dockerfile.analysis` (Jupyter Lab + pbi) | `/data` ro, `./notebooks`→`/workspace` rw, `./outputs`→`/results` rw, `./src`→`/app/src` ro, private/logs ro | host 8886 → 8888 |
| `api` | `Dockerfile.api` (FastAPI) | `/data` ro | 8000 |
| `n8n` | `n8nio/n8n` — optional example only | `n8n-data` | 5678 |

Users reach Jupyter/API via SSH tunnel (`-L 8888:localhost:8886 -L 8000:localhost:8000`).

## Path / env-var resolution (two different variables!)

- **Pipeline (Snakefile):** config paths are written as `/data/...`, `/pipeline-logs/...`,
  `/private-data/...` and rewritten by `_rewrite_path_prefix()` using
  `PBI_DATA_DIR` (default `data`), `PBI_LOGS_DIR` (default = data dir), `PBI_PRIVATE_DATA_DIR`
  (default `private_data`). This lets the workflow run outside Docker.
- **pbi package:** `pbi.get_default_paths()` uses `DATA_PATH` (→ `/data/processed` in
  containers); falls back to `<repo>/data/processed` locally. Private: `PBI_PRIVATE_DATA_DIR`.
- API key: `PBI_API_KEY` (if set, middleware requires `X-API-Key` header).

## Data flow

```
PhageScope API ──[phagescope.smk]──> /data/raw (TSVs, tar.gz FASTA)
   └─ mergers (schema contracts) ──> /data/intermediate/csv/merged/*.csv
                                     /data/intermediate/fasta/{phages,proteins}/<src>.fasta
GFF3 ──[gff3.smk]──> /data/processed/gff3 + gff3_index.json
merged phage metadata ──[hosts.smk]──> host token resolution (cached 120 d)
   ──> NCBI download ──> /data/intermediate/fasta/hosts/*.fna + host_fasta_mapping.json
private_data/ ──[prepare_private_sources / prepare_private_sequences]──> manifest + mappings
all of the above ──[database.smk]──> phage_database.duckdb ──optimize──> phage_database_optimized.duckdb
FASTA ──[sequences.smk]──> all_phages.fasta / all_proteins.fasta + .fai (pyfaidx)
──[blast.smk]──> /data/processed/blast_db/{phages,proteins,hosts,private,combined}
```

Logs, CSV side outputs (host resolution, provenance manifests) and HTML reports go to
`/pipeline-logs/{logs,csv,reports}` = `./pipeline_logs/` on the host.

## Provenance
`build_public_data_provenance_manifest.py` records URLs, checksums, response headers and a
pinned snapshot (`public_data_provider.snapshot_date` in config) → `dataset_provenance` and
`pipeline_run_provenance` tables in DuckDB.
