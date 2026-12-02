# Known doc ↔ code drift (found 2026-12-02)

Trust the code over these docs; fix them opportunistically.

- `docs/developer/code-structure.md`: project tree omits `gff3.smk`, `blast.smk`,
  `workflow/schemas/`, notebooks 00 and 04–09, `scripts/`, `n8n/`; "Tests" section lists only
  `test_multi_host_parsing.py` (there are ~40 test files); mentions `notebooks/bin/` and
  `docs/archive/` which don't exist in git.
- `docs/developer/ai-workflow.md`: references `tests/test_sequence_retrieval.py` (missing).
- Env var naming: AGENTS.md lists `DATA_PATH` (used by the `pbi` package) while the
  Snakefile uses `PBI_DATA_DIR`; both are valid, for different components.
- `setup.py` `url` points to `ThibaultSchowing/PBI`, not `PBI-Scope`.
- README schema image `docs/img/PBI_Schema_Note.png` is deleted in the working tree (uncommitted).
