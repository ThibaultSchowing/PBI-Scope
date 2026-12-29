# `pbi` package (`src/pbi/`) and REST API (`api/`)

Install: `pip install -e ".[dev]"` (extras: `analysis`, `ml`). CLI entry points: `pbi`, `pbi-blast` → `pbi.cli:main`.
Version: `__version__` in `src/pbi/__init__.py` (read by `setup.py`).

## Entry points
- `pbi.quick_connect()` → `SequenceRetriever` using `get_default_paths()` (env `DATA_PATH`).
- `SequenceRetriever(db, phage_fasta, protein_fasta, host_fasta_path=, host_mapping_path=, private_phage_mapping_path=)`
  - FASTA loading is **lazy/background**: `wait_until_ready()`, `is_ready()`.
  - Inherits `MetadataQueriesMixin` (`metadata_queries.py`): `get_stats`, `get_phages`,
    `get_interactions`, `get_pair_ids_only`, `get_phage_metadata`, `get_host_metadata`,
    `get_phage_host_metadata`, `get_protein_metadata` (most take `where_clause`, `limit`).
    Private observations: `get_private_interactions` (`asserts_interaction=`, `has_condition=`)
    and, since 0.10.0, `get_interaction_conditions`, `get_interaction_measurements`,
    `get_compounds`, `get_interaction_attributes` — all keyed on `Interaction_ID`, each
    returning an empty frame with its full column list on a pre-0.10.0 database.
    ⚠️ `asserts_interaction` is read from `private_interactions`, **never** by joining to
    `private_phage_host_associations`: that table holds condition-free interactions only, so
    the join reported every conditioned row as asserting an interaction.
  - Inherits `SequenceOpsMixin` (`sequence_ops.py`): private low-level fetchers.
  - Own: `get_phage_sequence(s)`, `get_protein_sequences`, `get_host_sequence(s)`,
    `get_host_genome`, `get_host_genome_stats`, `get_phage_genome`, `get_host_by_phage`,
    `get_phage_host_pairs`, `query_phage_host_pairs`, `get_phage_host_pairs_iterator`,
    `create_streaming_dataset`, `create_indexed_dataset`, `help()`, `close()`.
- `fasta_ids.py` — **single source of truth** for FASTA keys: `phage_key`, `protein_key`,
  `normalize_phage_header(raw, source_db)`, `normalize_protein_header(raw, phage_id, source_db)`.
  Headers: phage `>Phage_ID Source_DB`, protein `>Phage_ID Protein_ID Source_DB`.
- `fasta_index.py` — `load_phage_fasta`, `load_protein_fasta`, `HostFastaCache`, `PrivatePhageFastaCache`.
- `fasta_utils.py` — `assemble_genome`, `get_genome_stats` (60 s timeout).
- `query_utils` — `parse_where_clause` splits a user clause into conditions and the trailing
  `ORDER BY`/`LIMIT` (SQL injection surface; be careful); `compose_result_clause(trailing, limit)`
  rebuilds the suffix (an explicit `limit` overrides a clause `LIMIT`, `ORDER BY` is kept);
  `apply_query_limit(query, limit)` caps a whole SELECT unless it already has a `LIMIT`;
  `host_evidence_condition` / `add_host_evidence_filter` / `require_host_provenance`;
  `association_evidence_columns`; `association_phage_join` (the `(Phage_ID, Source_DB)` join).
- `streaming_dataset.py` — `PhageHostStreamingDataset` (IterableDataset), `PhageHostIndexedDataset`,
  `phage_host_collate_fn`; torch optional (stub base classes if missing).
- `negative_examples.NegativeExampleGenerator` — random / GC-based / taxonomy-based / balanced negatives.
- `blast_search.BlastSearcher` — `list_databases`, `search_sequence`, `search_fasta`, `search_and_annotate`.
- `gff3_retrieval.GFF3Retriever` — `get_gff3`, `get_gff3_lines`, `list_phages`, `stats`.
- `private_data.py` — validate/discover private sources, build manifest, ingest into DB,
  prepare sequence artifacts, BLAST duplicate check vs public.
- `api_client.APIClient` — thin HTTP wrapper mirroring the REST endpoints.

## REST API (`api/app.py`, FastAPI, port 8000, `/docs`)
Optional auth: `PBI_API_KEY` env → `X-API-Key` header required (middleware `api_key_auth`).
Endpoints: `/`, `/health`, `/stats`, `/tables`, `POST /query` (SQL),
`/phage-metadata`, `/host-metadata`, `/phage-host-metadata`, `/phage-host-pairs`, `/protein-metadata`,
`/phage/{id}/sequence`, `POST /phages`, `POST /proteins`, `POST /phages/fasta`, `POST /proteins/fasta`,
`/phage/{id}/genome`, `/host/{id}/genome`, `/host/{id}/genome-stats`,
`/phage/{id}/gff3`, `/gff3/stats`, `/gff3/sources`,
`POST /blast/search`, `POST /blast/jobs` (async, 202), `/blast/jobs/{job_id}`, `/blast/jobs`,
`/blast/databases`, `/blast/status`.
The four batch sequence endpoints take **either** `query` (SQL selecting the identifier column) or an
identifier list (`phage_ids` / `protein_ids`), plus `limit`. `APIClient.get_phage_sequences` /
`get_protein_sequences` send the `query` form only.
The `api` service mounts just `pbi-data:/data:ro`, so **private sequences are not served** (private
metadata are, from the database); the analysis container mounts `./private_data` and serves them.
When adding an endpoint: add the matching `APIClient` method + test in `tests/test_api.py`
and `tests/test_api_client.py`, and update `docs/api/overview.md`.

## Notebooks (`notebooks/`, run in analysis container)
00 pipeline logs · 01 DB exploration · 02 sequence retrieval · 03 ML streaming ·
04 data release · 05 end-to-end · 06 reproducibility · 07 GFF3 · 08 API client · 09 BLAST.
All but 04 were rewritten against the 2026-12 build and are committed with executed outputs; each ends
in a table of pass/fail checks. 04 explores a release archive and is deferred to the next release
(`tests/test_notebooks_committed.py` lists it as a known failure). Rebuild them from the builders in
the session scratchpad, or edit in place — but re-execute, since the committed outputs are evidence.
Shared helpers: `notebooks/_shared/notebook_utils.py`. Outputs → `/results` (= `./outputs/`).
