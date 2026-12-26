# Host Genome Resolution

## Overview

This page describes how PBI-Scope resolves phage host information to downloadable bacterial genome assemblies from NCBI RefSeq.

!!! warning "Most hosts are predictions"
    About two thirds of PhageScope's phage–host associations were assigned by its BLAST or
    [DeepHost](https://academic.oup.com/bib/article/23/1/bbab385/6374063) pipelines rather than
    reported by the source database. Every association records which in `Host_Evidence`, and the
    `host_evidence` filter lets you leave predictions out — see
    [Host evidence provenance](#host-evidence-provenance) below. A model trained on unfiltered pairs
    partly learns those predictors' decisions.

Host genome resolution is a critical step because phage metadata from PhageScope contains complex, varied host field formats. A single phage's "Host" field may contain multiple identifiers in different formats, separated by semicolons:

```
NA;GCA 900066335.1;UBA9502;Blautia obeum
```

The pipeline parses this into individual tokens, classifies each token, and resolves them to NCBI assembly accessions.


## Solution

### Stage 1 – Lossless parsing: `phage_host_candidates.csv`

The new standalone `parse_host_field(host_raw)` function splits the raw Host
field into individual tokens:

* Splits on semicolons.
* Normalises `GCA 900066335.1` → `GCA_900066335.1` (space → underscore).
* Drops empty, `NA`, `unknown*`, and `unidentified*` values.
* Classifies each token:
  * `assembly_accession` – matches `GCA_` / `GCF_` pattern.
  * `species_name` – two+ words, genus capitalized (binomial nomenclature).
  * `other` – single words, codes such as `UBA9502`, etc.
* Preserves `Token_Order` (1-based position in the original field).

The pipeline writes **one row per (Phage_ID, token)** to
`phage_host_candidates.csv`.  This is the lossless, auditable record of every
host candidate parsed from the metadata.

#### Example

| Phage_ID | Host_Raw                                  | Host_Token       | Token_Type         | Token_Order |
|----------|-------------------------------------------|------------------|--------------------|-------------|
| phage1   | NA;GCA 900066335.1;UBA9502;Blautia obeum  | GCA_900066335.1  | assembly_accession | 2           |
| phage1   | NA;GCA 900066335.1;UBA9502;Blautia obeum  | UBA9502          | other              | 3           |
| phage1   | NA;GCA 900066335.1;UBA9502;Blautia obeum  | Blautia obeum    | species_name       | 4           |

### Stage 2 – Resolution: `phage_host_assemblies.csv`

Each unique token is resolved independently via `resolve_host_token()`:

* `assembly_accession` → direct NCBI Assembly lookup (confidence 0.95).
* `species_name` → NCBI Taxonomy + Assembly search (confidence 0.70).
* `other` → attempted species search as fallback (confidence 0.30).

The pipeline writes **one row per (Phage_ID, Assembly_Accession)** to
`phage_host_assemblies.csv`.  This is the authoritative flat mapping used to
drive host genome downloads.

#### Which route carries the work

Measured on the December 2026 build (26 public sources), from
`pipeline_logs/reports/host_status_report.csv`: of **1,356,533** candidate
phage–host rows, **1,252,353 (92.3%)** resolved to an assembly and
**104,180 (7.7%)** did not.  Among the resolved rows:

| Resolution_Source           | Confidence | Rows      | Share  |
|-----------------------------|-----------:|----------:|-------:|
| `accession_in_host_field`   | 0.95       | 7,604     | 0.6%   |
| `species_to_taxid_to_assembly` | 0.70    | 963,931   | 77.0%  |
| `fallback`                  | 0.30       | 280,818   | 22.4%  |

So just over a fifth of resolved links come from the lowest-confidence route,
where the host token was not recognisable as a species name and was searched
anyway.  **Confidence here measures how the host *string* was parsed, not how
well the host is established** — a link resolved at 0.70 may still rest on a
computational host prediction upstream.  The two axes are independent; see
[Host evidence provenance](#host-evidence-provenance) below, and filter on both
when the distinction matters.

The assemblies chosen for those resolved rows are
**Complete Genome** 1,135,951 (90.7%), **Scaffold** 56,546 (4.5%),
**Contig** 50,126 (4.0%) and **Chromosome** 9,730 (0.8%).

To recompute after a rebuild, read the report with explicit quoting — one
free-text column contains commas, so DuckDB's strict reader rejects the file
unless `quote='"', escape='"'` are given.

| Column             | Description                                                      |
|--------------------|------------------------------------------------------------------|
| Phage_ID           | Phage identifier                                                 |
| Host_Raw           | Original un-parsed Host field (traceability)                     |
| Host_Token         | Specific token that was resolved                                 |
| Token_Type         | `assembly_accession` / `species_name` / `other`                 |
| Token_Order        | 1-based position in Host_Raw                                    |
| Assembly_Accession | Resolved NCBI accession                                          |
| Resolution_Source  | `accession_in_host_field` / `species_to_taxid_to_assembly` / `fallback` |
| Resolution_Rank    | 1-based rank within results for this token                       |
| Confidence         | Float 0–1 derived from source + rank                            |
| Assembly_Level     | `Complete Genome`, `Chromosome`, `Scaffold`, or `Contig`         |
| RefSeq_Category    | `reference genome`, `representative genome`, or `na`            |
| Quality_Score      | Integer quality score                                            |
| Ambiguous          | `True` when multiple equally-plausible hits exist               |
| Ambiguity_Reason   | Human-readable reason when ambiguous                             |

### Stage 3 – Download unique assemblies

Host genome downloads are now driven by the **unique `Assembly_Accession` values
in `phage_host_assemblies.csv`**.  Each accession is downloaded exactly once,
even if linked to many phages (deduplication).

### Backward-compatible outputs

The following outputs remain unchanged (same columns):

* `host_metadata.csv` – per-assembly metadata (one row per unique assembly).
* `assembly_metadata.csv` – detailed assembly metadata.
* `phage_host_links.csv` – phage→assembly links (extended, one row per unique
  (Phage_ID, Source_DB, Assembly_Accession) triple; `Source_DB` was added so that phages
  sharing an identifier across sources are not merged).

## Caching and TTL

### Snakemake file tracking

Snakemake's file-based dependency tracking ensures the `download_host_genomes`
rule is **not re-executed** when all output files already exist and are newer
than the input phage CSV.

Within a single run, `skip_existing_downloads: true` (default in
`workflow/config/config.yaml`) prevents re-downloading individual genome files
that were already successfully retrieved (validated via size + `>ACGT` peek in
`download_host_genomes_robust.py:_validate_file`). The check runs twice: once
before the FTP fetch (`:826`) and again before decompressing to `.fna` (`:1058`),
so a genome already on disk costs no network traffic at all.

Over a complete build the effect is that re-running the pipeline does nothing:

```console
$ docker compose run --rm pipeline snakemake ... --dry-run
Nothing to be done (all requested files are present and up to date).
```

!!! warning "Timestamps are the only re-run trigger in Docker"

    Snakemake keeps its provenance metadata in `.snakemake/`, which lives at
    `/app/workflow/.snakemake` **inside the image** — not on a mounted volume. Every
    `docker compose run --rm pipeline` therefore starts with that directory empty, and
    Snakemake reports:

    ```
    450 jobs have missing provenance/metadata so that it in part cannot be used to trigger re-runs.
    ```

    Decisions fall back to **file timestamps alone**. Two consequences, and the second
    is the one that bites:

    - a code, parameter or config change does **not** trigger a re-run — the outputs
      still look up to date;
    - so after changing a rule's logic, force it explicitly with
      `--forcerun <rule>` (or delete the outputs); do not assume the pipeline noticed.

### Token resolution cache (4-month TTL)

Host token resolution (NCBI Assembly + Taxonomy lookups for ~1800 unique tokens)
is also cached persistently:

- `host_token_resolution_cache.json` (default: `pipeline_logs/csv/host_token_resolution_cache.json`)
- `bacterial_cache.json` (TaxID → is-bacterial, same directory)

`workflow/config/config.yaml`:

```yaml
reuse_host_resolution_cache: true   # reuse cache when fresh
host_resolution_cache_ttl_days: 120  # 4 months — stale cache is ignored
```

- `reuse_host_resolution_cache: false` → cache never reused (force NCBI).
- `host_resolution_cache_ttl_days: 0` or `null` → TTL disabled (cache never expires).
- `120` (default) → file `mtime` older than `120d` is considered stale: logged as
  `⏰ Cache stale: ... is 130.2d old (TTL 120d) — ignoring` and re-resolved.

Bacterial cache uses the same TTL.

The downloader logs cache freshness on each run:

```
✓ Cache fresh: host_token_resolution_cache.json is 3.2d old (TTL 120d, 117d remaining)
⏰ Cache stale: bacterial_cache.json is 125.0d old (TTL 120d) — ignoring
```

### How to control re-execution

| Goal | Command |
|------|---------|
| **Force fresh NCBI resolution for this run only** | `snakemake --cores all --use-conda --config reuse_host_resolution_cache=false --forcerun download_host_genomes` |
| **Force refresh after 4 months** | Delete caches: `rm /pipeline-logs/csv/host_token_resolution_cache.json /pipeline-logs/csv/bacterial_cache.json` then `snakemake --cores all --use-conda --forcerun download_host_genomes` |
| **Change TTL** | Edit `workflow/config/config.yaml: host_resolution_cache_ttl_days: 30` (1 month) or `0` (never expire), then `snakemake --cores all --use-conda` |
| **Force re-download of one host** | `rm /data/intermediate/fasta/hosts/GCF_xxx.fna*` then `snakemake --cores all --use-conda` (with `skip_existing: true` others are skipped) |
| **Resume after kill (checkpoint)** | `snakemake` automatically reuses `host_metadata.csv.checkpoint` / `assembly_metadata.csv.checkpoint` flushed every `host_checkpoint_every: 100` accessions — just re-run `docker compose run --rm pipeline` |
| **Full host refresh** | `rm /pipeline-logs/csv/host_token_resolution_cache.json /pipeline-logs/csv/phage_host_*.csv; snakemake --forcerun download_host_genomes --config host_resolution_cache_ttl_days=0` |

`host_stats_timeout: 60` and `host_max_fasta_bytes: 500M` bound per-genome `GC` calculation so a single bad-block `5.1M` file (e.g. `GCF_005671395.1`) cannot hang the `5518`-genome loop — it is recorded as `GC=-` and the pipeline continues.

## Testing

New unit tests in `tests/test_multi_host_parsing.py`:

* `TestParseHostField` – 18 tests for the `parse_host_field()` function,
  including all examples from the problem statement.
* `TestGenerateCandidates` – 5 tests for `_generate_candidates()`.
* `TestBuildAssemblyLinks` – 7 tests for `_build_assembly_links()`, including
  multi-host, unresolved, and ambiguous cases.

All 31 tests pass without NCBI credentials.

## API

```python
from download_host_genomes_robust import parse_host_field, resolve_host_token, HostToken

# Parse a complex Host field into tokens
tokens = parse_host_field("NA;GCA 900066335.1;UBA9502;Blautia obeum")
# → [HostToken('GCA_900066335.1', 'assembly_accession', 2),
#    HostToken('UBA9502', 'other', 3),
#    HostToken('Blautia obeum', 'species_name', 4)]

# Resolve a token to assembly links (requires NCBI credentials)
from assembly_resolver import AssemblyResolver
resolver = AssemblyResolver(email='user@example.org')
links = resolve_host_token(tokens[0], resolver, phage_id='p1', host_raw='NA;GCA 900066335.1;...')
# → [ResolvedAssemblyLink(assembly_accession='GCA_900066335.1', confidence=0.95, ...)]
```

## Files Changed

1. `workflow/scripts/sequences/download_host_genomes_robust.py` – Added
   `HostToken`, `ResolvedAssemblyLink`, `parse_host_field()`,
   `resolve_host_token()`, helper methods `_generate_candidates()` and
   `_build_assembly_links()`, and replaced the single-host `process_all_hosts()`
   with a multi-host pipeline.
2. `workflow/rules/hosts.smk` – Added `phage_host_candidates` and
   `phage_host_assemblies` as rule outputs.
3. `workflow/config/config.yaml` – Added `phage_host_candidates_output` and
   `phage_host_assemblies_output` config keys.
4. `tests/test_multi_host_parsing.py` – New unit tests.

## Host evidence provenance

PhageScope records a `Host` annotation but the bulk metadata tables say nothing about **how** that
annotation was obtained. The PhageScope team publishes that information separately, as a dated,
record-level provenance snapshot. PBI-Scope reconciles it against the phage metadata and exposes
the result in the database, so that computationally predicted host annotations can be filtered out
of machine-learning datasets.

This is **on by default**: a reduced copy of the 2 December 2026 snapshot ships with the repository
(see [Where the snapshot comes from](#where-the-snapshot-comes-from)), so a fresh clone builds
`dim_host_provenance` without any download or configuration.

### Evidence categories

| `Host_Evidence` | Meaning |
|---|---|
| `predicted` | Computational inference — `Host_Method` is `BLAST` or `DeepHost` |
| `source_provided_unspecified` | A non-missing host supplied by the source database |
| `missing` | Host absent, or a whole-field placeholder (`-`, `NA`, `unknown`, …) |
| `private_user_supplied` | A pairing you supplied through private-data ingestion |

On the December 2026 build, of **1,252,358** phage-host associations: **803,697 (64.2%)**
`predicted`, **448,656 (35.8%)** `source_provided_unspecified`, **5** `private_user_supplied` (the
synthetic test source), and none NULL. So roughly two associations in three rest on a
computational host prediction made upstream, which is the single most important thing to know
before training anything on them.

!!! warning "`source_provided_unspecified` does not mean experimentally validated"

    The snapshot records no per-association experimental method or reference: every non-missing
    record carries `Experimental_Evidence_Status = not_recorded`, which means *this snapshot does
    not record it*, **not** that the association was never validated. Some source-provided records
    are themselves predictions. An experiment-only subset cannot be derived from this data, and
    `source_provided_unspecified` must not be relabelled as experimental or curated.

!!! warning "Evidence is independent of resolution confidence"

    `Confidence` (above) measures how cleanly PBI-Scope parsed the host *string* into an assembly.
    It is **not** a measure of evidence quality, and in practice the two are close to
    anti-correlated: predicted hosts are emitted as clean species names and resolve at high
    confidence, while the low-confidence fallback path is populated almost entirely by
    source-provided annotations. Filtering on `Confidence >= 0.70` alone therefore keeps *all* the
    predictions. Filter on both axes:

    ```sql
    SELECT * FROM phage_host_associations
    WHERE Host_Evidence <> 'predicted';          -- evidence axis
    ```

    combined with a `Confidence` threshold from `host_status_report.csv` for the parsing axis.

### Where the snapshot comes from

`host_provenance.source` in `workflow/config/config.yaml` selects one of three modes:

| `source` | What the pipeline uses | Host check |
|---|---|---|
| `vendored` (default) | `workflow/resources/host_provenance/phagescope_host_provenance_2026-12-02.parquet`, shipped in the repository | key only |
| `archive` | the full public package, downloaded from PhageScope and verified against a pinned SHA-256 | key **and** host string |
| `off` | nothing — `dim_host_provenance` is absent and the evidence columns are `NULL` | — |

The vendored file is a four-column derivation of the public package (`Phage_Accession`,
`Source_Database`, `Host_Evidence`, `Host_Method`; 1,350,636 records, 6.6 MB). Two of the dropped
columns are restored exactly from its sidecar — the snapshot date is constant and the
experimental-evidence status is fully determined by `Host_Evidence` — and the derivation script
checks both facts before dropping them. What is lost is the host string, so in `vendored` mode
reconciliation matches on the key alone. Use `archive` when you want each record's host verified
against the snapshot as well:

```yaml
host_provenance:
  source: "archive"   # downloads ~22 MB once, into archive_dir
```

The vendored snapshot is redistributed with the permission of the PhageScope team under the
**Apache License 2.0**, not the MIT licence of the rest of PBI-Scope; see `LICENSE`, `NOTICE` and
`README.md` in `workflow/resources/host_provenance/`, which also give the command that regenerates
it from the public archive. The public package is at
<https://phagescope.deepomics.org/public-downloads/host-provenance/phagescope-host-provenance-2026-12-02.tar.gz>
(SHA-256 `24dfe9afdecff41c4cefe73781adb3f0340ae0fc696ac89f02bfc55ac8614ab0`).

PhageScope's data keep growing, while the snapshot is fixed: the shipped copy pins the evidence
labels used for a given build, and a newer snapshot is adopted by changing `archive_url` and
`archive_sha256` together, deliberately.

The pipeline runs `reconcile_host_provenance` before building the database, writing
`host_provenance_reconciliation.csv` and a `.summary.json` to `pipeline_logs/csv/`. The summary
records the mode (`provenance_profile`), the upstream checksum, and whether the host check was
performed (`host_check: performed | not_performed`).

### Matching rules

Reconciliation matches on **accession plus source database**, then requires the host annotation to
agree with the snapshot:

| `Provenance_Match_Status` | Meaning |
|---|---|
| `matched` | Unique key, host agrees — provenance transferred |
| `host_mismatch` | Key found, host differs — nothing transferred |
| `not_found` | Key absent from the snapshot |
| `ambiguous_key` | Several snapshot records share the key — no record chosen |
| `missing_key` | Accession or source database empty |

Only `matched` rows carry evidence. **Unmatched rows must not be counted as predicted,
source-provided or missing** — their evidence fields are empty, and the summary's evidence counts
cover matched rows only.

Matching on accession alone would be wrong: IMGVR and MetaVR share `IMGVR_UViG_*` identifiers, and
every one of those pairs disagrees on evidence (IMGVR source-provided, MetaVR predicted). Source
labels are normalised with an alias map, since PBI-Scope's own names differ from the upstream
dataset names for two sources (`IMGVR` → `IMG_VR`, `TYMEFLIES` → `TYMEFLIES_Viral`). A source label
that cannot be mapped **fails the rule** rather than silently reporting every one of its records as
`not_found`.

### What reconciliation finds on a real build

Against the public metadata of the 2026-12 build (1,350,636 records, data snapshot 2026-07-05):

| | `vendored` (key only) | `archive` (key + host) |
|---|---:|---:|
| `matched` | 1,350,635 | 1,350,622 |
| `host_mismatch` | 0 | 13 |
| `missing_key` | 1 | 1 |
| `not_found`, `ambiguous_key` | 0 | 0 |

The 13 mismatches are all IMG/VR records whose host PBI-Scope reads as empty while the snapshot
stores the literal text `nan`; both are missing values, and key-only matching labels them
`missing`, which is correct. The `missing_key` row is an upstream Genbank record with an empty
accession. Evidence counts over matched rows: 820,551 predicted, 512,326 source-provided, 17,758
missing (17,745 in `archive` mode).

### Provenance of the provenance

In `archive` mode, `fetch_host_provenance.py` verifies the archive against the pinned SHA-256,
extracts it refusing absolute paths, `..` and links, and checks every file against the package's
own `SHA256SUMS`. `build_host_provenance_table.py` then cross-checks row and evidence counts against
its `manifest.json` and writes a sidecar (`*.parquet.json`) recording the upstream SHA-256, snapshot
date, row count, evidence counts, which columns were dropped and how the restorable ones are
restored. The vendored file carries the same sidecar. Report the snapshot date and the match coverage whenever you publish
figures derived from it — the snapshot is dated independently of the data snapshot the database was
built from, and the two can diverge.
