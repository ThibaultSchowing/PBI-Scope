# Changelog

All notable changes to this project are documented here.

## [0.8.0] - unreleased

### Added

- **Host evidence provenance, on by default.** The pipeline reconciles a PhageScope host-provenance snapshot against the phage metadata and exposes `Host_Evidence`, `Host_Method` and `Provenance_Match_Status` on the `phage_host_associations` view, plus a new `dim_host_provenance` table — so computationally predicted host annotations (BLAST, DeepHost) can be filtered out of ML datasets. A reduced four-column copy of the public 2 December 2026 snapshot ships in `workflow/resources/host_provenance/` (**Apache-2.0**, redistributed with the PhageScope team's permission; not covered by the repository's MIT licence; a top-level `NOTICE` records the exception), so no download is needed. `host_provenance.source` selects `vendored` (default, key-only matching), `archive` (downloads the full public package, verified against a pinned SHA-256, and also checks each host string) or `off`. New `fetch_host_provenance.py`, `build_host_provenance_table.py` and `reconcile_host_provenance.py` scripts and `fetch_host_provenance_archive` / `reconcile_host_provenance` rules. A `host_evidence` filter is available on `PhageHostStreamingDataset`, `PhageHostIndexedDataset`, `SequenceRetriever.get_phage_host_pairs` / `get_phage_host_pairs_iterator` / `get_phage_host_metadata`, the matching `APIClient` methods and the `/phage-host-pairs` and `/phage-host-metadata` endpoints (default `None` — no filtering, so existing code is unaffected; those methods now also return `Host_Evidence` and `Host_Method`, as `NULL` on older databases). Note that "source provided" does **not** mean experimentally validated, and that evidence is independent of — in practice anti-correlated with — host-resolution `Confidence`. See [Host Resolution](database/host-resolution.md#host-evidence-provenance).

- **Benchmarking harness** (`scripts/run_pipeline_benchmark.sh`, `workflow/scripts/benchmarking/`). Every substantive rule now carries a Snakemake `benchmark:` directive writing per-job wall time, peak RSS and I/O under `pipeline_logs/benchmarks/`; a whole-run sampler records peak *concurrent* memory and CPU from the container's cgroup (which per-job peaks cannot give, and which the host-side process tree does not see at all), separating true working set from page cache, and separate scripts capture the machine description, the final disk footprint and sequence-retrieval throughput (`pbi` indexed access, streaming dataset, REST API, and an unindexed baseline). `aggregate_benchmarks.py` combines them into one CSV and Markdown table, recovering the timings of the three cached download rules (which Snakemake forbids from carrying a `benchmark:` directive) by parsing the run log, and reporting seconds per record alongside records per second so the unindexed baseline — four orders of magnitude slower, and therefore `0.0` records/s when rounded — stays legible. See [Benchmarking](developer/benchmarking.md).

- **`measure_usage_memory.py`** — the RAM needed to *read* a finished build, which is the figure a user who installs a release cares about and which the build's own peak overstates by two orders of magnitude. Three cumulative stages, read-only: database queries alone, plus the phage sequence lookup table, plus the protein one. On the December 2026 build: 0.7 GiB, 1.4 GiB and 42.8 GiB respectively — so metadata work and phage retrieval fit on a laptop, while bulk protein access wants a build-class machine or the REST API. See [Benchmarking](developer/benchmarking.md#what-it-costs-to-use-a-build).

- **`database_build_provenance` table.** `pipeline_run_provenance` records the last *full* run, so a database-only rebuild by newer code still carried the old run's commit and the database could not be tied to the code that wrote it. `create_duckdb` now stamps a one-row `database_build_provenance` table (build timestamp, `pbi_version`, `git_commit`, the parent run's timestamp, host-provenance profile/snapshot/checksum, DuckDB and Python versions); the validation report shows it and flags a partial rebuild.

### Fixed

- **The REST API took about 17 minutes to start on a full build.** Its startup logged `get_stats()`, which waits for the protein index (70 M entries, ~43 GB) to load. Startup now logs a row count and answers within seconds; the indexes keep loading in the background, and `/health` reports `sequences_ready` and `indexes_loaded`.
- **One protein request froze the whole REST API while the protein index loaded.** The endpoints are `async` and the retriever blocks, so a request waiting for the index held the event loop: every other request, `/health` included, hung for up to 17 minutes and Docker marked the container unhealthy. Requests that need an index still loading now answer `503` with `Retry-After`.
- **Paging the REST API with `LIMIT … OFFSET …` in `where` returned the first 1000 rows every time.** The server's default `limit=1000` always replaced the clause's `LIMIT … OFFSET …` with a bare `LIMIT 1000`. The default now applies only when `where` has no `LIMIT`, and an explicit `limit` keeps the clause's `OFFSET`.
- **`APIClient.get_phage_host_pairs_iterator` read at most 1000 pairs.** It fetched one request with no limit — which the server caps at its default of 1000 — and sliced it. It now pages on the server, one request per batch, stops on the new `requested` count rather than the batch length, and raises if the server ignores `OFFSET`.
- `/phage-host-pairs` reports `requested` and `skipped` alongside `rows`, so a caller can tell a short last page from pairs skipped for a missing sequence. Unsupported contig modes (`list`, `dict`) answer `400` instead of `500`.
- The genome endpoints answer `404` for an unknown phage or host and `400` for an invalid `order` (`length_desc` or `file`), instead of `500` or silently ignoring it; the host endpoints answer `503` on a build without host genomes. Their parameter descriptions and the API reference listed order values that never existed.
- `SequenceRetriever.is_ready()` returned `False` for ever on a retriever created without `preload`, although nothing was loading.
- The REST API reported version `0.6.0` (hard-coded in `api/app.py` and `api/__init__.py`) whatever the release. It now reports the `pbi` package version, on `/` and in the OpenAPI schema.
- **`get_phage_host_pairs_iterator(batch_size=…)` returned batches 2048 times too large.** `batch_size` was passed to DuckDB's `fetch_df_chunk`, whose argument is a number of 2048-row *vectors*, so the default `batch_size=1000` asked for up to two million pairs per batch — with the sequences attached, the opposite of streaming. Batches are now exactly `batch_size` rows.
- **`ORDER BY` is accepted in a `where_clause`.** `parse_where_clause` split off only `LIMIT`, so an `ORDER BY` stayed among the WHERE conditions; combined with a `host_evidence` filter (which parenthesises those conditions) it produced `(… ORDER BY …) AND …` — a parser error. `ORDER BY` is now separated and re-appended after the conditions, so a reproducible subset can be requested with `where_clause="… ORDER BY pha.Phage_ID"` and `limit=`. Without an `ORDER BY`, repeated calls with a `LIMIT` may return different rows; that is DuckDB's freedom, not a bug.
- `SequenceRetriever.query_phage_host_pairs` ignored `host_evidence`: the parameter was absent, so a caller going through the convenience wrapper silently got unfiltered pairs.
- `get_phage_sequences`, `get_host_sequences` and `get_protein_sequences` appended `LIMIT` unconditionally, so a query that already ended in its own `LIMIT` — what the REST API sends by default — failed with `… LIMIT 2 LIMIT 1000`. The cap is now only appended when the query has none.
- **`POST /phages` and `POST /proteins` with an identifier list never worked**, nor did `POST /phages/fasta` and `POST /proteins/fasta` at all: the id-list branches built a query with `?` placeholders that were never bound ("Values were not provided for the following prepared statement parameters"), and the two FASTA endpoints read `row['id']` / `row['sequence']` from frames whose columns are `Phage_ID` / `Protein_ID` and `Sequence`, so every call raised. Identifiers are now escaped into the query and the FASTA writers use the real column names.
- `GET /phage/{id}/gff3` returned the feature lines without the `##gff-version 3` pragma, so the response was not a valid GFF3 file for tools that require it. The pragma is restored when the stored slice does not carry one.
- **BLAST output format 7 was parsed as if it had no comment lines.** `search_and_annotate` always requests format 7 (for the query and subject lengths), whose hits are wrapped in `#` lines (`# BLASTN 2.16.0+`, `# Fields: …`, `# N hits found`, `# BLAST processed 1 queries`). Those were read as data, so a 10-hit search returned 16 rows, six of them all-NaN with a NaN identifier. Comments are now skipped (`_parse_blast_output`, unit-tested).
- `validate_columns` / `rename_columns` filled `Source_DB` with an empty string when called without an input filename, which downstream looks like a real source for half of the composite key; they now leave it missing and log a warning. The two long-standing `tests/test_column_consistency.py` failures were the tests lagging the code (`Phage_source` is renamed to `Phage_Source` before validation) and are fixed.
- `source_type` is now `public` or `private` in every table. Public rows of the dimension tables and `dim_hosts` were labelled `phagescope` while `fact_phages` used `public`, so the same filter matched in one table and nothing in another. `create_duckdb` writes `public` and normalises any other non-private label.
- The analysis container's entrypoint replaced **any** command starting with `jupyter` by JupyterLab, so `docker compose run --rm analysis jupyter nbconvert --execute …` silently started a server. Only `jupyter lab` (or no command) is replaced now.
- The database validation report (`database_validation.html`) printed its schema section's row counts as raw template text (`{results['tables'].get(...)}`) — the block was a plain string, not an f-string — and labelled `fact_phages` as keyed on `Phage_ID`. Counts are now interpolated and every table is shown keyed on `(Phage_ID, Source_DB)`.
- The host status report's log summary counted phages on `Phage_ID` alone ("Total phages: 1,310,153"), merging the IMG/VR and MetaVR records of shared accessions. It now reports phage records on `(Phage_ID, Source_DB)` and the distinct-ID count separately, labelled.
- The benchmark log parser dropped job completions when a rule's own output was glued onto Snakemake's `Finished jobid:` line (`wget`'s dot progress shares the same stream). Ten of 448 completions were lost in a full build, so the three cached download rules — the only ones whose timings come from the log — were reported as 23 of 26 jobs with the rest counted "unfinished", understating their wall time. Trailing output is now tolerated.
- Provenance stamping was blanked by `docker-compose.yml`: listing `PBI_VERSION` and `PBI_GIT_COMMIT` under `environment:` yields an empty string when the host variable is unset (Compose v2 / Docker 29), and that empty value shadows what the image baked in at build time — so `pipeline_run_provenance.csv` still recorded no code revision. The passthrough entries were removed; run-time overrides are now passed explicitly with `docker compose run -e`.
- `Snakefile.ci` did not include `rules/provenance.smk`, so the CI workflow failed to parse once `create_duckdb` gained its optional host-provenance input. The provenance module is now included there too; the stage stays off, as the CI subset ships no snapshot.
- `pbi_version` and `git_commit` were written empty in `pipeline_run_provenance.csv`: the pipeline image never pip-installs `pbi` and contains no `.git` directory. Both are now stamped into the image as build arguments (`PBI_VERSION`, `PBI_GIT_COMMIT`), overridable at run time, with `pbi_version` falling back to parsing `src/pbi/__init__.py` and a warning logged whenever either field ends up empty. See [Logging & Reports](guides/logging.md).
- **Phage–host queries no longer duplicate IMG/VR / MetaVR records.** `SequenceRetriever.get_phage_host_pairs`, `get_phage_host_pairs_iterator`, `get_phage_host_metadata`, `get_interactions` and both streaming datasets joined `phage_host_associations` to `fact_phages` on `Phage_ID` alone, so each association of a shared `IMGVR_UViG_*` accession was returned twice — once under the other source's label and metadata. On the 2026-12 build that was 41,849 extra rows (3.3%) out of 1,252,358 associations. They now join on `(Phage_ID, Source_DB)`, which on that build drops no association; databases built before `Source_DB` was carried onto the view keep the old join. Phage sequences are likewise fetched per `(Phage_ID, Source_DB)`. (The sequences themselves were never affected: all 22,720 shared accessions have byte-identical sequences in the IMG/VR and MetaVR FASTA files, and the merged `all_phages.fasta` stores each once.)
- **`Source_DB` is now part of the phage–host key.** `phage_host_links.csv`, `phage_host_candidates.csv`, `phage_host_assemblies.csv`, `host_status_report.csv`, `dim_phage_host_links` and the `phage_host_associations` view all carry `Source_DB`. Previously the links were deduplicated on `(Phage_ID, Assembly_Accession)` and the view projected `Phage_ID` alone, so the 22,720 accessions that IMGVR and MetaVR share (`IMGVR_UViG_*`) were collapsed into single rows — merging two distinct phages. Queries that join on `Phage_ID` alone should be updated to use `(Phage_ID, Source_DB)`.

### Changed

- **CI now checks what this release changed.** A new `unit-tests` job runs the whole suite on Python 3.10 — before, CI ran only three test files. In `pipeline-test`, the smoke tests fail instead of skipping when an output is missing (`PBI_CI_STRICT=1`; a build that produced nothing used to pass), a new `tests/test_ci_data_contract.py` checks the build stamp, host evidence, the `(Phage_ID, Source_DB)` join, seeded negatives and iterator batch sizes on real data, and the API image is started on the CI database and exercised end to end by `scripts/ci_api_smoke.py`. The pipeline image is built with `PBI_GIT_COMMIT` so CI databases record the commit under test. The documentation build runs with `--strict` on pull requests, and the stale `add_ci_tests` trigger is gone. See [CI Pipeline Tests](developer/ci-tests.md).
- **Every notebook but 04 rewritten against the 2026-12 build** and committed with executed outputs; each ends in a table of pass/fail checks, so a reader sees which claims were verified. 02 adds sequence verification against the recorded `Length`/`GC_content` and the `(Phage_ID, Source_DB)` / shared-`Protein_ID` pitfalls; 03 measures the GC-negative leakage (ROC-AUC 0.999 with GC features against GC-sampled negatives, 0.714 without, on a host-disjoint split) and contrasts a random split with a host-disjoint one; 05 is one pass through the whole data path; 07 audits GFF3 coverage (95.9%) and identifies the three index-builder causes of the gap; 08 covers every endpoint, including what the API does not serve, and measures the HTTP hop; 09 verifies BLAST self-hits and explains what the hit identifiers mean. `04_data_release_exploration.ipynb` is deferred to the next data release, when the archive layout it reads is settled (see [Future Steps](future-steps.md)); it is the only notebook still committed with a failed cell.
- **Notebooks 00, 01 and 06 rewritten.** `00_pipeline_logs` parses and cross-checks the build's logs instead of listing them — merge and index accounting, the IMG/VR / MetaVR sequence collisions, host resolution on the composite key, `host_download.log` grouped by message type, host FASTA QC, the host-evidence reconciliation and the run's resource profile — and tabulates every cross-check as a pass/fail invariant. `01_database_exploration` now opens with the database structure (tables and views by role, keys, join diagram, the cost of joining on `Phage_ID` alone) before a measured exploration that includes host evidence, a coverage funnel and a sequence-versus-metadata spot-check. `06_reproducibility` explains and verifies code identity, input identity (re-hashing the downloaded files against the manifest) and deterministic sampling, and lists what is not reproducible and how it is mitigated.
- Documentation: [Database Overview](database/overview.md) statistics updated to the 2026-12 build, schema diagram corrected (`dim_hosts`, `dim_host_provenance`, the composite key), and a section on identifiers shared between sources added.

### Documentation

- **Hardware requirements rewritten from measurement.** The installation guide asked for "225+ GB free disk" and "16 GB RAM minimum (32 GB recommended)"; a measured full build needs **420 GB of free disk space** at its peak (413 GiB measured), keeps **280 GB** afterwards and peaks at **82 GiB of RAM**, so the stated minimum would have failed late, after hours of downloading. [Requirements](guides/installation.md#requirements) now gives two tables — what it takes to build the database, and the much smaller cost of *using* one somebody else built (0.7 GiB of RAM for metadata, 1.4 GiB with phage sequences, 42.8 GiB for bulk protein access) — each figure traced to a measured stage and labelled as derived rather than separately tested, and names RAM and disk space explicitly throughout. A warning records that host genomes live under `/data/intermediate/fasta/hosts` and are part of the product, so that directory must not be deleted wholesale. The README quick start carries the same summary, and the two "OOM caution" notes are rewritten in plain language with a pointer to the requirements. Documenting this also showed that the heaviest stage — the per-source data-profiling reports, 52 GiB of RAM — cannot be switched off from the configuration, because `rule all` uses it to trigger the metadata download and merge; making it opt-out is recorded in [Future Steps](future-steps.md).

- The `pbi` package guide documented two methods that do not exist — `get_sequences_by_ids` and `export_fasta` — with examples that could never run; replaced with the real calls. The REST API reference now documents the four batch sequence endpoints and their two request shapes, and states that the API serves private *metadata* but not private *sequences* (with the compose change that enables them).
- **Documentation reorganised and lightened** (6,432 → 5,101 lines, changelog excluded). The three overlapping overview pages (home, "Story", "How it works") are now two: a short home page with a task-oriented "find your way" table, and one [How it works](guides/how-it-works.md) page covering containers, pipeline stages (including host-evidence reconciliation), outputs and build provenance. A new [Notebooks](notebooks.md) page says which notebook answers which question and what each one verifies. The machine-learning guide (824 lines, mostly generic scikit-learn/TensorFlow tutorial) is rewritten around the decisions specific to this data — choosing positives by host evidence, seeded negatives and the GC-feature leakage, host-disjoint splits, streaming — with figures from notebook 03. The command reference keeps only commands that apply to this project, Docker first, with the in-container paths, a database-only rebuild recipe and a troubleshooting table; pipeline operations moved there from the analysis-container guide.
- **Corrections found while doing so.** Examples called `get_stats()` as a first step, which loads the ~43 GB protein index; they now use metadata queries, and `get_stats()` carries a cost warning. `get_protein_sequences_by_phage`, documented in the `pbi` guide, does not exist. Examples filtered on `Lifestyle = 'Lytic'`, a value absent from the data (`virulent`, `temperate`, and `-` / `filtered` for some MetaVR records). Private `interaction` labels were documented as `temperate` or `virulent` only; they are free text, and the guide now warns that every private row becomes an association whatever its label. The command reference pointed `docker run -v pbi-data:/data` at a volume name that does not exist under Compose (which silently mounts a new empty volume) and listed `docker system prune -a --volumes` as a troubleshooting step, which deletes the build; both corrected. The logging guide no longer implies that host ambiguity is detected. Stale "in communication with the DeepHost authors" notes are replaced by the `host_evidence` filter. A broken link in the `pbi` guide is fixed and the site builds with `mkdocs build --strict`.
- The custom-container example (`mount_scripts/docker-compose.custom.yml`) declared its external volume and network as `pbi-data` and `pbi-network`, but Compose names them `<project>_pbi-data` / `<project>_pbi-network`, so the example refused to start. Both now carry `name: ${PBI_PROJECT:-pbi-scope}_…`.
- `BlastSearcher.search_and_annotate`'s docstring claimed it enriches hits with database metadata. It only guesses a source name from the subject identifier, so an accession carrying no source name is reported as `Unknown` and every shared IMG/VR / MetaVR accession as `IMGVR`; documented, with the composite-key join to use instead.

### Known limitations

- Protein BLAST hits are labelled with the **phage** identifier, not the protein's. The merged protein FASTA is headed `>Phage_ID Protein_ID Source_DB` and `makeblastdb` takes the first token as the sequence id, so every protein of a phage shares one subject id and a hit cannot be traced to a `Protein_ID` from the BLAST output alone (resolve it through `dim_proteins` with the alignment coordinates). Fixing it means rebuilding the 26.8 GB protein database from a FASTA whose first token is the `Protein_ID`.
- Private phage and host records carry no sequence statistics: `fact_phages.Length` and `GC_content`, and `dim_hosts.Genome_Length`, are `NULL` for every private row — `ingest_private_sources_into_db()` writes them as missing and never measures the FASTA files it has just validated. The sequences are retrievable as usual, so the values can be computed on the fly, but any query that filters or sorts on length or GC, and GC-difference-based negative sampling, silently omit private records. Fixing it means measuring each private phage and host at ingestion (and re-running the ingestion + database build).
- MetaVR protein records of the 22,720 genomes shared with IMG/VR are served IMG/VR's protein sequence: the two sources reuse protein identifiers for different gene calls, and the protein FASTA keeps one sequence per identifier. Phage genome sequences are unaffected (identical in both sources). See [Identifiers shared between sources](database/overview.md#identifiers-shared-between-sources).

## [0.7.0] - 2026-10-27

Released on GitHub (tag `v0.7.0`) without bumping the in-tree version strings,
which stayed at 0.6.0; these entries were filed under "Unreleased" at the time
and are attributed to their release here.

### Added

- Optional `n8n` example container with BLAST-screening and API-watchdog workflows (`n8n/workflows/`); the API is n8n-compatible for custom workflows. See [n8n Workflows](guides/n8n-integration.md).
- API key authentication (`X-API-Key`, `PBI_API_KEY`) and async BLAST jobs (`POST /blast/jobs`).

### Changed

- Documentation: n8n is presented as an optional example separate from the core services; added the combined `ssh -L 8888:localhost:8886 -L 8000:localhost:8000 -L 5678:localhost:5678` tunnel command; fixed the analysis port in the Docker guide (8886 → 8888).

## [0.6.0] - 2026-09-09

### Added

- BLAST capacity: the pipeline now builds five BLAST databases (`phages`, `proteins`, `hosts`, `private`, `combined`) via `workflow/rules/blast.smk`, with private-vs-public duplicate detection.
- `BlastSearcher` class in the `pbi` package, `pbi blast-search` / `pbi blast-diagnose` CLI commands, and REST API endpoints (`POST /blast/search`, `GET /blast/databases`, `GET /blast/status`).
- `09_blast_search.ipynb` notebook demonstrating sequence similarity search.
- Restored `private_data/test_private/` synthetic example dataset so notebooks can demonstrate private-data ingestion end to end.

### Changed

- Documentation refreshed for v0.6.0: BLAST pipeline stage and outputs, first-run timing warnings (downloading, host resolution, file merging, BLAST database building), PBI-Scope naming consistency, and reference-page index.

## [0.5.0] - 2026-08-24

### Added

- GFF3 gene annotation retrieval: `GFF3Retriever` class, API endpoints, and `07_gff3_annotations.ipynb` notebook.
- Continuous integration pipeline with automated pipeline and `pbi` package tests (see [CI Tests](developer/ci-tests.md)).

## [0.4.0] - 2026-07-20

### Added

- Phage-only private data ingestion: the `hosts/` directory is now optional for private sources. When all `Host_ID` and `Host_name` values are `unknown`, the source is valid without host FASTA files.
- Detailed VS Code remote connection guide (SSH + Dev Containers) in [Analysis Container Guide](guides/analysis-guide.md).
- Security warning section in analysis-guide.md, installation.md, and docker-guide.md explaining the implications of `--ServerApp.disable_check_xsrf=True` and the broader lack of authentication.

### Changed

- Expanded `Dockerfile.analysis` CMD comment to explicitly document the security risks of disabling token auth, password auth, and XSRF protection, with guidance on hardening steps.
- Updated private data ingestion documentation with phage-only mode examples and updated directory structure requirements.

## [0.3.0] - 2026-04-20

### Changed

- Updated project naming consistency to **Phage Bacteria Interactions** across code/docs.
- Refreshed documentation structure and core pages for current infrastructure.
- Added one-read storytelling page describing end-to-end flow.
- Clarified private data ingestion behavior and mandatory host sequence requirements.
- Updated home/current-status sections with dedicated private-data status.
- Documented current API limitation (not supported for sequence-heavy retrieval).
- Added VS Code Dev Containers recommendation in analysis workflow docs.

## [0.2.0]

- Introduced private source ingestion and host mapping improvements.

## [0.1.0]

- Initial public release with pipeline, DuckDB integration, and API prototype.
