# API Reference

The API reports the same version as the `pbi` package (`GET /` or `/openapi.json`).

The PBI-Scope REST API provides a lightweight interface for querying the phage-host database without loading the full `pbi` package locally. It runs as a separate Docker service (`api`) and communicates with the same data volume as the analysis container.

## Quick Start

```bash
# Start the API
docker compose up api

# Test connection
curl http://localhost:8000/health
```

```python
from pbi import APIClient

client = APIClient("http://localhost:8000")

# Get database stats
stats = client.get_stats()
print(f"Phages: {stats['database']['phages']:,}")

# Query metadata
phages = client.get_phage_metadata(limit=10)
print(phages.head())

client.close()
```

## When to Use API vs Package

| Task | API (`APIClient`) | Package (`SequenceRetriever`) |
|------|-------------------|------------------------------|
| Quick metadata lookup | ✅ Recommended | ✅ Works |
| Filtered queries | ✅ Recommended | ✅ Works |
| Single sequence retrieval | ✅ Works | ✅ Works |
| GFF3 annotations | ✅ Works | ✅ Recommended |
| BLAST similarity search | ✅ Works | ✅ Recommended |
| Bulk downloads | ❌ Not supported | ✅ Recommended |
| ML dataset preparation | ❌ Not supported | ✅ Recommended |
| Host genome streaming | ❌ Not supported | ✅ Required |
| SQL exploration | ✅ Recommended | ✅ Works |
| Shared access (multiple users) | ✅ Recommended | ❌ Single instance |

**Recommendation**: Use the API for quick exploration and metadata lookups. Use the `pbi` package for bulk operations, ML workflows, and when you need full control over data access.

---

## Endpoints

### Health & Stats

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/health` | Health check; `sequences_ready`, `indexes_loaded` and `protein_index` say which sequence indexes are open |
| GET | `/stats` | Row counts (phages, proteins, hosts, associations) and indexed-sequence counts; `503` until the indexes are loaded |
| GET | `/tables` | List all tables and views |

!!! note "Startup"
    The API answers within seconds of starting. The phage index loads in the background — about 15
    seconds on a full build — and metadata, SQL, GFF3 and BLAST requests are served from the start.

    **The protein index is not loaded at startup at all**: it costs about 17 minutes and 43 GB of
    RAM, which no deployment should pay unless a protein sequence is actually wanted. The first
    request that needs it starts the load in the background and answers **`503` with a `Retry-After`
    header**, as does every request for it until the load finishes; the rest of the API keeps
    answering throughout. `/stats` no longer needs that index, so it answers without triggering it,
    reporting `fasta.protein_index` instead of a protein FASTA count.

    `/health` reports `sequences_ready`, the per-index `indexes_loaded`, and `protein_index` as
    `closed` / `loading` / `open`. ⚠️ `sequences_ready` covers only the indexes the server preloads,
    so it is `true` while `protein_index` is still `closed`; poll `protein_index` for that one.

    **A client has to expect that `503`.** `APIClient` does: it honours `Retry-After`, logs what it
    is waiting for on the first refusal, and retries for up to 20 minutes by default
    (`APIClient(..., retry_unavailable=0)` fails immediately instead, and any other number is a
    budget in seconds). Anything talking to the API directly needs the same loop, or its first
    protein sequence request will fail on every deployment.

### Metadata Queries

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/phage-metadata` | Phage metadata with optional WHERE clause |
| GET | `/host-metadata` | Host metadata with optional WHERE clause |
| GET | `/phage-host-metadata` | Combined phage-host metadata, with `Host_Evidence` / `Host_Method` |
| GET | `/phage-host-pairs` | Phage-host pairs with sequences, metadata and `Host_Evidence` / `Host_Method` |
| GET | `/protein-metadata` | Protein metadata |

Both phage-host endpoints accept `host_evidence` (repeatable) to keep only pairs with that upstream
host evidence — for example `?host_evidence=source_provided_unspecified&host_evidence=private_user_supplied`
excludes BLAST and DeepHost predictions. An unknown value, or a database built without host
provenance, is answered with `400` rather than an empty result. See
[Host Resolution](../database/host-resolution.md#host-evidence-provenance).

### Interactions, conditions and measurements

New in 0.10.0. These serve the private-data tables that record *what was done to the bacterium* and
*what was measured* — a phage–antibiotic synergy assay is a phage, a host, a compound at a
concentration, and an outcome, and before 0.10.0 an interaction was one free-text label on a pair
with nowhere to put either half.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/interactions` | Private interaction rows with their own labels and `Interaction_ID` |
| GET | `/interaction-conditions` | What was applied, with the compound's name, InChIKey and weight joined in |
| GET | `/interaction-measurements` | What was measured; summary rows and raw observations |
| GET | `/interaction-attributes` | Columns a dataset carried that PBI-Scope does not model |
| GET | `/compounds` | The compound dimension |

All five are keyed on `Interaction_ID` and compose: take an observation from `/interactions`, then
ask what was applied to it and what came out.

```bash
# Observations made under a perturbation. They are deliberately absent from
# phage_host_associations, so this is the only way to reach one.
curl -s -H "X-API-Key: $PBI_API_KEY" \
  "http://localhost:8000/interactions?has_condition=true&limit=5"

curl -s -H "X-API-Key: $PBI_API_KEY" \
  "http://localhost:8000/interaction-conditions?interaction_id=<id>"
curl -s -H "X-API-Key: $PBI_API_KEY" \
  "http://localhost:8000/interaction-measurements?interaction_id=<id>"

# What this build failed to resolve to a structure, and what it actually uses
curl -s -H "X-API-Key: $PBI_API_KEY" "http://localhost:8000/compounds?key_type=name"
curl -s -H "X-API-Key: $PBI_API_KEY" "http://localhost:8000/compounds?used_only=true"
```

Three things to know before relying on them:

!!! warning "A build made before 0.10.0 answers `400`, not an empty result"
    These tables do not exist on an older database, and a client cannot inspect the schema over
    HTTP — so an empty `200` would be indistinguishable from "nothing was recorded", which is the
    opposite of the truth. The `400` names the missing table and says to rebuild. This follows the
    same rule as `host_evidence` above.

    The `pbi` package behaves **differently on purpose**: `retriever.get_interaction_conditions()`
    returns an empty frame with its full column list, so a notebook runs against an older build
    without a `try`/`except`. Local code can check the schema; a remote client cannot.

- **`Metric`, `Call` and `Condition_Type` are open vocabularies** and are *not* validated. The
  metric vocabulary genuinely is open — FICI, Bliss, HSA, Loewe, ZIP — and plenty of published work
  reports no synergy metric at all. An unrecognised value therefore gives `200` with no rows, not
  `400`. `key_type` is the one closed vocabulary (`inchikey` or `name`), so an unknown value there
  *is* a `400`.
- **A `Call` means nothing without its thresholds**, so `Threshold_Synergy` and
  `Threshold_Antagonism` are returned beside it: published work does not agree on the FICI cutoffs.
- **`summary_only=true`** keeps the summary rows (`N`, `Dispersion`) and drops the raw
  per-observation rows behind them. Without it, averaging `Value` mixes a mean into the population
  it summarises.

See [Private Data Ingestion](../guides/private-data-ingestion.md#reading-conditions-measurements-and-compounds-back)
for the same five readers on a local build.

### Sequence Retrieval

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/phage/{id}/sequence` | Single phage DNA sequence |
| POST | `/phages` | Many phage sequences, as JSON records |
| POST | `/proteins` | Many protein sequences, as JSON records |
| POST | `/phages/fasta` | The same, as FASTA text |
| POST | `/proteins/fasta` | The same, as FASTA text |
| GET | `/phage/{id}/genome` | Phage genome (concat or list) |
| GET | `/host/{id}/genome` | Host genome with contig options |
| GET | `/host/{id}/genome-stats` | Host genome statistics |

The four batch endpoints take **either** a `query` that selects the identifier column **or** a list of
identifiers, plus an optional `limit` (a `query` that carries its own `LIMIT` is left alone):

```bash
curl -X POST http://localhost:8000/phages \
     -H 'Content-Type: application/json' \
     -d '{"query": "SELECT Phage_ID FROM fact_phages WHERE Source_DB = '"'"'RefSeq'"'"'", "limit": 10}'

curl -X POST http://localhost:8000/phages/fasta \
     -H 'Content-Type: application/json' \
     -d '{"phage_ids": ["NC_000866.4", "NC_001416.1"]}'
```

`APIClient.get_phage_sequences` / `get_protein_sequences` take the query form; for an identifier list,
post to the endpoint directly as above.

### GFF3 Annotations

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/phage/{id}/gff3` | Raw GFF3 annotations for a phage |
| GET | `/gff3/stats` | GFF3 index statistics |
| GET | `/gff3/sources` | List source databases in GFF3 index |

### BLAST Search

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/blast/search` | Search a sequence against a BLAST database (synchronous; blocks until done) |
| POST | `/blast/jobs` | Queue a BLAST search and return a `job_id` (202) for polling (n8n-friendly) |
| GET | `/blast/jobs/{job_id}` | Poll a BLAST job: `queued` \| `running` \| `done` \| `failed` |
| GET | `/blast/jobs` | List active BLAST jobs |
| GET | `/blast/databases` | List BLAST databases and their build status |
| GET | `/blast/status` | BLAST installation and database status |

Available databases: `phages`, `proteins`, `hosts`, `private`, `combined`. Available programs: `blastn`, `blastp`, `blastx`, `tblastn`, `tblastx` (database auto-selected when omitted). Searches return tabular hits as JSON records.

Long searches should use `/blast/jobs` (async) rather than `/blast/search` (sync, 30-minute default timeout) so the caller is not blocked for the full search duration.

### Private data over the API

Private **metadata** are in the database, so private rows answer through `/query` and the metadata
endpoints like any other. Private **sequences** are served too, since 0.8.1: the `api` service mounts
`./private_data:/private-data:ro` and sets `PBI_PRIVATE_DATA_DIR`, and the API reads
`private_phage_mapping.json` from there, so `GET /phage/<private id>/sequence` answers with the
sequence. Private host genomes resolve through the same mount.

Until 0.8.1 the service mounted only the data volume, so a private phage answered on the metadata
endpoints and `404`ed on its sequence — present in the database, absent over HTTP. Private sequences
are still never merged into the public FASTA files; they are read from the private data directory
itself, by both the analysis container and the API.

**This widens what the API exposes, so it is worth a deliberate decision.** The API is the shared
surface: anything mounted here is reachable by every client that holds the API key. To keep private
sequences off it, remove those two lines from the `api` service in `docker-compose.yml`:

```yaml
    volumes:
      - ./private_data:/private-data:ro     # remove to withhold private sequences
    environment:
      - PBI_PRIVATE_DATA_DIR=/private-data  # remove as well
```

The API then logs that no private mapping was found and falls back to the previous behaviour; private
metadata keep answering, because they are in the database. The BLAST `private` database is built from
the same data but lives in the data volume, so searching it over HTTP works either way.

### SQL Queries

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/query` | Read-only SQL (`SELECT`, `WITH`, `SHOW`, `DESCRIBE`, or `EXPLAIN`) |

---

## Common Workflows

### Explore phages by source

```python
from pbi import APIClient

client = APIClient("http://localhost:8000")

# Get phages from RefSeq
phages = client.get_phage_metadata(
    where_clause="Source_DB = 'RefSeq'",
    limit=100
)
print(f"Found {len(phages)} RefSeq phages")

# Get phages longer than 50kb
large_phages = client.get_phage_metadata(
    where_clause="Length > 50000",
    limit=50
)
print(f"Found {len(large_phages)} large phages")
```

### Get host genome for a phage

```python
# First get phage metadata
phages = client.get_phage_metadata(limit=1)
phage_id = phages['Phage_ID'].iloc[0]

# Then get host associations
pairs = client.get_phage_host_metadata(
    where_clause=f"Phage_ID = '{phage_id}'"
)
print(pairs[['Host_Species', 'Host_Assembly_Level']])
```

### SQL exploration

```python
# Source database distribution
source_dist = client.query("""
    SELECT
        Source_DB,
        COUNT(*) AS phage_count,
        ROUND(AVG(Length), 0) AS avg_length
    FROM fact_phages
    GROUP BY Source_DB
    ORDER BY phage_count DESC
""")
print(source_dist)
```

### Get phage sequence

```python
# Get a single phage sequence
seq = client.get_phage_sequence("NC_001330.1")
print(f"Sequence length: {len(seq):,} bp")

# Get genome (concatenated contigs)
genome = client.get_phage_genome("NC_001330.1", mode="concat")
print(f"Genome length: {len(genome):,} bp")
```

### BLAST search

```python
# Check which BLAST databases are built
print(client.blast_status())
print(client.list_blast_databases())

# Search a DNA sequence against the phage database
hits = client.blast_search(
    sequence="ATGCGTTTACG...",
    program="blastn",
    db="phages",
    max_hits=10,
)
print(hits.head())
```

---

## Usage Examples

### cURL

```bash
# Health check
curl http://localhost:8000/health

# Database stats
curl http://localhost:8000/stats

# Get phage metadata (limited)
curl "http://localhost:8000/phage-metadata?limit=10"

# Filtered phage metadata
curl "http://localhost:8000/phage-metadata?where=Source_DB%20%3D%20%27RefSeq%27&limit=50"

# Single phage sequence
curl http://localhost:8000/phage/NC_001330.1/sequence

# Phage genome (concatenated)
curl "http://localhost:8000/phage/NC_001330.1/genome?mode=concat"

# Host genome stats
curl http://localhost:8000/host/GCF_000005845/genome-stats

# GFF3 annotations
curl http://localhost:8000/phage/NC_001330.1/gff3

# GFF3 stats
curl http://localhost:8000/gff3/stats

# BLAST databases and status
curl http://localhost:8000/blast/databases
curl http://localhost:8000/blast/status

# BLAST search
curl -X POST http://localhost:8000/blast/search \
  -H "Content-Type: application/json" \
  -d '{"sequence": "ATGCGTTTACG...", "program": "blastn", "db": "phages", "max_hits": 10}'

# Async BLAST job (n8n-friendly): queue, then poll
curl -X POST http://localhost:8000/blast/jobs \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-PBI_API_KEY>" \
  -d '{"sequence": "ATGCGTTTACG...", "program": "blastn", "db": "phages", "max_hits": 10}'
# → 202 {"job_id": "<uuid>", "status": "queued"}

curl -H "X-API-Key: <your-PBI_API_KEY>" \
  "http://localhost:8000/blast/jobs/<job_id>"
# → {"job_id": "...", "status": "done", "hits": 3, "results": [...]}

# SQL query
curl -X POST http://localhost:8000/query \
  -H "Content-Type: application/json" \
  -d '{"query": "SELECT Source_DB, COUNT(*) FROM fact_phages GROUP BY Source_DB"}'
```

### Python (APIClient)

```python
from pbi import APIClient

client = APIClient("http://localhost:8000")

# Health and stats
client.health()
client.get_stats()

# Metadata queries
phages = client.get_phage_metadata(where_clause="Source_DB = 'RefSeq'", limit=50)
hosts = client.get_host_metadata(limit=100)
pairs = client.get_phage_host_metadata(limit=100)

# Sequence retrieval
seq = client.get_phage_sequence("NC_001330.1")
genome = client.get_phage_genome("NC_001330.1", mode="concat")
host_genome = client.get_host_genome("GCF_000005845", mode="concat")

# GFF3 annotations
gff3 = client.get_phage_gff3("NC_001330.1")
print(gff3[:500])  # First 500 chars

# BLAST search
print(client.blast_status())
hits = client.blast_search("ATGCGTTTACG...", program="blastn", db="phages")
print(hits.head())

# SQL query
df = client.query("SELECT Source_DB, COUNT(*) as cnt FROM fact_phages GROUP BY Source_DB")

client.close()
```

---

## Query Parameters

### Metadata Endpoints

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `where` | string | — | SQL WHERE conditions, optionally followed by `ORDER BY … LIMIT … OFFSET …` (validated for safety) |
| `limit` | int | 1000 | Maximum rows returned (1–100,000). It replaces a `LIMIT` written in `where` but keeps its `OFFSET`; when omitted, a `LIMIT` in `where` applies instead of the default |
| `host_evidence` | string, repeatable | — | Phage–host endpoints only: keep pairs with these evidence values |

**Paging.** Put the offset in `where` and the page size in `limit`:
`where=Source_DB = 'RefSeq' LIMIT 500 OFFSET 1000` (adding `limit=500` changes nothing). Since 0.9.0 the
rows come back in a deterministic order by default, so pages are disjoint without your having to
supply one; add your own `ORDER BY …` in `where` when you want a particular order rather than merely
a stable one.

!!! warning "Before 0.9.0 a `limit` returned an arbitrary subset"

    No default order meant no guaranteed row order, and DuckDB genuinely varied it between
    connections — the same unordered `LIMIT 4` returned three *different sets of records* in three
    runs. Pages could overlap or skip rows, and the same request could answer differently each time.
    If you have stored results from an earlier version, do not assume a repeat of the request
    reproduces them.

### `/phage-host-pairs`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `host_contig_mode` | string | `concat` | `concat` (all contigs joined) or `first`; anything else is `400` |
| `phage_contig_mode` | string | `first` | `first` or `concat` |

The response carries `rows` (pairs returned), `requested` (pairs the query selected) and `skipped`
(pairs left out because a sequence was missing). When paging, stop when `requested` is below the
page size — a page can be short only because pairs were skipped.
`APIClient.get_phage_host_pairs_iterator(batch_size=…)` does this for you, one request per batch.

### Genome Endpoints

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `mode` | string | `concat` | `concat` (single string), `first` (first contig), `list` (array), `dict` (contig→seq) |
| `gap` | int | 0 | Number of `N` characters between contigs in `concat` mode |
| `order` | string | `length_desc` | Contig order: `length_desc` (longest first, deterministic) or `file` (as stored) |

An unknown identifier answers `404`, an invalid `mode` or `order` `400`, and a build without host
genomes answers `503` on the host endpoints.

---

## Security

- SQL query requests are read-only (`SELECT`, `WITH`, `SHOW`, `DESCRIBE`, or `EXPLAIN`)
- WHERE clauses are validated against injection patterns
- The API runs inside the Docker network; expose only if needed

## Authentication

When the `PBI_API_KEY` environment variable is set on the `api` service, all routes **except** `/`, `/health`, `/docs`, `/redoc`, `/openapi.json`, and `/favicon.ico` require the `X-API-Key` header:

```bash
curl -X POST http://localhost:8000/blast/jobs \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-PBI_API_KEY>" \
  -d '{"sequence": "ACGT", "program": "blastn"}'
```

Requests without a valid key receive `401 {"detail": "Missing or invalid API key"}`.

The OpenAPI spec (`/openapi.json`) exposes an `ApiKeyHeader` security scheme, so the `/docs` UI and n8n spec import recognize the header. Generate a key with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

and set it in `.env` as `PBI_API_KEY`.

---

## Remote Access

You can query the API from your laptop while PBI-Scope runs on a remote server. All data stays on the server — only lightweight queries and results travel over the network.

### SSH Tunnel (Recommended)

The simplest and safest approach. No changes to docker-compose.yml required.

**1. Start the API on the server:**

```bash
ssh user@your-server
cd /path/to/PBI-Scope
docker compose up -d api
```

**2. Create an SSH tunnel from your laptop:**

```bash
ssh -L 8000:localhost:8000 user@your-server
```

!!! important "Port forwarding"
    The local port (8000) must match the API container port (8000).
    If you changed the API port in docker-compose.yml, update the tunnel accordingly:
    ```bash
    ssh -L 8000:localhost:<your-api-port> user@your-server
    ```

!!! tip "Quick test"
    Verify the tunnel works by querying the API stats from your laptop:
    ```bash
    python -c "from pbi import APIClient; c = APIClient('http://localhost:8000'); print(c.get_stats()); c.close()"
    ```
    You should see a dictionary with database statistics (phages, proteins, hosts, etc.).

**3. Use it from your laptop:**

```python
from pbi import APIClient

client = APIClient("http://localhost:8000")
stats = client.get_stats()
print(f"Phages: {stats['database']['phages']:,}")
client.close()
```

The tunnel encrypts all traffic. Safe even without API authentication.

### Install `pbi` Locally

The `APIClient` only needs `requests` and `pandas`. Install the package on your laptop:

```bash
git clone https://github.com/ThibaultSchowing/PBI-Scope.git
cd PBI-Scope
pip install -e .
```

!!! warning "Python 3.12+ or conda: 'externally-managed-environment' error"
    If you see this error, you have two options:

    **Option A:** Use the `--break-system-packages` flag (safe in conda environments):
    ```bash
    pip install -e . --break-system-packages
    ```

    **Option B:** Use Python 3.11 (avoids the restriction entirely):
    ```bash
    conda create -n pbi_env python=3.11 -y
    conda activate pbi_env
    pip install -e .
    ```

You do not need `duckdb`, `pyfaidx`, or the data volume on your laptop. Those are only required for direct database access.

### Use from a Notebook

After setting up the SSH tunnel, use the API in any notebook on your laptop:

```python
from pbi import APIClient
import pandas as pd

client = APIClient("http://localhost:8000")

# Metadata queries
phages = client.get_phage_metadata(where_clause="Source_DB = 'RefSeq'", limit=100)
hosts = client.get_host_metadata(limit=50)

# SQL exploration
result = client.query("""
    SELECT Source_DB, COUNT(*) as cnt
    FROM fact_phages
    GROUP BY Source_DB
    ORDER BY cnt DESC
""")
print(result)

# Single sequence retrieval
seq = client.get_phage_sequence("NC_001330.1")
print(f"Sequence length: {len(seq):,} bp")

client.close()
```

### What You Need

| Component | Where | Required |
|-----------|-------|----------|
| API running | Server | Yes |
| SSH tunnel | Laptop → Server | Yes (unless using reverse proxy) |
| `pbi` package | Laptop | Yes (`pip install -e .`) |
| Database + FASTA | Server only | No (accessed via API) |

### Reverse Proxy (Optional, Advanced)

For team access or permanent setups, a reverse proxy exposes the API via HTTPS. This requires additional configuration and a security warning.

!!! warning "Security"
    The API has **no built-in authentication**. Exposing it directly to the internet allows anyone to query your database. Always add authentication (basic auth, VPN, or firewall rules) before exposing the API.

**Caddy example** (simplest):

```yaml
# Add to docker-compose.yml
caddy:
  image: caddy:2-alpine
  ports:
    - "443:443"
    - "80:80"
  volumes:
    - ./Caddyfile:/etc/caddy/Caddyfile
    - caddy_data:/data
  networks:
    - pbi-network
```

```caddyfile
# Caddyfile
api.yourserver.com {
    reverse_proxy pbi-api:8000
}
```

See the [Caddy documentation](https://caddyserver.com/docs/) for TLS configuration and authentication options.

### Troubleshooting

| Problem | Cause | Solution |
|---------|-------|----------|
| `Connection refused` | API not running or tunnel not active | Check `docker compose ps` on server; verify tunnel is running |
| `Connection timed out` | Firewall blocking port | Open port 8000 on server firewall, or use SSH tunnel |
| `ModuleNotFoundError: pbi` | Package not installed locally | Run `pip install -e .` from the cloned repo |
| `HTTPError 404` | Endpoint doesn't exist | Check API docs; ensure you're using the right URL path |
| `HTTPError 500` | Server-side error | Check API logs: `docker compose logs api` |

---

## See Also

- [Installation Guide](../guides/installation.md) — Docker setup
- [PBI-Scope Python Package](../guides/pbi-package.md) — Full Python API
- [Analysis Container Guide](../guides/analysis-guide.md) — Notebooks and IDE workflow
- [BLAST notebook](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/09_blast_search.ipynb) — End-to-end similarity search walkthrough
