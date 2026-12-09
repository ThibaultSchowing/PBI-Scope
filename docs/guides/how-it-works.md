# How PBI-Scope works

PBI-Scope downloads public phage data from [PhageScope](https://phagescope.deepomics.org/), adds
any private datasets you supply, fetches a reference genome from NCBI RefSeq for each host, and
builds one queryable product from all of it: a DuckDB database for metadata, indexed FASTA files
for sequences, GFF3 annotations and BLAST databases. Everything runs in Docker, and every build
records what went into it.

## Three containers, one data volume

| Service | Does | You use it for |
|---|---|---|
| `pipeline` | builds the data product (Snakemake) | running a build — once, then after upstream updates |
| `analysis` | Jupyter Lab / VS Code with the `pbi` package | notebooks, scripts, model training — **the main interface** |
| `api` | REST API over the same data | quick lookups, other languages, several users sharing one machine |

All three mount the named volume `pbi-data`, so the build is written once and read by everyone.
Pipeline logs and reports go to `./pipeline_logs`, analysis outputs to `./outputs`. An optional
`n8n` container shows the API driving automated workflows ([n8n](n8n-integration.md)). You can
also add containers of your own, in R or anything else that reads DuckDB
([Custom Containers](custom-containers.md)).

## What the pipeline does

`workflow/Snakefile` includes one module per stage:

| Stage | Module | What happens |
|---|---|---|
| 1. Public data | `phagescope.smk` | download metadata, genomes, proteins and feature tables for 26 PhageScope sources; record a provenance sidecar for every file |
| 2. Annotations | `gff3.smk` | download and index the GFF3 gene annotations |
| 3. Host evidence | `provenance.smk` | reconcile each phage's host with PhageScope's host-provenance snapshot: predicted (BLAST / DeepHost) or source-provided |
| 4. Sequences | `sequences.smk` | merge per-source FASTA into one phage and one protein file, and index them |
| 5. Hosts | `hosts.smk` | parse the free-text `Host` field, resolve each host to an NCBI assembly, download the genomes |
| 6. Database | `database.smk` | merge metadata under the schema contracts, build and optimise DuckDB, write the validation report |
| 7. BLAST | `blast.smk` | build five BLAST databases: phages, proteins, hosts, private, combined |

**Private data** in `private_data/<Source_DB>/` are validated source by source and ingested
alongside the public data when valid; see [Private Data Ingestion](private-data-ingestion.md).
`benchmarking.smk` only names where per-step resource measurements are written
([Benchmarking](../developer/benchmarking.md)).

!!! warning "The first build takes about 17 hours — it is not stalled"
    The measured build took 16 h 43 min, 13 h of it downloading host genomes from NCBI one by one,
    and needed up to 420 GB of free disk space. BLAST database building also runs for a long time
    with little output. Later runs reuse what is already downloaded. Full figures in
    [Installation → Requirements](installation.md#requirements).

## What you get

| Output | Holds |
|---|---|
| `phage_database_optimized.duckdb` | all metadata: phages, proteins, hosts, associations, annotations, provenance — [Database](../database/overview.md) |
| `all_phages.fasta`, `all_proteins.fasta` (+ indexes) | every public sequence, one random-access file each |
| `host_fasta_mapping.json` | host ID → host genome FASTA |
| `private_phage_mapping.json` | private phage sequences, when private data are present |
| `gff3/`, `gff3_index.json` | gene annotations, one seek per phage |
| `blast_db/` | the five BLAST databases |
| `pipeline_logs/` | logs, HTML reports and provenance manifests — [Pipeline Logs](logging.md) |

Host genomes are kept as individual FASTA files rather than in DuckDB: they are large and only ever
read whole, so a mapping file is enough.

## What a build records about itself

Every public file downloaded gets a sidecar with its URL, retrieval time, size, SHA-256, HTTP
`ETag` / `Last-Modified`, detected columns and a schema fingerprint. These are consolidated into
`pipeline_logs/csv/public_data_manifest.csv` and loaded into the database with the run's own record:

| Table | One row per | Answers |
|---|---|---|
| `dataset_provenance` | downloaded file | was this input complete, and is it the same as last time? |
| `pipeline_run_provenance` | pipeline run | which provider release and snapshot date, which `pbi_version` and `git_commit` |
| `database_build_provenance` | database file | which code wrote *this* database (differs after a partial rebuild) |
| `dim_host_provenance` | public phage record | the upstream evidence behind its host |

```sql
SELECT status, COUNT(*) FROM dataset_provenance GROUP BY status;
SELECT provider_release, provider_snapshot_date, pbi_version, git_commit FROM pipeline_run_provenance;
SELECT database_build_timestamp, git_commit FROM database_build_provenance;
```

The upstream snapshot is pinned in `workflow/config/config.yaml` under `public_data_provider`
(currently profile `phagescope_v2`, snapshot 2026-07-05). Notebook
[`06_reproducibility`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/06_reproducibility.ipynb)
walks through all of it and re-hashes the inputs.

## Next

- [Installation](installation.md) — requirements and the first build
- [Notebooks](../notebooks.md) — find the worked example for your question
- [`pbi` package](pbi-package.md) or [REST API](../api/overview.md) — the two ways in
