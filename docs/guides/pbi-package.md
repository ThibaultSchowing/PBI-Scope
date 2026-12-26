# PBI-Scope Package Usage Guide

The `pbi` package provides a simple Python interface for accessing and querying the PBI-Scope (Phage Bacteria Interactions) data product. This guide covers the main features and usage patterns.

## Installation

The `pbi` package is automatically available when using the Docker analysis container or when installed locally from the repository.

```bash
# For local installation
cd /path/to/PBI-Scope
pip install -e .
```

Every dependency carries an upper bound at the next major release, so a fresh install resolves to
the versions the package has actually been tested against. DuckDB in particular is capped below
2.0.0: its 2.x wheels require the AVX2 instruction set, which older server CPUs do not have, and
`import duckdb` then aborts with `SIGILL` before anything else runs. The containers resolve the same
bounds through `workflow/envs/*.yaml`. Raise a bound deliberately, after a test run, rather than
removing it.

## Quick Start

The easiest way to get started is using the `quick_connect()` function:

```python
from pbi import quick_connect

# Connect to database (automatically uses correct paths in Docker)
retriever = quick_connect()

# Metadata queries only touch DuckDB: fast, and little memory
refseq = retriever.get_phage_metadata("Source_DB = 'RefSeq'", limit=100)
```

Nothing heavy happens until you ask for sequences: the phage index (~1.4 GB of RAM, about a minute)
and the protein index (~43 GB, about 17 minutes) are loaded the first time a method needs them, and
then kept. Measured costs are in [Installation → Requirements](installation.md#to-use-a-database-somebody-else-built).
See notebook [`02_sequence_retrieval`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/02_sequence_retrieval.ipynb)
for every method below run on a real build.

## Core Classes

### SequenceRetriever

The main class for interacting with the database and retrieving sequences.

```python
from pbi import SequenceRetriever

# Manual initialization (if not using quick_connect)
retriever = SequenceRetriever(
    db_path="/path/to/phage_database.duckdb",
    phage_fasta_path="/path/to/all_phages.fasta",
    protein_fasta_path="/path/to/all_proteins.fasta",
    host_mapping_path="/path/to/host_fasta_mapping.json"  # Optional
)
```

### NegativeExampleGenerator

For generating negative training examples for machine learning models.

```python
from pbi import NegativeExampleGenerator

# Create generator
neg_gen = NegativeExampleGenerator(retriever)

# Generate balanced dataset
dataset = neg_gen.generate_balanced_dataset(
    positive_pairs=pairs,
    strategy='mixed',
    positive_ratio=0.5
)
```

### BlastSearcher

For sequence similarity search against the pre-built BLAST databases (`phages`, `proteins`, `hosts`, `private`, `combined`). Databases are built by the pipeline (see [How It Works](how-it-works.md#what-the-pipeline-does)) — searches fail if they have not been built yet.

```python
from pbi import BlastSearcher

searcher = BlastSearcher()  # auto-detects the BLAST database directory

# Check which databases are ready
for name, info in searcher.list_databases().items():
    print(name, "READY" if info["exists"] else "NOT BUILT")

# Search a DNA sequence (program auto-selects the database if db is omitted)
hits = searcher.search_sequence("ATGCGTTTACG...", program="blastn", db="phages")
print(hits.head())
```

Two things to know about the hit table:

- **Subject identifiers come from the first token of the FASTA header.** Phage databases are headed
  `>Phage_ID Source_DB`, so `sseqid` is the `Phage_ID` — but it is not unique across sources, so
  resolve a hit by joining `(Phage_ID, Source_DB)`. The protein database is headed
  `>Phage_ID Protein_ID Source_DB`, so protein hits are labelled with the **phage** identifier;
  trace a protein hit through `dim_proteins` using the alignment coordinates.
- `search_and_annotate()` adds a `source_db` column **guessed** from the subject identifier, not
  looked up: an accession with no source name in it reads `Unknown`, and the accessions IMG/VR and
  MetaVR share always read `IMGVR`.

See notebook `09_blast_search.ipynb` for a full walkthrough, including protein searches (`blastp` against `proteins`), timeouts, and threading for large databases.

### GFF3Retriever and APIClient

- `GFF3Retriever` reads phage gene annotations from the indexed GFF3 files — see notebook `07_gff3_annotations.ipynb`.
- `APIClient` exposes the same data (including BLAST via `blast_search()`, `list_blast_databases()`, and `blast_status()`) over HTTP — see the [API Reference](../api/overview.md).

## Retrieving Metadata

### Phage Metadata

Get metadata for phages without retrieving sequences:

```python
# All phage metadata (about 1.35 million rows)
metadata = retriever.get_phage_metadata()

# Filter by source database
phagesdb = retriever.get_phage_metadata("Source_DB = 'PhagesDB'", limit=1000)

# Filter by lifestyle
virulent = retriever.get_phage_metadata("Lifestyle = 'virulent'", limit=1000)

# Filter by completeness
complete = retriever.get_phage_metadata("Completeness = 'Complete'", limit=1000)

# Combine filters
large_virulent = retriever.get_phage_metadata(
    "Lifestyle = 'virulent' AND Length > 100000"
)
```

!!! info "`limit` returns the same rows every run"

    Since 0.9.0 each query orders its rows by the columns that identify them, so `limit=1000` is a
    reproducible subset rather than whichever thousand the database happened to return. Write your
    own `ORDER BY …` in the filter string when you want a particular order — `"Length > 100000 ORDER
    BY Length DESC"` — and it takes precedence. **Before 0.9.0 there was no order at all**, and the
    same `limit` really did return different records between runs.

**Available Metadata Fields:**
- `Phage_ID` - Identifier — unique only together with `Source_DB`
- `Source_DB` - Source database (`RefSeq`, `Genbank`, `PhagesDB`, `IMGVR`, `MetaVR`, …)
- `Length` - Genome length in base pairs
- `GC_content` - GC content percentage
- `Taxonomy` - Taxonomic classification
- `Completeness` - `Complete`, `High-quality`, `Medium-quality`, `Low-quality`, `Not-determined`
- `Host` - Host name as given upstream (free text)
- `Lifestyle` - `virulent` or `temperate`; some MetaVR records have `-` (no call) or `filtered`
- `Cluster` - Cluster assignment
- `Subcluster` - Subcluster assignment

### Host Metadata

Get metadata for bacterial hosts:

```python
# Get all host metadata
hosts = retriever.get_host_metadata()

# Filter by species
ecoli = retriever.get_host_metadata("Species_Name LIKE '%Escherichia%'")

# Filter by assembly quality
complete_genomes = retriever.get_host_metadata(
    "Assembly_Level = 'Complete Genome'"
)

# Filter by RefSeq status
reference = retriever.get_host_metadata("RefSeq_Category = 'reference genome'")
```

**Available Metadata Fields:**
- `Host_ID` - Unique identifier
- `Species_Name` - Bacterial species
- `Strain_Name` - Strain designation
- `Assembly_Accession` - NCBI assembly ID
- `Assembly_Name` - Assembly name
- `Assembly_Level` - Quality level (Complete Genome, Chromosome, Scaffold, Contig)
- `Genome_Length` - Host genome size
- `GC_Content` - Host GC percentage
- `RefSeq_Category` - Reference genome status
- `Download_Date` - When downloaded
- `Source` - Data source

### Combined Phage-Host Metadata

Get metadata for phage-host interaction pairs:

```python
# Get all pairs metadata
pairs_meta = retriever.get_phage_host_metadata()

# Filter by phage source
phagesdb_pairs = retriever.get_phage_host_metadata(
    "p.Source_DB = 'PhagesDB'", 
    limit=1000
)

# Filter by lifestyle
virulent_pairs = retriever.get_phage_host_metadata("p.Lifestyle = 'virulent'", limit=1000)

# Complex filters
quality_pairs = retriever.get_phage_host_metadata(
    "p.Completeness = 'Complete' AND h.Assembly_Level = 'Complete Genome'"
)

# Only hosts given by the source database, not predicted by BLAST/DeepHost
reported = retriever.get_phage_host_metadata(
    host_evidence=["source_provided_unspecified"], limit=1000
)
```

In `where_clause`, `pha` is the association, `p` the phage and `h` the host.

**Returned columns:** `Phage_ID`, `Host_ID`, `Phage_Source` (the phage's `Source_DB`),
`Phage_Source_Type`, phage fields prefixed `Phage_` (`Length`, `GC`, `Taxonomy`, `Completeness`,
`Lifestyle`, `Cluster`, `Subcluster`), host fields prefixed `Host_` (`Species`, `Strain`, `Assembly`,
`Assembly_Level`, `Length`, `GC`, `RefSeq_Category`, `Source`), and `Host_Evidence` / `Host_Method`.

### Filtering by host evidence

About two thirds of the associations were predicted upstream (BLAST or DeepHost) rather than
reported by the source. `host_evidence=` keeps only the kinds you list — `predicted`,
`source_provided_unspecified`, `private_user_supplied`, `missing` — on `get_phage_host_metadata`,
`get_phage_host_pairs`, `get_phage_host_pairs_iterator` and both dataset classes. `None` (the
default) keeps everything. Read [Machine-learning datasets](machine-learning.md#1-choose-positives-by-evidence)
before relying on it.

## Retrieving Sequences

### Phage Sequences

```python
# Query-based retrieval
phages = retriever.get_phage_sequences(
    "SELECT Phage_ID FROM fact_phages WHERE Length > 50000",
    limit=100
)

# Retrieval for a known list of identifiers: still a query, so the
# metadata come back with the sequences
ids = ['NC_000866.4', 'NC_001416.1']
quoted = ', '.join(f"'{i}'" for i in ids)
sequences = retriever.get_phage_sequences(
    f"SELECT Phage_ID FROM fact_phages WHERE Phage_ID IN ({quoted})"
)

# One sequence as a plain string
sequence = retriever.get_phage_sequence('NC_000866.4')
```

### Protein Sequences

```python
# Get proteins by query
proteins = retriever.get_protein_sequences(
    "SELECT Protein_ID FROM dim_proteins WHERE Molecular_weight > 50000",
    limit=100
)

# Get the proteins of one phage record
proteins = retriever.get_protein_sequences(
    "SELECT Protein_ID FROM dim_proteins "
    "WHERE Phage_ID = 'NC_000866.4' AND Source_DB = 'RefSeq'"
)
```

!!! note
    The first protein call loads the 70-million-record protein index (~43 GB of RAM, ~17 minutes).
    `Protein_ID` values shared by IMG/VR and MetaVR are served from the IMG/VR copy; see
    [Identifiers shared between sources](../database/overview.md#identifiers-shared-between-sources).

### Host Sequences

```python
# Get host sequences
hosts = retriever.get_host_sequences(
    "SELECT Host_ID FROM dim_hosts WHERE Species_Name LIKE '%Escherichia%'",
    limit=10
)
```

### Retrieving Full Host Genomes (Multi-Contig Support)

Many bacterial genomes are sequenced as draft assemblies split across hundreds
of scaffolds or contigs.  Every retrieval call returns the **whole assembly** by
default; `get_host_genome()` additionally gives you control over gaps, ordering
and the per-contig breakdown:

```python
# Default: concatenate all contigs into a single string (sorted by length desc)
full_genome = retriever.get_host_genome("GCF_000005845")
print(f"Total length: {len(full_genome):,} bp")

# Insert 100 N-characters between scaffolds (common for downstream tools)
full_genome_gapped = retriever.get_host_genome(
    "GCF_000005845", gap=100
)

# Preserve FASTA file order instead of sorting by length
full_genome_file_order = retriever.get_host_genome(
    "GCF_000005845", order="file"
)

# Get individual contig sequences as a list
contigs = retriever.get_host_genome("GCF_000005845", mode="list")
print(f"Number of contigs: {len(contigs)}")

# Get a {header: sequence} mapping
contig_dict = retriever.get_host_genome("GCF_000005845", mode="dict")

# Only the largest contig (equivalent to old behaviour)
largest_contig = retriever.get_host_genome("GCF_000005845", mode="first")
```

Inspect assembly fragmentation **without loading the full sequences**:

```python
stats = retriever.get_host_genome_stats("GCF_000005845")
print(f"Contigs  : {stats['contig_count']}")
print(f"Lengths  : {stats['lengths']}")       # e.g. [4500000, 800000, 200000]
print(f"Total bp : {stats['total_length']:,}")
```

The `get_host_sequence()` method also accepts an optional `contig_mode`
parameter for inline use:

```python
# Default: the whole assembly, all contigs joined
seq = retriever.get_host_sequence("GCF_000005845")                      # contig_mode="concat"

# Only the longest contig; warns when that is not the whole genome
seq = retriever.get_host_sequence("GCF_000005845", contig_mode="first")
```

**Every path returns the whole assembly by default.** There is no call that quietly gives you less:

| Call | Default host mode |
|---|---|
| `get_host_sequence()`, `get_host_sequences()` | `"concat"` |
| `get_phage_host_pairs()`, `get_phage_host_pairs_iterator()`, `query_phage_host_pairs()` | `"concat"` |
| `APIClient` equivalents and `GET /phage-host-pairs` | `"concat"` |
| `PhageHostStreamingDataset`, `PhageHostIndexedDataset` | `"concat"` (since 0.9.0; before that, the first contig in file order with no option) |

Passing `contig_mode="first"` anywhere returns the **longest** contig and logs a warning the first
time each multi-contig host is truncated that way.

**Contig ordering** (used by all genome methods):

| `order` value   | Description |
|-----------------|-------------|
| `"length_desc"` | Sort by length descending, then by header name ascending (tie-breaker). **Default.** Fully deterministic. |
| `"file"`        | Preserve the order contigs appear in the FASTA file (best-effort). |

### Phage-Host Pairs with Sequences

Get interaction pairs with both sequences and metadata:

```python
# Always set a limit or a filter: each pair carries a whole host genome,
# and there are over a million pairs
pairs = retriever.get_phage_host_pairs(limit=100)   # full host genomes (contigs concatenated)

# Full host genome even for fragmented (scaffold-level) assemblies
pairs = retriever.get_phage_host_pairs(host_contig_mode="concat")

# Filter by phage source
pairs = retriever.get_phage_host_pairs(
    "p.Source_DB = 'PhagesDB'",
    limit=1000
)

# Several filters, source-provided hosts only
pairs = retriever.get_phage_host_pairs(
    "p.Lifestyle = 'virulent' AND p.Length > 50000 AND h.Assembly_Level = 'Complete Genome'",
    limit=500,
    host_evidence=["source_provided_unspecified"],
)
```

### Memory-Efficient Batch Iteration with Full Genomes

```python
# Iterator default: the whole host assembly in each batch
for batch_df in retriever.get_phage_host_pairs_iterator(batch_size=1000):
    print(f"Processing {len(batch_df)} pairs")

# Only the longest contig, if that is genuinely what you want
for batch_df in retriever.get_phage_host_pairs_iterator(
    host_contig_mode="first",
    batch_size=500,
):
    print(f"Batch: {len(batch_df)} pairs")
    print(f"Host sequence lengths:\n{batch_df['Host_Sequence'].str.len().describe()}")
```

**Returned DataFrame includes:**
- Sequences: `Phage_Sequence`, `Host_Sequence`
- Metadata: `Phage_Source`, `Phage_Source_Type`, `Phage_Taxonomy`, `Phage_Completeness`,
  `Phage_Lifestyle`, `Phage_Cluster`, `Phage_Subcluster`, `Species_Name`, `Host_Assembly_Level`,
  `Host_RefSeq_Category`, `Host_Evidence`, `Host_Method`
- Metrics: `Phage_Length`, `Phage_GC`, `Host_Length`, `Host_GC`

Pairs whose phage or host sequence cannot be found are dropped with a warning. Note that the
species column is `Species_Name` here but `Host_Species` in `get_phage_host_metadata`.

For more pairs than fit in memory, or to feed PyTorch, use the streaming datasets — see
[Machine-learning datasets](machine-learning.md#4-feed-sequences-to-a-model).

## Exporting Data

### Export to FASTA

The retriever returns DataFrames, so writing FASTA is a few lines rather than a method:

```python
def write_fasta(df, path, id_col='Phage_ID', seq_col='Sequence'):
    with open(path, 'w') as handle:
        for _, row in df.iterrows():
            handle.write(f">{row[id_col]}\n{row[seq_col]}\n")

write_fasta(phages_df, "output_phages.fasta")
write_fasta(proteins_df, "output_proteins.fasta", id_col='Protein_ID')
```

The REST API can also return FASTA directly — `POST /phages/fasta` and `POST /proteins/fasta`
with a `phage_ids` / `protein_ids` list (see [REST API](../api/overview.md)).

## Database Statistics

Counts are one SQL query away and cost nothing:

```python
retriever.conn.execute("""
    SELECT Source_DB, COUNT(*) AS phages FROM fact_phages GROUP BY 1 ORDER BY 2 DESC
""").fetchdf()
```

`get_stats()` also reports how many records the phage FASTA index holds. It no longer counts the
protein index, because doing so opened it: a one-line overview call allocated ~43 GB and sat for
~17 minutes. `stats['fasta']['proteins']` is therefore `None` unless that index is already open, and
`stats['fasta']['protein_index']` reports `open` / `loading` / `closed`. The figure most callers
want, `stats['database']['proteins']`, is always there. Pass `load_protein_index=True` to count the
index and accept the cost:

```python
stats = retriever.get_stats()

# Access statistics
print(f"Phages in database: {stats['database']['phages']:,}")
print(f"Proteins in database: {stats['database']['proteins']:,}")
print(f"Hosts in database: {stats['database']['hosts']:,}")
print(f"Phage-host associations: {stats['database']['phage_host_associations']:,}")

print(f"Phages in FASTA: {stats['fasta']['phages']:,}")
print(f"Protein index: {stats['fasta']['protein_index']}")   # closed, unless asked for
print(f"Hosts in FASTA: {stats['fasta']['hosts']:,}")
```

## Advanced SQL Queries

You can use SQL queries directly for complex filtering:

```python
# Complex phage query
query = """
SELECT Phage_ID 
FROM fact_phages 
WHERE Length > 50000 
  AND GC_content BETWEEN 40 AND 60
  AND Lifestyle = 'virulent'
  AND Source_DB IN ('PhagesDB', 'RefSeq')
"""
phages = retriever.get_phage_sequences(query)

# Complex protein query
query = """
SELECT p.Protein_ID
FROM dim_proteins p
JOIN fact_phages ph ON p.Phage_ID = ph.Phage_ID AND p.Source_DB = ph.Source_DB
WHERE p.Molecular_weight > 50000
  AND ph.Source_DB = 'PhagesDB'
"""
proteins = retriever.get_protein_sequences(query)
```

Join on `(Phage_ID, Source_DB)` whenever a query crosses tables: joining on `Phage_ID` alone pairs
the IMG/VR and MetaVR copies of 22,720 shared identifiers with each other.

## Working with DataFrames

All retrieval methods return pandas DataFrames for easy data manipulation:

```python
import pandas as pd

# Get metadata
phages = retriever.get_phage_metadata()

# Filter and analyze
virulent = phages[phages['Lifestyle'] == 'virulent']
print(f"Average length of virulent phages: {virulent['Length'].mean():.0f} bp")

# Group by source
by_source = phages.groupby('Source_DB').agg({
    'Phage_ID': 'count',
    'Length': 'mean',
    'GC_content': 'mean'
})
print(by_source)

# Export to CSV
phages.to_csv('phage_metadata.csv', index=False)
```

## Error Handling

```python
try:
    # Attempt to get host data
    hosts = retriever.get_host_metadata()
except ValueError as e:
    print(f"Host data not available: {e}")
    print("Run the host genome download workflow first")
except FileNotFoundError as e:
    print(f"Database file not found: {e}")
```

## Best Practices

1. **Use `quick_connect()` in Docker**: It automatically finds the correct paths
2. **Use metadata methods for exploration**: They're faster than retrieving sequences
3. **Apply filters in SQL**: More efficient than filtering DataFrames
4. **Limit results during development**: Use `limit` parameter to test queries
5. **Close connections**: Call `retriever.close()` when done

```python
# Example workflow
retriever = quick_connect()

try:
    # Explore metadata first
    meta = retriever.get_phage_metadata("Source_DB = 'PhagesDB'", limit=10)
    print(f"Found {len(meta)} phages")
    
    # Get specific IDs
    phage_ids = meta['Phage_ID'].tolist()

    # Retrieve sequences only for needed phages
    quoted = ', '.join(f"'{i}'" for i in phage_ids)
    sequences = retriever.get_phage_sequences(
        f"SELECT Phage_ID FROM fact_phages WHERE Phage_ID IN ({quoted})"
    )

    # Export results
    with open("selected_phages.fasta", "w") as handle:
        for _, row in sequences.iterrows():
            handle.write(f">{row['Phage_ID']}\n{row['Sequence']}\n")
    
finally:
    retriever.close()
```

## Complete Example

Here's a complete example workflow:

```python
from pbi import quick_connect
import pandas as pd

# Connect
retriever = quick_connect()

# Explore phage metadata: let DuckDB count
print(retriever.conn.execute(
    "SELECT Source_DB, Lifestyle, COUNT(*) AS n FROM fact_phages GROUP BY ALL ORDER BY n DESC"
).fetchdf())

# Get high-quality phage-host pairs with source-provided hosts
pairs = retriever.get_phage_host_pairs(
    where_clause="""
        p.Completeness = 'Complete'
        AND p.Lifestyle = 'virulent'
        AND h.Assembly_Level = 'Complete Genome'
    """,
    host_evidence=["source_provided_unspecified"],
    limit=1000
)

print(f"\nFound {len(pairs)} high-quality pairs")
print(f"Unique phages: {pairs['Phage_ID'].nunique()}")
print(f"Unique hosts: {pairs['Host_ID'].nunique()}")

# Export pairs
pairs[['Phage_ID', 'Host_ID', 'Phage_Source', 'Species_Name']].to_csv(
    'phage_host_pairs.csv',
    index=False
)

# Close connection
retriever.close()
print("\n✅ Done!")
```

## Getting Help

```python
# Print available methods and examples
retriever.help()
```

## Next Steps

- See [Machine Learning Guide](machine-learning.md) for ML dataset preparation
- See [Analysis Guide](analysis-guide.md) for Jupyter notebook usage
- Find a worked example on the [Notebooks](../notebooks.md) page
- Refer to the [Database Schema](../database/overview.md) for available tables and fields
