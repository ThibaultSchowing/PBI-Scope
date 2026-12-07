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

### What private rows do not carry

Ingestion records the identifiers, host names and labels you supply, but it does **not** measure the
sequences, so for every private row:

| Column | Value |
|---|---|
| `fact_phages.Length`, `fact_phages.GC_content` | `NULL` |
| `dim_hosts.Genome_Length` | `NULL` |
| `fact_phages.Taxonomy`, `Completeness`, `Cluster`, `Subcluster` | `NULL` (not applicable) |

The sequences themselves are retrieved exactly as public ones are, so length and GC can be computed
when needed:

```python
seq = retriever.get_phage_sequence('MY_PHAGE_001')
length = len(seq)
gc = 100 * (seq.upper().count('G') + seq.upper().count('C')) / length
```

Be aware of the consequence: a query that filters or orders on `Length` or `GC_content`, and
GC-difference-based negative sampling, exclude private records without saying so.

The label is stored as the phage's `Lifestyle` in `fact_phages` and as `interaction` in
`private_interactions`. Every private association has `Host_Evidence = 'private_user_supplied'`, so
`host_evidence=["private_user_supplied"]` selects exactly your pairs.

!!! warning "Every private row becomes an association, whatever its label"
    `phage_host_associations` lists each private `(Phage_ID, Host_ID)` pair as a recorded
    interaction, without looking at `interaction`. A pair you labelled as a negative therefore
    appears among the positives of `get_phage_host_pairs`, and the negative generators will never
    propose it. To use private negatives, read the label from `private_interactions.interaction` (or
    `Phage_Lifestyle` in the returned pairs) and split on it yourself.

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
