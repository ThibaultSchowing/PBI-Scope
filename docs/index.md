# PBI-Scope

**Phage–Bacteria Interactions, v0.8.0**

PBI-Scope builds one reproducible, queryable resource of phage–host data. It downloads public phage
data from [PhageScope](https://phagescope.deepomics.org/) (26 source databases, about 1.35 million
phage records), adds your own private datasets if you have any, fetches a reference genome from NCBI
RefSeq for each host, and stores the result as a DuckDB database plus indexed sequence files,
gene annotations and BLAST databases. You query it from Python with the `pbi` package — which also
streams datasets straight into model training at high throughput — or over a REST API, where one
container holds the database and serves many clients. Everything runs in Docker on your own machine.

## Start here

<div class="grid cards" markdown>

- **[Installation](guides/installation.md)**

  Requirements, the first build, and starting the analysis container.

- **[How it works](guides/how-it-works.md)**

  The containers, the pipeline stages, what a build produces and records about itself.

- **[Notebooks](notebooks.md)**

  Worked, verified examples — find the one that answers your question.

- **[`pbi` package](guides/pbi-package.md)**

  Metadata, sequences, phage–host pairs, BLAST and annotations from Python — including
  **high-performance dataset streaming** for machine learning.

- **[REST API](api/overview.md)**

  One container holds the database and serves **many clients** over HTTP, in any language.
  Not the path for streaming machine-learning datasets — use the `pbi` package for that.

</div>

## A first query

```python
from pbi import quick_connect

retriever = quick_connect()                       # finds the database and files in the container

phages = retriever.get_phage_metadata("Source_DB = 'RefSeq' AND Length > 50000", limit=10)
print(phages[["Phage_ID", "Source_DB", "Length", "Lifestyle", "Host"]])

pairs = retriever.get_phage_host_metadata(        # phage–host pairs, metadata only
    host_evidence=["source_provided_unspecified"],  # leave out BLAST/DeepHost predictions
    limit=10,
)

sequence = retriever.get_phage_sequence(phages.Phage_ID[0])
```

Or, with the `api` service running, the same through HTTP:

```python
from pbi import APIClient

client = APIClient("http://localhost:8000")
client.get_phage_metadata(where_clause="Source_DB = 'RefSeq' AND Length > 50000", limit=10)
```

!!! warning "Two things to know before using the data"
    - **Most hosts are predictions.** About two thirds of phage–host associations were assigned by
      PhageScope's BLAST or DeepHost pipelines, not reported by the source database. Each
      association says which in `Host_Evidence`; filter with `host_evidence=` as above. See
      [Host Resolution](database/host-resolution.md#host-evidence-provenance).
    - **`Phage_ID` is not unique on its own.** IMG/VR and MetaVR share 22,720 identifiers. Identify a
      phage by `(Phage_ID, Source_DB)` — the `pbi` methods already do.

## Find your way

| I want to… | Go to |
|---|---|
| build the database | [Installation](guides/installation.md) |
| add my own phage–host data | [Private Data Ingestion](guides/private-data-ingestion.md) |
| prepare a machine-learning dataset | [Machine-learning datasets](guides/machine-learning.md) |
| work in R, or run scripts in my own container | [Custom Containers](guides/custom-containers.md) |
| call it over HTTP or from another language | [REST API](api/overview.md) |
| know the tables and how to join them | [Database](database/overview.md) |
| know how hosts are matched to genomes | [Host Resolution](database/host-resolution.md) |
| check what a pipeline run did | [Pipeline Logs](guides/logging.md) |
| look up a command | [Commands](reference/commands.md) |
| contribute code | [Code Structure](developer/code-structure.md) |

Reports from the current build: [database validation](reports/database_validation.html) and
[phage metadata profile](reports/phage_metadata_report.html).

## Remote access

The services listen on the server's localhost. From your laptop, one SSH command reaches all of them:

```bash
ssh -L 8888:localhost:8886 -L 8000:localhost:8000 -L 5678:localhost:5678 user@your-server
# Jupyter: http://localhost:8888 | API: http://localhost:8000/docs | n8n (optional): http://localhost:5678
```

## Help

Open an issue on [GitHub](https://github.com/ThibaultSchowing/PBI-Scope/issues).
