# CI Pipeline Tests

GitHub Actions checks every pull request to `main` twice: once on fixtures, quickly, and once
against a real — small — build of the pipeline, through both the `pbi` package and the REST API.

| Property | Value |
|----------|-------|
| Workflow | `.github/workflows/ci.yml` |
| Triggers | Pull requests to `main`, pushes to `main`, manual dispatch |
| Jobs | `unit-tests` (~10 min) and `pipeline-test` (~40 min with a warm cache), in parallel |
| Docs | `.github/workflows/deploy-mkdocs.yml` builds the site with `--strict` on every PR |

---

## `unit-tests` — the whole suite on fixtures

Python 3.10 (the API image's version), `pip install -e ".[dev]" -r api/requirements.txt "httpx<0.28"`,
then `pytest tests/`. Everything runs on temporary fixtures; the tests that need a real build
(`test_pbi_ci_smoke.py`, `test_ci_data_contract.py`) skip here and run in the next job. The NCBI tests
skip without `NCBI_EMAIL`.

`httpx<0.28` is needed because FastAPI 0.109's `TestClient` uses an argument httpx 0.28 removed.
Reproduce the job locally with the same pins:

```bash
docker run --rm -v "$PWD":/src:ro python:3.10-slim bash -c '
  cp -r /src /work && cd /work &&
  pip install -q -e ".[dev]" -r api/requirements.txt "httpx<0.28" &&
  python -m pytest tests/ -q'
```

---

## `pipeline-test` — a real build, checked end to end

| Step | What it does |
|---|---|
| Build pipeline image | `workflow/Dockerfile`, with `PBI_GIT_COMMIT=${{ github.sha }}` as a build argument so the database records the commit under test (the build context has no `.git`) |
| Run pipeline | `Snakefile.ci`: RefSeq + PhagesDB + the synthetic `test_private` source, host genomes downloaded, host provenance from the vendored snapshot, no BLAST databases |
| Smoke and data-contract tests | inside the pipeline image, with `PBI_CI_STRICT=1` |
| Build API image | `Dockerfile.api` — the image users deploy |
| Test the REST API | starts that image on the CI database with an API key and runs `scripts/ci_api_smoke.py` |
| Artifacts | `pipeline-logs` and `merged-data`, kept 7 days |

### Strict mode

Run by hand against a partial build, the smoke and data-contract tests **skip** what is missing. In CI
`PBI_CI_STRICT=1` turns those skips into **failures**: the CI subset builds every output they read, so
a missing database, FASTA index or host genome there means the build broke, not that the test does not
apply. Before strict mode, a build that produced nothing still showed a green test step.

### What the tests check

| File | Checks |
|---|---|
| `tests/test_pbi_ci_smoke.py` | the `pbi` package end to end: connection, metadata queries, phage and host genomes in every mode, phage–host pairs with sequences, error handling |
| `tests/test_ci_data_contract.py` | what 0.8.0 promises about the data: the build is stamped (`database_build_provenance` with this version and commit, `pipeline_run_provenance.pbi_version`); every association has a known `Host_Evidence` (≤ 5% missing, for phages newer than the snapshot), private ones are `private_user_supplied`, and the `host_evidence` filter returns only what was asked; associations join exactly one phage on `(Phage_ID, Source_DB)`; seeded negatives are reproducible and never repeat a recorded pair; the pair iterator never exceeds `batch_size` |
| `tests/test_private_data_ingestion.py`, `tests/test_gff3_retrieval.py` | private ingestion and GFF3 retrieval (fixtures; run here too for the container's Python) |
| `scripts/ci_api_smoke.py` | the REST API as deployed: version on `/` and in OpenAPI, `401` without the key, metadata with `LIMIT … OFFSET …` paging, the injection guard, the evidence filter and its `400`, sequences, genomes, GFF3, phage–host pairs (`requested`/`skipped`), host genomes, the `404`/`400` error codes, proteins and `/stats` once the indexes load, read-only `/query`, and the build stamp |

`ci_api_smoke.py` uses only the standard library and discovers identifiers from the API, so it runs
against any build:

```bash
PBI_API_KEY=... python3 scripts/ci_api_smoke.py --url http://localhost:8000 --expect-version 0.8.0
```

On a full build give it time: `--wait` (default 300 s) bounds the wait for the protein index, which
takes about 17 minutes there.

### Running the build-dependent tests locally

Against a CI-sized build in `./data`:

```bash
docker run --rm \
  -v $(pwd)/data:/data -v $(pwd)/private_data:/private-data -v $(pwd)/tests:/app/tests \
  -e DATA_PATH=/data/processed -e PBI_PRIVATE_DATA_DIR=/private-data -e PBI_CI_STRICT=1 \
  pbiscope-ci:latest \
  bash -c "pip install -e /app/. pytest && python -m pytest /app/tests/test_pbi_ci_smoke.py /app/tests/test_ci_data_contract.py -v"
```

Against the full build in the `pbi-data` volume, from the analysis container (no strict mode: a few
checks are sized for the CI subset and skip there):

```bash
docker compose run --rm --no-deps -v "$PWD":/repo:ro analysis bash -c \
  "pip install -q --target /tmp/pt pytest && cd /tmp && PYTHONPATH=/tmp/pt python -m pytest /repo/tests/test_ci_data_contract.py -v -p no:cacheprovider"
```

---

## CI subset configuration

| Setting | Production | CI |
|---------|-----------|-----|
| Phage metadata, FASTA and GFF3 sources | 26 | 2 (RefSeq, PhagesDB) + `test_private` |
| Metadata features | 9 | 9 (PhagesDB where an endpoint exists) |
| Host genome downloads | configurable | enabled (`metadata_only_mode: false`) |
| Host provenance | vendored snapshot | vendored snapshot |
| BLAST databases | built | not built (`blast.smk` is not included) |

The overrides live in `workflow/config/config.ci.yaml`. `workflow/Snakefile.ci` loads the default
config, applies them, and has **its own `include:` list** — a rule module added to `Snakefile` must be
added there too, or CI stops parsing.

The pipeline step downloads **current** upstream data, so a failure there can be an upstream outage
rather than a code change; the uploaded `pipeline-logs` artifact says which.

---

## Docker Buildx caching

Both images are built with Buildx and the GitHub Actions cache backend
(`cache-from/cache-to: type=gha`, scopes `pbiscope-pipeline` and `pbiscope-api`, `mode=max` so
intermediate layers are cached too). The pipeline image resolves conda environments, which takes
10–15 minutes cold; with a warm cache only the layers that copy changed code rebuild, in 1–3 minutes.
GitHub evicts cache entries unused for 7 days.

---

## See also

- [Code Structure](code-structure.md) — project layout and test overview
- [Benchmarking](benchmarking.md) — measuring a full build
