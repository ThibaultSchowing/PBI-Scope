# Changelog

All notable changes to this project are documented here.

## [Unreleased]

### Added

- **Host evidence provenance, on by default.** The pipeline reconciles a PhageScope host-provenance snapshot against the phage metadata and exposes `Host_Evidence`, `Host_Method` and `Provenance_Match_Status` on the `phage_host_associations` view, plus a new `dim_host_provenance` table — so computationally predicted host annotations (BLAST, DeepHost) can be filtered out of ML datasets. A reduced four-column copy of the public 2 December 2026 snapshot ships in `workflow/resources/host_provenance/` (**Apache-2.0**, redistributed with the PhageScope team's permission; not covered by the repository's MIT licence; a top-level `NOTICE` records the exception), so no download is needed. `host_provenance.source` selects `vendored` (default, key-only matching), `archive` (downloads the full public package, verified against a pinned SHA-256, and also checks each host string) or `off`. New `fetch_host_provenance.py`, `build_host_provenance_table.py` and `reconcile_host_provenance.py` scripts and `fetch_host_provenance_archive` / `reconcile_host_provenance` rules. A `host_evidence` filter is available on `PhageHostStreamingDataset`, `PhageHostIndexedDataset`, `SequenceRetriever.get_phage_host_pairs` / `get_phage_host_pairs_iterator` / `get_phage_host_metadata`, the matching `APIClient` methods and the `/phage-host-pairs` and `/phage-host-metadata` endpoints (default `None` — no filtering, so existing code is unaffected; those methods now also return `Host_Evidence` and `Host_Method`, as `NULL` on older databases). Note that "source provided" does **not** mean experimentally validated, and that evidence is independent of — in practice anti-correlated with — host-resolution `Confidence`. See [Host Resolution](database/host-resolution.md#host-evidence-provenance).

- Optional `n8n` example container with BLAST-screening and API-watchdog workflows (`n8n/workflows/`); the API is n8n-compatible for custom workflows. See [n8n Workflows](guides/n8n-integration.md).
- API key authentication (`X-API-Key`, `PBI_API_KEY`) and async BLAST jobs (`POST /blast/jobs`).

- **Benchmarking harness** (`scripts/run_pipeline_benchmark.sh`, `workflow/scripts/benchmarking/`). Every substantive rule now carries a Snakemake `benchmark:` directive writing per-job wall time, peak RSS and I/O under `pipeline_logs/benchmarks/`; a whole-run sampler records peak *concurrent* memory and CPU from the container's cgroup (which per-job peaks cannot give, and which the host-side process tree does not see at all), separating true working set from page cache, and separate scripts capture the machine description, the final disk footprint and sequence-retrieval throughput (`pbi` indexed access, streaming dataset, REST API, and an unindexed baseline). `aggregate_benchmarks.py` combines them into one CSV and Markdown table, recovering the timings of the three cached download rules (which Snakemake forbids from carrying a `benchmark:` directive) by parsing the run log, and reporting seconds per record alongside records per second so the unindexed baseline — four orders of magnitude slower, and therefore `0.0` records/s when rounded — stays legible. See [Benchmarking](developer/benchmarking.md).

### Fixed

- The database validation report (`database_validation.html`) printed its schema section's row counts as raw template text (`{results['tables'].get(...)}`) — the block was a plain string, not an f-string — and labelled `fact_phages` as keyed on `Phage_ID`. Counts are now interpolated and every table is shown keyed on `(Phage_ID, Source_DB)`.
- The host status report's log summary counted phages on `Phage_ID` alone ("Total phages: 1,310,153"), merging the IMG/VR and MetaVR records of shared accessions. It now reports phage records on `(Phage_ID, Source_DB)` and the distinct-ID count separately, labelled.
- The benchmark log parser dropped job completions when a rule's own output was glued onto Snakemake's `Finished jobid:` line (`wget`'s dot progress shares the same stream). Ten of 448 completions were lost in a full build, so the three cached download rules — the only ones whose timings come from the log — were reported as 23 of 26 jobs with the rest counted "unfinished", understating their wall time. Trailing output is now tolerated.
- Provenance stamping was blanked by `docker-compose.yml`: listing `PBI_VERSION` and `PBI_GIT_COMMIT` under `environment:` yields an empty string when the host variable is unset (Compose v2 / Docker 29), and that empty value shadows what the image baked in at build time — so `pipeline_run_provenance.csv` still recorded no code revision. The passthrough entries were removed; run-time overrides are now passed explicitly with `docker compose run -e`.
- `Snakefile.ci` did not include `rules/provenance.smk`, so the CI workflow failed to parse once `create_duckdb` gained its optional host-provenance input. The provenance module is now included there too; the stage stays off, as the CI subset ships no snapshot.
- `pbi_version` and `git_commit` were written empty in `pipeline_run_provenance.csv`: the pipeline image never pip-installs `pbi` and contains no `.git` directory. Both are now stamped into the image as build arguments (`PBI_VERSION`, `PBI_GIT_COMMIT`), overridable at run time, with `pbi_version` falling back to parsing `src/pbi/__init__.py` and a warning logged whenever either field ends up empty. See [Logging & Reports](guides/logging.md).
- **Phage–host queries no longer duplicate IMG/VR / MetaVR records.** `SequenceRetriever.get_phage_host_pairs`, `get_phage_host_pairs_iterator`, `get_phage_host_metadata`, `get_interactions` and both streaming datasets joined `phage_host_associations` to `fact_phages` on `Phage_ID` alone, so each association of a shared `IMGVR_UViG_*` accession was returned twice — once under the other source's label and metadata. On the 2026-12 build that was 41,849 extra rows (3.3%) out of 1,252,358 associations. They now join on `(Phage_ID, Source_DB)`, which on that build drops no association; databases built before `Source_DB` was carried onto the view keep the old join. Phage sequences are likewise fetched per `(Phage_ID, Source_DB)`. (The sequences themselves were never affected: all 22,720 shared accessions have byte-identical sequences in the IMG/VR and MetaVR FASTA files, and the merged `all_phages.fasta` stores each once.)
- **`Source_DB` is now part of the phage–host key.** `phage_host_links.csv`, `phage_host_candidates.csv`, `phage_host_assemblies.csv`, `host_status_report.csv`, `dim_phage_host_links` and the `phage_host_associations` view all carry `Source_DB`. Previously the links were deduplicated on `(Phage_ID, Assembly_Accession)` and the view projected `Phage_ID` alone, so the 22,720 accessions that IMGVR and MetaVR share (`IMGVR_UViG_*`) were collapsed into single rows — merging two distinct phages. Queries that join on `Phage_ID` alone should be updated to use `(Phage_ID, Source_DB)`.

### Changed

- **Notebooks 00, 01 and 06 rewritten.** `00_pipeline_logs` parses and cross-checks the build's logs instead of listing them — merge and index accounting, the IMG/VR / MetaVR sequence collisions, host resolution on the composite key, `host_download.log` grouped by message type, host FASTA QC, the host-evidence reconciliation and the run's resource profile — and tabulates every cross-check as a pass/fail invariant. `01_database_exploration` now opens with the database structure (tables and views by role, keys, join diagram, the cost of joining on `Phage_ID` alone) before a measured exploration that includes host evidence, a coverage funnel and a sequence-versus-metadata spot-check. `06_reproducibility` explains and verifies code identity, input identity (re-hashing the downloaded files against the manifest) and deterministic sampling, and lists what is not reproducible and how it is mitigated.
- Documentation: [Database Overview](database/overview.md) statistics updated to the 2026-12 build, schema diagram corrected (`dim_hosts`, `dim_host_provenance`, the composite key), and a section on identifiers shared between sources added.
- Documentation: n8n is presented as an optional example separate from the core services; added the combined `ssh -L 8888:localhost:8886 -L 8000:localhost:8000 -L 5678:localhost:5678` tunnel command; fixed the analysis port in the Docker guide (8886 → 8888).

### Known limitations

- MetaVR protein records of the 22,720 genomes shared with IMG/VR are served IMG/VR's protein sequence: the two sources reuse protein identifiers for different gene calls, and the protein FASTA keeps one sequence per identifier. Phage genome sequences are unaffected (identical in both sources). See [Identifiers shared between sources](database/overview.md#identifiers-shared-between-sources).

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
