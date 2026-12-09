# Command reference

The commands you actually need, Docker first. Run them from the repository root on the machine that
holds the data.

!!! info "Paths inside the containers"
    | Path | Holds |
    |---|---|
    | `/data/processed/databases/phage_database_optimized.duckdb` | the database |
    | `/data/processed/` | merged FASTA files and indexes, GFF3, BLAST databases, mappings |
    | `/data/intermediate/fasta/hosts/` | host genomes — **keep these**, retrieval depends on them |
    | `/pipeline-logs/` | logs, reports, provenance manifests (`./pipeline_logs` on the host) |
    | `/results/` | analysis outputs (`./outputs` on the host, analysis container only) |

## Services

```bash
docker compose build                 # build all images (or: build pipeline | analysis | api)
docker compose up -d analysis        # Jupyter Lab, http://localhost:8886 on the server
docker compose up -d api             # REST API, http://localhost:8000/docs
docker compose up -d n8n             # optional example; needs N8N_ENCRYPTION_KEY and PBI_API_KEY in .env

docker compose ps                    # what is running
docker compose logs -f api           # follow a service's log
docker compose restart api           # e.g. after a rebuild of the database
docker compose stop                  # stop everything; data are kept
```

From your laptop, one tunnel reaches all three:

```bash
ssh -L 8888:localhost:8886 -L 8000:localhost:8000 -L 5678:localhost:5678 user@your-server
```

## Running the pipeline

!!! warning "Before any run"
    - A full build takes **about 17 hours** and downloads from PhageScope and NCBI. Run it inside
      `tmux` or `screen`. Requirements: [Installation](../guides/installation.md#requirements).
    - **Back up `pipeline_logs/` first.** Snakemake deletes a rule's outputs before re-running it,
      so a rebuild overwrites the previous run's logs and reports.

```bash
# Full build (the image's default command)
docker compose run --rm pipeline

# See what would run, without running anything
docker compose run --rm pipeline \
  snakemake -n --cores 4 --use-conda --conda-prefix /cache/conda
```

The pipeline container starts in `/app/workflow`, where `snakemake` finds the `Snakefile`. For a
partial run, define the common part once in your shell, then append what the table says:

```bash
SMK="snakemake --cores 4 --use-conda --conda-prefix /cache/conda --printshellcmds"
docker compose run --rm pipeline $SMK --forcerun download_host_genomes
```

| To… | `docker compose run --rm pipeline` … |
|---|---|
| rebuild only the database (after a code change in the database scripts) | `$SMK --forcerun create_duckdb -- /pipeline-logs/reports/database_validation.html` |
| re-resolve and re-download hosts | `$SMK --forcerun download_host_genomes` |
| … ignoring the 120-day host-resolution cache | `$SMK --forcerun download_host_genomes --config reuse_host_resolution_cache=false` |
| re-download and re-merge the metadata tables | `$SMK --forcerun download_all_tsvs merge_phage_metadata_tsvs` |
| continue after an interruption | `$SMK --rerun-incomplete` |
| keep going past a failing job | `$SMK --keep-going` |
| see why each job runs | `$SMK -n -r` |

`--forcerun` also re-runs everything downstream of the named rule.

**Small test build.** `workflow/Snakefile.ci` builds 2 of the 26 sources in minutes:

```bash
docker compose run --rm pipeline \
  snakemake --cores 2 --use-conda --conda-prefix /cache/conda --snakefile workflow/Snakefile.ci
```

**Measured build.** `scripts/run_pipeline_benchmark.sh` runs the pipeline while recording time,
memory, CPU and disk use; start with `--ci` or `--dry-run`. See [Benchmarking](../developer/benchmarking.md).

## Looking at the data

Easiest from the analysis container, which has DuckDB, Python and the `pbi` package:

```bash
docker compose exec analysis python -c "
import duckdb
c = duckdb.connect('/data/processed/databases/phage_database_optimized.duckdb', read_only=True)
print(c.sql('SELECT Source_DB, COUNT(*) AS phages FROM fact_phages GROUP BY 1 ORDER BY 2 DESC'))
"
```

Always open the database **read-only** — the API and notebooks may have it open too.

To copy the database out of the volume, use the volume's real name. Compose prefixes it with the
project name, so it is usually `pbi-scope_pbi-data`; check with `docker volume ls`.

```bash
docker volume ls | grep pbi-data
docker run --rm -v pbi-scope_pbi-data:/data:ro -v "$PWD":/out alpine \
  cp /data/processed/databases/phage_database_optimized.duckdb /out/
```

!!! danger "`-v pbi-data:/data` with the wrong name creates a new, empty volume"
    Docker does not complain: the command runs against an empty directory. If a listing comes back
    empty, check the volume name before anything else.

Useful queries are in [Database](../database/overview.md) and notebook
[`01_database_exploration`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/01_database_exploration.ipynb).
Join tables on `(Phage_ID, Source_DB)`, never `Phage_ID` alone.

## The `pbi` command line

Available in the analysis container, or after `pip install -e .`:

```bash
pbi validate-private                          # check ./private_data before a build
pbi validate-private --path /path/to/root

pbi get-gff3 NC_001416.1                      # one phage's GFF3 annotation

pbi blast-search --list-databases             # which BLAST databases are built
pbi blast-search "ATGCGTTTACG..." --program blastn --db phages --max-hits 10
pbi blast-search --input query.fasta --program blastp --db proteins --output hits.csv
pbi blast-diagnose --test-search              # check the BLAST installation
```

## Checking the API

```bash
curl http://localhost:8000/health
curl "http://localhost:8000/phage-metadata?where=Source_DB%20%3D%20%27RefSeq%27&limit=5"
curl "http://localhost:8000/phage-host-pairs?host_evidence=source_provided_unspecified&limit=5"
curl http://localhost:8000/phage/NC_001416.1/sequence
curl -X POST http://localhost:8000/query -H "Content-Type: application/json" \
  -d '{"query": "SELECT Source_DB, COUNT(*) FROM fact_phages GROUP BY 1"}'
```

Add `-H "X-API-Key: $PBI_API_KEY"` when `PBI_API_KEY` is set. Every endpoint:
[API Reference](../api/overview.md), or `http://localhost:8000/docs`.

## Disk space and cleaning up

```bash
docker system df -v | grep pbi       # size of each volume
./cleanup_cache.sh                   # remove the Snakemake/conda cache volume; data are kept
```

After a successful build you can delete `/data/raw` and the per-source folders under
`/data/intermediate` **except `fasta/hosts`** (the host genomes) to go from ~413 GB to ~278 GB.

!!! danger "These delete the build"
    `docker compose down -v` and `docker system prune --volumes` remove the `pbi-data` volume —
    17 hours of work. Never use them to "clean up" unless that is what you want.

## Troubleshooting

| Symptom | Look at |
|---|---|
| a rule failed | its log under `pipeline_logs/logs/` (named after the rule), then [Pipeline Logs](../guides/logging.md) |
| many host downloads failed | `pipeline_logs/logs/host_download_failures.log`; set `NCBI_API_KEY` in `.env` (10 instead of 3 requests per second) |
| the pipeline looks stuck | `docker stats` — host download and BLAST building run for hours with little output |
| a notebook kernel died | it ran out of RAM; see [Analysis Container](../guides/analysis-guide.md#running-out-of-ram) |
| "database is locked" | something opened it read-write; open it with `read_only=True` |
| an image behaves oddly after an update | `docker compose build --no-cache <service>` |

## Without Docker

Possible, but you manage conda, paths and disk space yourself:

```bash
conda env create -f workflow/envs/base_environment.yaml && conda activate snakemake_base
pip install -e .
./run_local.sh            # or: snakemake --directory workflow --cores 4 --use-conda
```

Set `NCBI_EMAIL` (and ideally `NCBI_API_KEY`) in your environment first.
