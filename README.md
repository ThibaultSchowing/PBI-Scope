# PBI-Scope

**Every phage genome, paired with the genome of the bacterium it infects.**

A Dockerized pipeline that turns [PhageScope](https://phagescope.deepomics.org/database)'s phage
records, NCBI RefSeq host genomes and your own private datasets into one queryable,
provenance-tracked resource for phage–bacteria interaction research.

[![Latest release](https://img.shields.io/github/v/release/ThibaultSchowing/PBI-Scope?label=release&color=brightgreen)](https://github.com/ThibaultSchowing/PBI-Scope/releases/latest)
[![Documentation](https://img.shields.io/badge/docs-github%20pages-blue)](https://thibaultschowing.github.io/PBI-Scope/)
[![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.18961926-blue.svg)](https://doi.org/10.5281/zenodo.18961926)
[![CI Pipeline and DB Tests](https://github.com/ThibaultSchowing/PBI-Scope/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ThibaultSchowing/PBI-Scope/actions/workflows/ci.yml)
[![ExPASy SIB](https://img.shields.io/badge/ExPASy-SIB_Resource-E2001A)](https://www.expasy.org/resources/pbi-scope)
[![Publication](https://img.shields.io/badge/publication-Pending-orange)]()
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> [!IMPORTANT]
> **v0.9.0 is out.** The streaming datasets — the recommended path for model training — returned the
> first contig of a host assembly rather than the whole genome, and a `limit=N` returned a different
> set of rows on every run. Both are fixed. **No rebuild needed**, but **re-run any model trained on
> draft-assembly hosts** — see the
> [changelog](https://thibaultschowing.github.io/PBI-Scope/changelog/).
> [Release notes](https://github.com/ThibaultSchowing/PBI-Scope/releases/latest) ·
> [Changelog](https://thibaultschowing.github.io/PBI-Scope/changelog/)

## What is PBI-Scope?

PhageScope describes the phage and **names** a host, usually as a prediction in a free-text field.
PBI-Scope turns that name into an assembled genome, records how the name was obtained, and lets you
add the strains you tested yourself. What comes back is a pair rather than a table of names:

```text
(phage genome, host genome, interaction label)
```

|  |  |
|---|---|
| **In** | PhageScope, 26 public source databases · NCBI RefSeq host genomes · your own `private_data/` |
| **Out** | a DuckDB metadata database, indexed FASTA for phages, proteins and hosts, and local BLAST databases |
| **Scale** | 1,350,640 phage records · 5,527 host reference genomes · 1,252,353 phage–host links |
| **Read it with** | the `pbi` Python package (recommended), a REST API, any DuckDB client, or the example notebooks |
| **Provenance** | every host annotation is labelled `predicted`, `source_provided_unspecified` or `missing`, so predictions can be filtered out |

![How PBI-Scope works: every phage genome is paired with the genome of the bacterium it infects. Public phage records from PhageScope, host reference genomes from NCBI RefSeq and your own locally mounted data are resolved into 1,252,353 phage-host links, read through SQL, the pbi Python package or the REST API.](https://raw.githubusercontent.com/ThibaultSchowing/PBI-Scope/main/docs/img/pbi-scope-how-it-works.png)

> [!NOTE]
> PBI-Scope depends on PhageScope, and much of what PhageScope records — host range and lifestyle
> especially — is **computationally predicted** rather than observed
> ([publication](https://academic.oup.com/nar/article/52/D1/D756/7334092)). Roughly two host
> assignments in three are predictions; they are labelled as such and can be filtered out, see
> [Host Resolution](https://thibaultschowing.github.io/PBI-Scope/database/host-resolution/#host-evidence-provenance).

## Quick start

Docker and Docker Compose, a handful of commands, and a long wait: a full build takes about
**17 unattended hours**, most of it waiting on NCBI for host genomes.

```bash
git clone https://github.com/ThibaultSchowing/PBI-Scope.git
cd PBI-Scope

# Credentials, and your own UID/GID so the containers do not write files as root
cp .env.example .env
echo "UID=$(id -u)" >> .env
echo "GID=$(id -g)" >> .env
# then edit .env: NCBI_EMAIL is required, NCBI_API_KEY is free and raises the rate about tenfold

# Build the data product. Run it under tmux or screen, it takes hours.
tmux new -s pbi
docker compose build pipeline
docker compose run --rm pipeline   # ~4 h for the PhageScope data, ~12-18 h for host genomes

# Then the two services that read it — built and started in one command
docker compose up -d --build analysis api   # Jupyter Lab on host port 8886, REST API on 8000
```

That last line is the only one you need again afterwards: it rebuilds whatever changed and brings
both services back up. To check a build already exists before running the pipeline at all:

```bash
docker compose run --rm --no-deps --entrypoint sh analysis -c 'ls -lh /data/processed/databases/'
```

> [!CAUTION]
> **Name the services.** A bare `docker compose up -d` also starts `pipeline`, whose default command
> is the full Snakemake run and which carries `restart: unless-stopped`. On an empty or partly built
> volume that launches the 12–18 hour build and restarts it on every exit; on a complete one it
> finds nothing to do, exits, and loops doing nothing. Neither is what you want. Likewise
> `docker compose stop analysis` rather than `docker compose down`, which stops the API too.

Re-running the pipeline over an existing build is safe and cheap: Snakemake skips every rule whose
outputs are present and up to date, already-downloaded host genomes are validated and reused rather
than re-fetched, and host names are re-resolved against NCBI only when the resolution cache has
passed its 120-day TTL. See
[Caching and TTL](https://thibaultschowing.github.io/PBI-Scope/database/host-resolution/#caching-and-ttl).

On a remote server, forward the ports, then open `http://localhost:8888` for Jupyter and
`http://localhost:8000/docs` for the API:

```bash
ssh -L 8888:localhost:8886 -L 8000:localhost:8000 -L 5678:localhost:5678 user@server
```

### What you need

Measured on a full build — see
[Requirements](https://thibaultschowing.github.io/PBI-Scope/guides/installation/#requirements).

|  | Building it yourself | Using a build someone gives you |
|---|---|---|
| Processor | 2 cores; the build waits on the network, so more cores barely help | any |
| RAM | 64 GB | 0.7 GB for metadata queries, 1.4 GB with phage sequences |
| Disk | 420 GB free during the build, 280 GB kept afterwards (146 GB without the BLAST databases) | the size of the build you were given |
| Network | ~55 GB downloaded | — |

## Using it

- **Stream training data** straight out of the database with the `pbi` package:
  `PhageHostStreamingDataset` yields batches without loading anything whole, and
  `PhageHostIndexedDataset` gives random access. See
  [Machine-Learning Datasets](https://thibaultschowing.github.io/PBI-Scope/guides/machine-learning/).
- **Add your own data.** Put FASTA and metadata under `private_data/` and rerun the pipeline: your
  strains then sit beside the public records, at a resolution public data cannot reach, and tested
  non-interactions are kept as real negatives. See
  [Private Data Ingestion](https://thibaultschowing.github.io/PBI-Scope/guides/private-data-ingestion/).
- **Search sequences** against the local BLAST databases, from the package or over HTTP.
- **Explore in a notebook.** Ten worked examples in [`notebooks/`](https://github.com/ThibaultSchowing/PBI-Scope/tree/main/notebooks), each ending in
  explicit pass/fail checks against the build it was run on.
- **Automate without writing code.** The REST API is n8n-compatible (HTTP Request node, `X-API-Key`
  header); an optional example container ships with the stack, `docker compose up -d api n8n`, and
  is not part of the core. See
  [n8n Workflows](https://thibaultschowing.github.io/PBI-Scope/guides/n8n-integration/).

For a full worked example of training a neural network on PBI-Scope, see
[the project's fork on CI4CB's page](https://github.com/CI4CB-lab/PBI-Scope-PERPHECT).

## Documentation

Everything is at **<https://thibaultschowing.github.io/PBI-Scope/>**. The entry points worth
knowing:

| Page | What it answers |
|---|---|
| [Installation](https://thibaultschowing.github.io/PBI-Scope/guides/installation/) | requirements, configuration, the first build |
| [How it works](https://thibaultschowing.github.io/PBI-Scope/guides/how-it-works/) | the pipeline stage by stage |
| [PBI package](https://thibaultschowing.github.io/PBI-Scope/guides/pbi-package/) | the recommended access path, with code |
| [API reference](https://thibaultschowing.github.io/PBI-Scope/api/overview/) | endpoints, keys, and what loads lazily |
| [Database](https://thibaultschowing.github.io/PBI-Scope/database/overview/) | tables, views and keys |
| [Host resolution](https://thibaultschowing.github.io/PBI-Scope/database/host-resolution/) | how a host name becomes a genome, and the evidence labels |
| [Notebooks](https://thibaultschowing.github.io/PBI-Scope/notebooks/) | which of the ten answers your question |
| [Analysis container](https://thibaultschowing.github.io/PBI-Scope/guides/analysis-guide/) | Jupyter Lab and VS Code Dev Containers |
| [Changelog](https://thibaultschowing.github.io/PBI-Scope/changelog/) | what changed, and when |

## Infrastructure

One named volume holds the data product; everything else reads it. The pipeline is the only
service that writes.

<details>
<summary>Containers, volumes and mounts</summary>

```text
                  +--------------------------------------+
                  |         shared bind mounts           |
                  | ./private_data  -> /private-data     |
                  | ./pipeline_logs -> /pipeline-logs    |
                  | (pipeline: rw / analysis: ro)        |
                  +-------------------+------------------+
                                      |
         +----------------------------+----------------------------+
         |                                                         |
+--------v---------+      +-----------v-----------+      +--------v---------+
| pipeline         |----->|      pbi-data         |<-----| analysis         |
| (rw: /data,      |      | named volume (/data)  |      | (ro: /data)      |
|      /cache)     |      +-----------+-----------+      +---------+--------+
+--------+---------+                  |                            |
         |                    +-------v-------+          +---------v---------+
         |                    | api           |          | bind mounts       |
         |                    | (ro on /data) |          | [analysis only]   |
         |                    +---------------+          | ./notebooks       |
         |                                               |  -> /workspace(rw)|
+--------v---------+                                     | ./outputs         |
| named volume     |                                     |  -> /results (rw) |
| pbi-cache        |                                     | ./src             |
| -> /cache (rw)   |                                     |  -> /app/src (ro) |
| [pipeline only]  |                                     +-------------------+
+------------------+
```

**Named volumes:** `pbi-data` → `/data` (pipeline rw, analysis and api ro) ·
`pbi-cache` → `/cache` (pipeline only) · `n8n-data` → `/home/node/.n8n` (n8n example only).

**Bind mounts:** `./private_data` → `/private-data` (pipeline rw, analysis and api ro) ·
`./pipeline_logs` → `/pipeline-logs` (pipeline rw, analysis ro) · `./notebooks` → `/workspace` ·
`./outputs` → `/results` · `./src` → `/app/src` (analysis ro).

The optional `n8n` example container joins the same `pbi-network`, calls the API at
`http://api:8000`, and has no access to `/data`.

</details>

## Citation

If you use PBI-Scope, please cite it via Zenodo (all versions):

> Thibault Schowing. PBI-Scope. Zenodo. <https://doi.org/10.5281/zenodo.18961926>

See also [`CITATION.cff`](CITATION.cff).

## License

MIT — see [LICENSE](LICENSE).

Exception: `workflow/resources/host_provenance/` contains a reduced copy of the PhageScope
host-provenance snapshot (2 December 2026), © the PhageScope authors, redistributed with their
permission under the Apache License 2.0 — see the `LICENSE` and `NOTICE` files in that directory,
and the top-level [NOTICE](NOTICE).
