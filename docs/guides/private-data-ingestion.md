# Private Data Ingestion

PBI-Scope can ingest private sources from `private_data/` in addition to public PhageScope data.

!!! danger "Example data is ingested — remove it before running"
    The repository ships a tiny synthetic dataset under `private_data/test_private/` (`metadata.csv`, `phage.fasta`, `hosts/`) so the notebooks can demonstrate private-data ingestion end to end. Observe its structure to model your own sources, then **rename the folder, empty it, or delete it before running the pipeline** — otherwise the synthetic phages/hosts WILL be ingested alongside your real data. (Alternatively, exclude it explicitly in your queries, e.g. `WHERE Source_DB != 'test_private'`.)

!!! warning "Delete the manifest after changing private data"
    After adding, removing, or modifying private data sources, you **must** delete the manifest file to force the pipeline to re-scan your data:

    ```bash
    rm private_data/private_manifest.json      # on the host; /private-data/… inside the containers
    ```

    Without this step, the pipeline will reuse the cached manifest and your changes will be ignored.

## A real worked example, from public data

`private_data/test_private/` is synthetic and deliberately tiny — five phages, three hosts — so it
shows the layout but exercises nothing. For a real one, build the published *Klebsiella* host-range
panel of Boeckaerts *et al.* (2024) into a private source:

```bash
python3 scripts/fetch_klebsiella_panel.py        # ~357 MB download, a few minutes
```

It downloads the data from Zenodo ([doi:10.5281/zenodo.11061100](https://doi.org/10.5281/zenodo.11061100),
CC BY 4.0), verifies each file against a pinned MD5, converts it to the layout below, and asserts the
result: **10,006 laboratory-tested pairs** (333 interactions and 9,673 tested non-interactions) over
105 phages and 200 host strains. The data are **not redistributed** with PBI-Scope — the script
fetches them, so the result is reproducible without anyone re-hosting somebody else's archive. Output
goes to `private_data/klebsiella_panel/`, which `.gitignore` excludes like any other private source.

Two things make this panel worth having as the worked example:

- **It records tested non-interactions**, which no public phage aggregation does. PhageScope records
  interactions, observed or predicted, and has no category for a pair that was tested and did not
  interact. So it is the only way to check the negative-sampling behaviour against real negatives —
  see [`scripts/compare_negative_strategies.py`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/scripts/compare_negative_strategies.py).
- **Its hosts are draft assemblies of clinical isolates**, a median of 93.5 contigs each, where the
  public build is almost all complete reference genomes. That is the shape of data a laboratory
  actually has, and it is what exercises the contig handling described under
  [Mandatory rules](#mandatory-rules).

The script's docstring sets out the three conversions any such dataset needs — host contigs renamed
to the `Host_ID`, records newline-terminated before concatenation, and outcomes given a label from
[`NON_INTERACTION_LABELS`](#labels-that-deny-an-interaction) — plus the two traps in the published
archives (BLAST index files beside the FASTA files, and macOS resource forks).

## Directory structure

Each private source is a subdirectory under the private data root. There are two modes:

### Phage + Host mode (full)

```text
private_data/
  <Source_DB>/
    metadata.csv
    phage.fasta
    hosts/
      <Host_ID>.fna
```

### Phage-only mode

```text
private_data/
  <Source_DB>/
    metadata.csv
    phage.fasta
```

When you do not have host genomes, use **phage-only mode**. Set `Host_ID` and `Host_name` to `unknown` in `metadata.csv` and omit the `hosts/` directory entirely.

## metadata.csv format

### Required columns

| Column | Description |
|---|---|
| `Phage_ID` | Unique phage identifier (must exist in `phage.fasta`) |
| `Host_ID` | Host identifier (`unknown` when no host is available) |
| `Host_name` | Host species name (`unknown` when no host is available) |
| `Source_DB` | Must match the source directory name exactly |
| `interaction` | Interaction label, free text (lower-cased on ingestion). Use `virulent` / `temperate` to match the public `Lifestyle` values, or your own labels — including explicit negatives such as `no_infection` |

Any additional columns are stored as entity attributes.

### Example: Phage + Host

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction
MyPhage_1,Escherichia_coli_K12,Escherichia coli,MyPrivateDB,virulent
MyPhage_2,Escherichia_coli_K12,Escherichia coli,MyPrivateDB,temperate
```

### Example: Phage-only

```csv
Phage_ID,Host_ID,Host_name,Source_DB,interaction
MyPhage_1,unknown,unknown,MyPrivateDB,virulent
MyPhage_2,unknown,unknown,MyPrivateDB,temperate
```

## Mandatory rules

- `metadata.csv` is required
- `phage.fasta` is required
- `hosts/` directory is optional — required only when `Host_ID` values are real identifiers
- When `Host_ID` and `Host_name` are both `unknown`, no `hosts/` directory is needed
- Every `Phage_ID` in metadata must exist in `phage.fasta`

## Validate before pipeline

```bash
pbi validate-private
```

## Runtime behavior

- Valid private sources are ingested and linked with `source_type=private`
- Invalid sources are skipped (public pipeline still completes)
- Re-running pipeline synchronizes removals/additions
- `Source_DB` in `metadata.csv` must match the source folder name exactly
- Phage-only sources (no host genomes) are ingested without host mapping entries in `dim_hosts`

## Validate what was ingested

Use DuckDB (or `SequenceRetriever`) to inspect available source labels:

```sql
SELECT Source_DB, source_type, COUNT(*) AS phage_count
FROM fact_phages
GROUP BY Source_DB, source_type
ORDER BY source_type, Source_DB;
```

If you filter `Source_DB = 'test_private'` and get `0`, first check this query to confirm the exact source name currently present (for example `test_private_2`).

### What private rows carry

Ingestion measures the sequences you supply, so a private row is comparable with a public one:

| Column | Value |
|---|---|
| `fact_phages.Length`, `fact_phages.GC_content` | measured from `phage.fasta` |
| `dim_hosts.Genome_Length`, `dim_hosts.GC_Content` | measured from the host's file, **all contigs pooled** |
| `dim_hosts.Assembly_Level` | `Complete Genome (private)` for a single-record file, `Contig (private)` otherwise |
| `fact_phages.Taxonomy`, `Completeness`, `Cluster`, `Subcluster` | `NULL` (not applicable) |
| `dim_hosts.Assembly_Accession`, `RefSeq_Category` | `NULL` (not an NCBI assembly) |

Length counts every base, ambiguous ones included, and GC is `(G + C) / length × 100` — the
convention PhageScope uses for its own `GC_content`, so the two are on the same scale. Reading the
files costs a few seconds per gigabyte at ingestion.

This matters beyond tidiness: the negative generators draw from "every phage that has a length and
a GC value", so before this was measured no private phage could ever be drawn, and a query filtering
or ordering on `Length` or `GC_content` left private records out without saying so.

The label is stored as the phage's `Lifestyle` in `fact_phages` and as `interaction` in
`private_interactions`. Every private association has `Host_Evidence = 'private_user_supplied'`, so
`host_evidence=["private_user_supplied"]` selects exactly your pairs.

### Labels that deny an interaction

A label that *denies* an interaction is not served as one. These labels are read as a denial
(case, spaces, hyphens and slashes are ignored):

```
no_infection   no_interaction   non_host   not_host   no_lysis   no_plaque
no_growth      negative         resistant  not_infective  not_susceptible  no  false  0
```

Such a pair is **kept** — in `private_interactions`, and in
`private_phage_host_associations` with `asserts_interaction = false` — but it is left out of the
`phage_host_associations` view, so it is not returned as a positive by `get_phage_host_pairs` and
*is* available to the negative generators. A pair tested more than once counts as an interaction if
any of its rows asserts one.

Anything else, including an empty label, is read as an asserted interaction, so a dataset ingested
before this existed keeps the meaning it had.

Read your own labels back with `get_private_interactions()`:

```python
import pbi
r = pbi.quick_connect()

all_rows  = r.get_private_interactions(source_db="MyLab")                      # both outcomes
positives = r.get_private_interactions(source_db="MyLab", asserts_interaction=True)
negatives = r.get_private_interactions(source_db="MyLab", asserts_interaction=False)
```

Laboratory-tested negatives are worth more than sampled ones: they say a phage was *tried* on a
strain and failed, which no public phage database records. Train on them in preference to generated
negatives where you have them — see
[Machine Learning](machine-learning.md).

## Output mappings

- `private_phage_mapping.json` routes private phage retrieval
- `host_fasta_mapping.json` includes host paths (public + private)

Private sequences are read from `private_data/` itself, which is mounted into the `pipeline` and
`analysis` containers only. The REST API therefore answers metadata queries about private phages but
returns `404` for their sequences; notebook
[`08_api_client`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/08_api_client.ipynb)
shows the compose change that enables it. Notebooks
[`02_sequence_retrieval`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/02_sequence_retrieval.ipynb)
and [`09_blast_search`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/09_blast_search.ipynb)
use the bundled `test_private` source.

## Logs

In Docker runs, logs/reports are available in `./pipeline_logs/`.

Private-source validation details are written to:

- `private_data/private_manifest.json` (host path)
- `/private-data/private_manifest.json` (inside container)

This manifest explicitly lists:

- `is_valid` per source
- validation `errors`
- skipped/ingested source counts

For provenance/version-pinning details and public-source diagnostics, see:

- [How It Works](how-it-works.md#what-a-build-records-about-itself)
