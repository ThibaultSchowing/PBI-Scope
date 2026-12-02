# Testing

- Framework: pytest, `tests/` (one file per module/feature, ~40 files).
- Fixtures: `tests/conftest.py` — in-memory DuckDB with minimal schema, temp FASTA files,
  pre-built `SequenceRetriever`.
- Unit tests: no Docker, no network, use `tmp_path`.
- Needs real pipeline output (skip/fail locally): `test_pbi_ci_smoke.py`,
  `test_streaming_dataset_real.py`, `test_integration_genome_download.py` (network).
- Shell test: `tests/test_fasta_merge_shell_logic.sh`.

## Commands
```bash
python -m pip install -e ".[dev]"        # once; pbi is NOT installed in the base anaconda env
python -m pytest tests/ -v
python -m pytest tests/test_schema_contracts.py -v
```

## CI (`.github/workflows/ci.yml`)
On PR to main / push: builds `workflow/Dockerfile`, runs `Snakefile.ci` (RefSeq + PhagesDB +
`private_data/test_private`), then inside the image runs
`test_pbi_ci_smoke.py`, `test_private_data_ingestion.py`, `test_gff3_retrieval.py`.
Docs deploy: `.github/workflows/deploy-mkdocs.yml`.

## Where to add tests (from docs/developer/ai-workflow.md)
| Change | Test file |
|--------|-----------|
| New source / FASTA key logic | `test_fasta_ids_and_naming.py` |
| Schema contract / column | `test_schema_contracts.py`, `test_column_consistency.py` |
| Metadata query / sequence op | `test_get_pair_ids_only.py`, `test_query_utils.py`, or a new file (`test_sequence_retrieval.py` is referenced in docs but does not exist) |
| API endpoint | `test_api.py`, `test_api_client.py` |
| Private data | `test_private_data_ingestion.py`, `test_sequence_retrieval_private_paths.py` |
| Host resolution | `test_multi_host_parsing.py`, `test_host_field_parsing.py`, `test_assembly_resolver.py`, `test_host_resolution_ttl.py` |
