# PBI-Scope
## Dockerized Phage Bacteria Interactions toolkit based on PhageScope

> [!IMPORTANT]
> **v0.8.1 is out.** Connecting no longer costs 43 GB: the protein sequence index is loaded only
> when a protein sequence is actually asked for, and says what it costs before it starts. The REST
> API now serves private sequences, a run's logs and reports are kept before a rebuild can delete
> them, and every dependency carries an upper bound.
> → **[Release notes](https://github.com/ThibaultSchowing/PBI-Scope/releases/latest)** ·
> [Changelog](https://thibaultschowing.github.io/PBI-Scope/changelog/)
>
> No rebuild is needed. v0.8.0 is the release that added host-evidence provenance, and a
> database-only rebuild (about 6 minutes) is still what brings its new tables to an older database.

> A proof-of-concept dockerized bioinformatics pipeline that makes phage genomic data from [PhageScope](https://phagescope.deepomics.org/database) and their hosts available in an efficient, structured format for training neural networks and AI models for phage-host interaction prediction.

![How PBI-Scope works: every phage genome is paired with the genome of the bacterium it infects. Public phage records from PhageScope, host reference genomes from NCBI RefSeq and your own locally mounted data are resolved into 1,252,353 phage-host links, read through SQL, the pbi Python package or the REST API.](https://raw.githubusercontent.com/ThibaultSchowing/PBI-Scope/main/docs/img/pbi-scope-how-it-works.png)

**Install - Wait - Work** The pipeline takes care of everything within Docker !

[![Latest release](https://img.shields.io/github/v/release/ThibaultSchowing/PBI-Scope?label=release&color=brightgreen)](https://github.com/ThibaultSchowing/PBI-Scope/releases/latest)
[![Documentation](https://img.shields.io/badge/docs-github%20pages-blue)](https://thibaultschowing.github.io/PBI-Scope/)
[![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.18961926-blue.svg)](https://doi.org/10.5281/zenodo.18961926)
[![CI Pipeline and DB Tests](https://github.com/ThibaultSchowing/PBI-Scope/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ThibaultSchowing/PBI-Scope/actions/workflows/ci.yml)
[![ExPASy SIB](https://img.shields.io/badge/ExPASy-SIB_Resource-E2001A)](https://www.expasy.org/resources/pbi-scope)
[![Publication](https://img.shields.io/badge/publication-Pending-orange)]()
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> Check the example notebooks on how to use PBI-Scope !

1. Preprocessing and integrating your private data
2. Run the pipeline to include these data into the PBI-Scope database
3. Use the _pbi_ Python package to generate datasets or stream data into your model training.
4. Use the included BLAST database to search for sequences, with the API or the Python package!
5. **For more than notebooks, checkout [the project's fork on CI4CB's page](https://github.com/CI4CB-lab/PBI-Scope-PERPHECT) to have a full working example on how to train a neural network with PBI-Scope.**

## 🎯 What is PBI-Scope?

PBI-Scope builds a unified data product from:

- Public phage metadata/sequences from PhageScope
- Optional private datasets from `private_data/` (validated and merged by source)
- Host genomes resolved from NCBI RefSeq

> **Note**: PBI-Scope is dependent on PhageScope as its primary data source. Regarding data such as Host range or lifestyle, part of the data were predicted using various tools (e.g. DeepHost). Refer to [the publication](https://academic.oup.com/nar/article/52/D1/D756/7334092) for more information. With the default configuration, each host annotation carries the PhageScope provenance label (`Host_Evidence`: predicted, source-provided or missing), so predictions can be filtered out — see [Host Resolution](https://thibaultschowing.github.io/PBI-Scope/database/host-resolution/#host-evidence-provenance).

Outputs are stored in a shared Docker volume and exposed through:

- DuckDB metadata database
- Indexed FASTA files (phage/protein/host)
- `pbi` Python package (recommended access path)
- Analysis container (Jupyter Lab + VS Code Dev Containers)

> A REST API is now available for database exploration ! For sequence-heavy usage, load the database's sequence retriever directly from the analysis container. **Check Notebook examples [in the notebooks folder !](https://github.com/ThibaultSchowing/PBI-Scope/tree/main/notebooks)**

## 📚 Documentation

For more details, check [the documentation](https://thibaultschowing.github.io/PBI-Scope/). It contains extensive information about:

- Quick start
- Workflow description
- Usage of `pbi` Python package and the API
- Code snippets
- Debug and error handling
- And more !

Direct entry points:

- **Home**: https://thibaultschowing.github.io/PBI-Scope/
- **Installation**: https://thibaultschowing.github.io/PBI-Scope/guides/installation/
- **How it works**: https://thibaultschowing.github.io/PBI-Scope/guides/how-it-works/
- **Notebooks (which one answers your question)**: https://thibaultschowing.github.io/PBI-Scope/notebooks/
- **Private data handling**: https://thibaultschowing.github.io/PBI-Scope/guides/private-data-ingestion/
- **Analysis container**: https://thibaultschowing.github.io/PBI-Scope/guides/analysis-guide/

**Check Notebook examples [in the notebooks folder !](https://github.com/ThibaultSchowing/PBI-Scope/tree/main/notebooks)**

## 🚀 Quick Start

**It is as simple as this!** Only these few commands can get you started provided you have docker and docker compose installed and ~12 hours of building time.

**What you need to build it yourself** (measured on a full build — see
[Requirements](https://thibaultschowing.github.io/PBI-Scope/guides/installation/#requirements)):
2 processor cores, **64 GB of RAM**, **420 GB of free disk space** during the build and **280 GB
kept** afterwards (146 GB without the local BLAST databases), ~55 GB downloaded, and about 17
unattended hours — most of it waiting on NCBI, so a free NCBI API key helps far more than extra
cores. **Using** a finished database is much lighter: 0.7 GB of RAM for metadata queries, 1.4 GB
with phage sequences.

```bash
git clone https://github.com/ThibaultSchowing/PBI-Scope.git
cd PBI-Scope

# Configure credentials and set your host UID/GID so containers
# write files as your user instead of root:
cp .env.example .env
echo "UID=$(id -u)" >> .env
echo "GID=$(id -g)" >> .env
# Then edit .env and fill in NCBI_EMAIL (and NCBI_API_KEY if you have one).

# Set up SSH port forwarding first (on your local machine):
# ssh -L 8888:localhost:8886 -L 8000:localhost:8000 -L 5678:localhost:5678 username@your-server
# (8888 = Jupyter Lab, 8000 = REST API, 5678 = optional n8n example)

tmux new -s pbi

docker compose build pipeline
docker compose run --rm pipeline
# ~4 hours for PhageScope data, ~12-18 hours for host genomes retrieval

# analysis container
docker compose build analysis
docker compose up -d analysis


# api container (run in a dedicated terminal e.g. tmux session)
docker compose build api
docker compose up -d api

```

Open `http://localhost:8888` (Jupyter) and `http://localhost:8000/docs` (API) through the SSH tunnel:

```bash
ssh -L 8888:localhost:8886 -L 8000:localhost:8000 -L 5678:localhost:5678 user@server
```

### 🔌 n8n compatibility (optional example)

The REST API is **n8n-compatible**: build custom no-code workflows (BLAST screening, digests, health alerts) with n8n's HTTP Request node and the `X-API-Key` header. An optional, self-contained **example** `n8n` container is provided purely as a demonstration and is not part of the core stack:

```bash
docker compose up -d api n8n   # then open http://localhost:5678 through the tunnel
```

See the [n8n Workflows guide](https://thibaultschowing.github.io/PBI-Scope/guides/n8n-integration/).

## 🏗️ Infrastructure overview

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

The optional `n8n` example container (not drawn above) joins the same `pbi-network`, calls the API at `http://api:8000`, and stores its state in the `n8n-data` named volume. It has no access to `/data`.

Additional mounts/volumes currently used in `docker-compose.yml`:

- **Named volumes**
  - `pbi-data` → `/data` (pipeline: rw, analysis/api: ro)
  - `pbi-cache` → `/cache` (pipeline: rw)
  - `n8n-data` → `/home/node/.n8n` (n8n example only)
- **Bind mounts**
  - `./private_data` → `/private-data` (pipeline: rw, analysis: ro)
  - `./pipeline_logs` → `/pipeline-logs` (pipeline: rw, analysis: ro)
  - `./notebooks` → `/workspace` (analysis: rw)
  - `./outputs` → `/results` (analysis: rw)
  - `./src` → `/app/src` (analysis: ro)

## Citation

If you use PBI-Scope, please cite it via Zenodo (all versions):

[![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.18961926-blue.svg)](https://doi.org/10.5281/zenodo.18961926)

> Thibault Schowing. PBI-Scope. Zenodo. https://doi.org/10.5281/zenodo.18961926

See also [`CITATION.cff`](CITATION.cff).

## License

MIT — see [LICENSE](LICENSE).

Exception: `workflow/resources/host_provenance/` contains a reduced copy of the PhageScope
host-provenance snapshot (2 December 2026), © the PhageScope authors, redistributed with their
permission under the Apache License 2.0 — see the `LICENSE` and `NOTICE` files in that directory, and the top-level [NOTICE](NOTICE).
