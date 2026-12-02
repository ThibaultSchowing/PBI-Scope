@AGENTS.md

# Claude Code notes (in addition to AGENTS.md above)

`AGENTS.md` is the shared, tool-agnostic guide (also read by Copilot via
`.github/copilot-instructions.md`). This file adds Claude-specific context.
Keep project-wide rules in `AGENTS.md`; put Claude-only notes here.

## Deeper context (read on demand, not every session)

| File | Read when working on |
|------|----------------------|
| `.claude/context/architecture.md` | Containers, volumes, path/env-var resolution, end-to-end data flow |
| `.claude/context/pipeline.md` | Snakemake rules → scripts → outputs, config keys, CI subset |
| `.claude/context/database.md` | DuckDB tables/views, keys, private-data tables |
| `.claude/context/pbi-and-api.md` | `src/pbi/` package classes and `api/app.py` endpoints |
| `.claude/context/git-workflow.md` | Branching, PRs, releases, what belongs in git |
| `.claude/context/testing.md` | Test layout, how to run, what needs real data |
| `.claude/context/known-doc-drift.md` | Places where docs disagree with code |

## Working environment

- This checkout (`/data/thibault.schowing/PBI-Scope`) lives **on the server that
  runs the pipeline** — Docker is available and `pipeline_logs/` holds real logs.
  Real outputs are in the `pbi-data` named Docker volume, not in `./data/`.
- Local `python` (anaconda 3.13) does **not** have `pbi` installed. Before running
  tests: `python -m pip install -e ".[dev]"` (ask the user first if unsure).
- Never start `docker compose run --rm pipeline` (12–18 h, hits NCBI/PhageScope)
  without explicit user approval. Prefer single-rule runs or `Snakefile.ci`.
- `.env` contains real credentials — never print, commit, or copy it.

## Change conventions

- Conventional commits (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`).
- Every code change: add/adjust a test in `tests/`, run `python -m pytest tests/ -v`.
- User-facing change → update `docs/` (MkDocs) and `docs/changelog.md`.
- Column changes → follow the schema-contract change matrix
  (`docs/developer/code-structure.md#schema-contracts`).
