# Changelog

All notable changes to this project are documented here.

## [Unreleased]

### Added

- **Host evidence provenance (optional).** When a PhageScope host-provenance snapshot is supplied, the pipeline reconciles it against the phage metadata and exposes `Host_Evidence`, `Host_Method` and `Provenance_Match_Status` on the `phage_host_associations` view, plus a new `dim_host_provenance` table — so computationally predicted host annotations (BLAST, DeepHost) can be filtered out of ML datasets. New `host_provenance` config block (off by default), `reconcile_host_provenance` rule, `build_host_provenance_table.py` / `reconcile_host_provenance.py` scripts, and a `host_evidence` filter on `PhageHostStreamingDataset` / `PhageHostIndexedDataset` (default `None` — no filtering, so existing code is unaffected). Note that "source provided" does **not** mean experimentally validated, and that evidence is independent of — in practice anti-correlated with — host-resolution `Confidence`. See [Host Resolution](database/host-resolution.md#host-evidence-provenance-optional).

- Optional `n8n` example container with BLAST-screening and API-watchdog workflows (`n8n/workflows/`); the API is n8n-compatible for custom workflows. See [n8n Workflows](guides/n8n-integration.md).
- API key authentication (`X-API-Key`, `PBI_API_KEY`) and async BLAST jobs (`POST /blast/jobs`).

- **Benchmarking harness** (`scripts/run_pipeline_benchmark.sh`, `workflow/scripts/benchmarking/`). Every substantive rule now carries a Snakemake `benchmark:` directive writing per-job wall time, peak RSS and I/O under `pipeline_logs/benchmarks/`; a whole-run sampler records peak *concurrent* memory and CPU from the container's cgroup (which per-job peaks cannot give, and which the host-side process tree does not see at all), separating true working set from page cache, and separate scripts capture the machine description, the final disk footprint and sequence-retrieval throughput (`pbi` indexed access, streaming dataset, REST API, and an unindexed baseline). `aggregate_benchmarks.py` combines them into one CSV and Markdown table, recovering the timings of the three cached download rules (which Snakemake forbids from carrying a `benchmark:` directive) by parsing the run log, and reporting seconds per record alongside records per second so the unindexed baseline — four orders of magnitude slower, and therefore `0.0` records/s when rounded — stays legible. See [Benchmarking](developer/benchmarking.md).

### Fixed

- The benchmark log parser dropped job completions when a rule's own output was glued onto Snakemake's `Finished jobid:` line (`wget`'s dot progress shares the same stream). Ten of 448 completions were lost in a full build, so the three cached download rules — the only ones whose timings come from the log — were reported as 23 of 26 jobs with the rest counted "unfinished", understating their wall time. Trailing output is now tolerated.
- Provenance stamping was blanked by `docker-compose.yml`: listing `PBI_VERSION` and `PBI_GIT_COMMIT` under `environment:` yields an empty string when the host variable is unset (Compose v2 / Docker 29), and that empty value shadows what the image baked in at build time — so `pipeline_run_provenance.csv` still recorded no code revision. The passthrough entries were removed; run-time overrides are now passed explicitly with `docker compose run -e`.
- `Snakefile.ci` did not include `rules/provenance.smk`, so the CI workflow failed to parse once `create_duckdb` gained its optional host-provenance input. The provenance module is now included there too; the stage stays off, as the CI subset ships no snapshot.
- `pbi_version` and `git_commit` were written empty in `pipeline_run_provenance.csv`: the pipeline image never pip-installs `pbi` and contains no `.git` directory. Both are now stamped into the image as build arguments (`PBI_VERSION`, `PBI_GIT_COMMIT`), overridable at run time, with `pbi_version` falling back to parsing `src/pbi/__init__.py` and a warning logged whenever either field ends up empty. See [Logging & Reports](guides/logging.md).
- **`Source_DB` is now part of the phage–host key.** `phage_host_links.csv`, `phage_host_candidates.csv`, `phage_host_assemblies.csv`, `host_status_report.csv`, `dim_phage_host_links` and the `phage_host_associations` view all carry `Source_DB`. Previously the links were deduplicated on `(Phage_ID, Assembly_Accession)` and the view projected `Phage_ID` alone, so the 22,720 accessions that IMGVR and MetaVR share (`IMGVR_UViG_*`) were collapsed into single rows — merging two distinct phages. Queries that join on `Phage_ID` alone should be updated to use `(Phage_ID, Source_DB)`.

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
