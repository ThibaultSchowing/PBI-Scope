# Installation Guide

PBI-Scope is designed to run with Docker.

## Requirements

Everything but Docker itself is installed inside the containers. The figures
below are derived from a measured full build of all 26 source datasets (see
[Benchmarking](../developer/benchmarking.md)); they are not guesses, but nor were
they each re-tested on a smaller machine. "Our server" below means an Intel Xeon
E5-2650 @ 2.00 GHz (16 physical / 32 logical cores), 377.8 GiB of RAM, ext4 on a
mechanical hard disk — so the figures that depend on storage speed are a floor,
and solid-state storage does better.

**Software**

- Docker 20.10+
- Docker Compose 2+
- An NCBI e-mail address in `.env`; an NCBI API key is optional, free, and
  raises the permitted request rate about tenfold

### To build the database yourself

| Resource | Minimum | Measured on our server | Notes |
|---|---|---|---|
| Processor cores (CPU) | 2 | 8 | Host-genome download runs alone and spends its time waiting for NCBI (12.9 h of a 16.7 h build), so extra cores do not shorten a first build much. |
| RAM (memory) | **64 GB** | 82 GiB peak | The peak is several tasks running at once. The two largest single stages are the per-source data-profiling reports (52 GiB each) and building the protein sequence lookup table (37 GiB). Skipping the profiling reports brings the requirement to about 48 GB, but there is no configuration flag for that today — see the note below. |
| Free disk space during the build | **420 GB** | 413 GiB peak | Downloads, per-source extracts and finished products coexist. Giving only the retained size makes the build fail late, after hours of downloading. |
| Disk space kept afterwards | **280 GB** for everything; 146 GB without the local BLAST databases; 37 GB for the database and annotations only | 278 GiB | BLAST databases 132 GiB, merged sequence files and lookup tables 73 GiB, host genomes 36 GiB, GFF3 annotations 21 GiB, DuckDB database 16 GiB. |
| Network | ~55 GB downloaded | 18.8 GB of source archives + 5,515 host genomes | A first build is mostly a bulk download. |
| Time | ~17 h unattended | 16 h 43 min | Rebuilds that reuse the download cache and the 120-day host-resolution cache are far shorter; the database stages alone take minutes. |

!!! warning "Disk space is the one that bites"
    Host reference genomes live under `/data/intermediate/fasta/hosts` and are
    **part of the product**, not scratch space. `/data/raw` and the per-source
    extracts under `/data/intermediate` *other than* `fasta/hosts` can be
    deleted after a successful build; deleting all of `/data/intermediate` would
    remove every host genome and break phage-plus-host retrieval.

!!! note "There is no switch for the profiling reports yet"
    The per-source data-profiling reports (`reports/<feature>_report.html`) are
    the single heaviest stage at 52 GiB of RAM, and they are listed in
    `rule all`, where they also *trigger* the download and merge of the metadata
    tables. Dropping them from `rule all` without also requesting the merged
    files (`<feature>_merged_output`) would skip the metadata entirely, so this
    is not a one-line change today. Making them opt-out through
    `workflow/config/config.yaml` is recorded in
    [Future Steps](../future-steps.md).

### To use a database somebody else built

Reading a finished build is far cheaper than making one — measured on the same
server:

| What you open | RAM (memory) | First-use cost |
|---|---|---|
| The DuckDB database only (metadata: filtering, counting, pair lists) | 0.7 GiB | under 2 s |
| …plus phage sequences, via the lookup table | 1.4 GiB | one-off 69 s to read 1,327,915 entries |
| …plus protein sequences, via the lookup table | 42.8 GiB | 17 min to read 70,523,353 entries |

So metadata work and phage-sequence retrieval are comfortable on a laptop, and
streamed training keeps RAM use flat however many pairs you iterate over. Bulk
access to the 70.5 million protein sequences is the one demanding case: it wants
a machine of the same class as the build machine, or the REST API, where one
server holds the lookup table open and many clients share it.

## 1) Clone and configure

```bash
git clone https://github.com/ThibaultSchowing/PBI-Scope.git
cd PBI-Scope

# Copy the example env file and open it to fill in NCBI credentials:
cp .env.example .env
# Set NCBI_EMAIL=your.email@example.com (and NCBI_API_KEY if you have one)

# Append your host UID and GID so containers write files as your user (not root):
echo "UID=$(id -u)" >> .env
echo "GID=$(id -g)" >> .env
```

> **Why UID/GID?** Docker containers run as root by default. Without this, files
> written to bind-mounted directories (`./notebooks`, `./outputs`,
> `./pipeline_logs`) are owned by root and require `sudo` to delete or edit.
> Setting `UID`/`GID` makes containers run as your host user so all output files
> belong to you.
>
> On macOS with Docker Desktop this is handled transparently — setting the values
> is still safe and recommended for portability.

## 2) Run pipeline

```bash
docker compose build pipeline
docker compose run --rm pipeline
```

!!! warning "First run takes hours"
    On the first execution, downloading public data, resolving/downloading host genomes, merging files, and building BLAST databases are **time-consuming operations** (often 10+ hours depending on data size and network). The pipeline is not stalled — it is processing large genomic files. Subsequent runs are much faster as they reuse cached data.

Pipeline order:

1. public phage download + merge
2. private source validation/ingestion (if present)
3. host resolution/download from NCBI
4. database + indexes + GFF3 + reports
5. BLAST database build (phages, proteins, hosts, private, combined)

## 3) Start analysis container

```bash
docker compose build analysis
docker compose up -d analysis
```

> **Port mapping — quick reference**
> | Scope | Port | Where it is defined |
> |-------|------|---------------------|
> | Inside container | `8888` | `Dockerfile.analysis:57` (`EXPOSE 8888`) · `Dockerfile.analysis:100` (`--port=8888`) · `entrypoint.analysis.sh:33` (`--port=8888`) · healthcheck `Dockerfile.analysis:88` (`curl http://localhost:8888/api`) |
> | On host (mapped) | `8886` | `docker-compose.yml:69` (`"8886:8888"` → `host:container`) |
> Host `8886` → container `8888`. If `8886` is already in use on the host, change the left side in `docker-compose.yml:69` (e.g. `"8887:8888"`) and use that host port in the URL/tunnel below. Jupyter is always `8888` inside the container.

> ⚠️ **Security note**: The analysis container starts Jupyter Lab with authentication
> and XSRF protection **disabled** — this is intentional for local/SSH-tunnelled
> development. See the [Analysis Container Guide](analysis-guide.md#security-notice)
> for a full explanation and hardening steps before exposing the service to a network.

If remote, use an SSH tunnel (safe because traffic stays inside the encrypted SSH connection):

```bash
# host 8886 (docker-compose.yml:69) → container 8888 (Dockerfile.analysis:57)
# forward remote host:8886 to local 8888:
ssh -L 8888:localhost:8886 user@server
# if you changed the host port to 8887 in docker-compose.yml:69, use instead:
# ssh -L 8888:localhost:8887 user@server
```

Then open `http://localhost:8888` (or `http://localhost:8887` if you used the `8887:8888` mapping / `8887:localhost:8887` tunnel).

## 4) Start API container (optional)

The REST API provides a lightweight interface for querying the database without the full `pbi` package. It supports metadata queries, single sequence retrieval, and SQL exploration.

```bash
docker compose build api
docker compose up api
```

API is available at `http://localhost:8000`. See [API Reference](../api/overview.md) for endpoints.

---

## Preferred analysis access

- **Preferred**: VS Code + **Dev Containers** attached to the running `analysis` service — provides a full IDE workflow.
  See [Analysis Container Guide](analysis-guide.md) for local and remote connection instructions.
- **Stable fallback**: Jupyter Lab on `http://localhost:8888` locally (`http://localhost:8886` on the server host via `docker-compose.yml:69` `8886:8888` → `ssh -L 8888:localhost:8886 user@server`). If you remapped the host port to `8887`, use `http://localhost:8887` / `ssh -L 8887:localhost:8887`.
- **API**: Quick exploration and metadata lookups without loading the full package.

## Running out of RAM

If a notebook cell dies without a message, the operating system most likely
stopped it for using too much RAM. For large joins and bulk sequence retrieval,
query in chunks (`get_phage_host_pairs_iterator`, or the streaming dataset
classes, both of which keep RAM use flat) rather than loading a very large table
into a single variable. The one operation that genuinely needs a large machine
is bulk access to the 70.5 million protein sequences, which holds a 42.8 GiB
lookup table in RAM — see [Requirements](#requirements).

## Private data note

If you use `private_data/` sources, see [Private Data Ingestion](private-data-ingestion.md) for the required layout. Host FASTA files (`hosts/<Host_ID>.fna`) are only required when your metadata uses real `Host_ID` values — sources with `Host_ID`/`Host_name` set to `unknown` run in phage-only mode without a `hosts/` directory.

!!! danger "Example data is ingested — remove it before running"
    The repository ships a synthetic example dataset (`private_data/test_private/`). Use it to observe the expected folder structure, then **rename the folder, empty it, or delete it before running the pipeline** — anything left in `private_data/` WILL be ingested into your database.

    ```bash
    # Inspect the example structure, then remove it (keep the directory)
    ls -la private_data/
    rm -rf private_data/test_private
    ```

---

## Docker Services

PBI-Scope runs three core Docker services, plus an optional n8n example container:

| Service | Purpose | Host → Container Port |
|---------|---------|-----------------------|
| `pipeline` | Builds/updates the database | — |
| `analysis` | Read-only data access for users (preferred) — Jupyter Lab | `8886` → `8888` (`docker-compose.yml:69` `8886:8888`; container `8888` defined in `Dockerfile.analysis:57` `EXPOSE 8888` / `Dockerfile.analysis:100` `--port=8888`) |
| `api` | REST API for metadata queries, sequence retrieval, and SQL exploration | `8000` → `8000` (`docker-compose.yml:44`) |

**Optional example (not part of the core stack):**

| Service | Purpose | Host → Container Port |
|---------|---------|-----------------------|
| `n8n` | Quick example of n8n workflows calling the API (BLAST screening, API health alerts); see [n8n Workflows](n8n-integration.md) | `5678` → `5678` (`docker-compose.yml` n8n service) |

Reach all three user-facing services (Jupyter, API, n8n) with a single tunnel:

```bash
ssh -L 8888:localhost:8886 -L 8000:localhost:8000 -L 5678:localhost:5678 user@your-server
```

## Volumes and Mounts

```text
+--------------------------- docker-compose ---------------------------+
|                                                                     |
|  named volume: pbi-data  -> mounted at /data in all services        |
|  named volume: pbi-cache -> mounted at /cache in pipeline           |
|                                                                     |
|  bind mount: ./private_data  -> /private-data (rw pipeline, ro analysis)
|  bind mount: ./pipeline_logs -> /pipeline-logs (rw pipeline, ro analysis)
|  bind mount: ./notebooks     -> /workspace (analysis)
|  bind mount: ./outputs -> /results (analysis)
+---------------------------------------------------------------------+
```


