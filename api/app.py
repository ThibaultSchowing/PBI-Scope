"""
FastAPI application for PBI database queries.

Provides metadata exploration, sequence retrieval, and genome access
via a shared SequenceRetriever instance.
"""

import asyncio
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Optional, List, Dict, Any
from contextlib import asynccontextmanager
import numpy as np

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import PlainTextResponse, JSONResponse
from pydantic import BaseModel, Field
import duckdb

from pbi import __version__ as PBI_VERSION
from pbi.sequence_retrieval import SequenceRetriever
from pbi.gff3_retrieval import GFF3Retriever
from pbi.blast_search import BlastSearcher

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger('api.app')

# Global retriever instance
retriever: Optional[SequenceRetriever] = None
gff3_retriever: Optional[GFF3Retriever] = None
blast_searcher: Optional[BlastSearcher] = None

# ── Auth ─────────────────────────────────────────────────────────────────────

# API key (optional). When PBI_API_KEY is set, all non-exempt routes require
# the X-API-Key header. n8n runs inside the same compose network and sends the
# key via the HTTP Request node header. Enforced by the api_key_auth middleware
# below (not by a route dependency).

# Paths that do not require authentication (health checks, Swagger UI, OpenAPI
# spec import). Kept open so Docker HEALTHCHECK and n8n spec import work without
# a key; n8n workflows call authenticated endpoints with the header instead.
_AUTH_EXEMPT_PATHS = {"/", "/health", "/docs", "/redoc", "/openapi.json", "/favicon.ico"}

# ── Async BLAST jobs ─────────────────────────────────────────────────────────

# In-memory job store (single uvicorn worker in Dockerfile.api). Suitable for
# n8n polling workflows; jobs are TTL-evicted on access.
_BLAST_JOBS: Dict[str, dict] = {}
_BLAST_JOB_TTL_SECONDS = 3600


def _evict_expired_blast_jobs() -> None:
    now = time.time()
    expired = [
        jid for jid, job in _BLAST_JOBS.items()
        if now - job.get("created_at", 0) > _BLAST_JOB_TTL_SECONDS
    ]
    for jid in expired:
        _BLAST_JOBS.pop(jid, None)


# ── Helpers ──────────────────────────────────────────────────────────────────

# Only allow SELECT statements to reduce SQL injection risk
_SAFE_QUERY_RE = re.compile(r'^\s*(SELECT|WITH|SHOW|DESCRIBE|EXPLAIN)\b', re.IGNORECASE)


DEFAULT_ROW_LIMIT = 1000
MAX_ROW_LIMIT = 100000
LIMIT_QUERY_DESCRIPTION = (
    f"Maximum rows (1-{MAX_ROW_LIMIT:,}). Overrides a LIMIT written in 'where' but keeps its "
    f"OFFSET. Omitted: the LIMIT in 'where' if there is one, else {DEFAULT_ROW_LIMIT}."
)


def _effective_limit(where: Optional[str], limit: Optional[int]) -> Optional[int]:
    """Row limit to pass to the retriever.

    An explicit ``limit`` wins. Without one, a ``LIMIT`` the caller wrote in
    ``where`` is honoured (``None`` lets the retriever keep it, with its
    ``OFFSET``); the server default applies only when neither is given. Before,
    the default always overrode the clause, so ``where=… LIMIT 3`` returned
    1000 rows.
    """
    if limit is not None:
        return limit
    match = re.search(r"\bLIMIT\s+(\d+)", where or "", re.IGNORECASE)
    if match:
        if int(match.group(1)) > MAX_ROW_LIMIT:
            raise HTTPException(status_code=400, detail=f"LIMIT may not exceed {MAX_ROW_LIMIT:,}")
        return None
    return DEFAULT_ROW_LIMIT


def _validate_where_clause(clause: Optional[str]) -> Optional[str]:
    """Validate a WHERE clause fragment for safety."""
    if clause is None:
        return None
    clause = clause.strip()
    if not clause:
        return None
    # Block common injection patterns
    upper = clause.upper()
    
    # Check for non-word character patterns (substring match)
    non_word_forbidden = [';', '--', '/*', '*/']
    for pattern in non_word_forbidden:
        if pattern in upper:
            raise HTTPException(status_code=400, detail=f"Forbidden pattern in clause: {pattern}")
    
    # Check for SQL keywords (word boundary match)
    keyword_forbidden = ['EXEC', 'EXECUTE', 'DROP', 'DELETE',
                         'INSERT', 'UPDATE', 'ALTER', 'CREATE', 'TRUNCATE']
    for keyword in keyword_forbidden:
        if re.search(r'\b' + keyword + r'\b', upper):
            raise HTTPException(status_code=400, detail=f"Forbidden keyword in clause: {keyword}")
    return clause


def _df_to_records(df):
    """Convert a DataFrame to JSON-safe list of dicts."""
    df = df.replace([np.inf, -np.inf], None)
    df = df.replace({np.nan: None})
    return df.to_dict(orient='records')


def _ids_query(table: str, column: str, ids: List[str]) -> str:
    """Build ``SELECT <column> FROM <table> WHERE <column> IN (...)`` for an id list.

    The sequence methods execute the query they are given without parameters,
    so a ``?`` placeholder could never be bound: the id-list branches used to
    fail with "Values were not provided for the following prepared statement
    parameters". Identifiers are inlined as escaped literals instead.
    """
    literals = ', '.join("'" + str(value).replace("'", "''") + "'" for value in ids)
    return f"SELECT {column} FROM {table} WHERE {column} IN ({literals})"


def _to_fasta(df, id_column: str) -> str:
    """Render a sequence DataFrame as FASTA text."""
    if df.empty:
        return ""
    sequence_column = 'Sequence' if 'Sequence' in df.columns else df.columns[-1]
    return "\n".join(
        f">{row[id_column]}\n{row[sequence_column]}" for _, row in df.iterrows()
    )


def _require_index(*kinds: str) -> None:
    """Answer 503 unless every index this endpoint needs is already open.

    The endpoints are ``async`` and the retriever is blocking, so a request that
    touched an index still being read would hold the event loop — every other
    request, ``/health`` included, would hang until the load finished (about 17
    minutes for the protein index on a full build). Refusing early with
    ``Retry-After`` keeps the rest of the API answering.

    The protein index is not preloaded, so for it this is also the trigger: the
    first request that needs it starts a background load and is refused, and
    later requests are refused until the load finishes. It must therefore be
    checked against what is actually open, not against ``is_ready()``, which
    only covers the background phage load.
    """
    if retriever is None:
        return
    status = retriever.index_status()
    pending = []
    for kind in kinds:
        if status.get(kind, True):
            continue
        if kind == "protein":
            # Never preloaded. Start the load (non-blocking) and refuse until done.
            retriever.request_protein_index()
            pending.append(kind)
        elif not retriever.is_ready():
            # A background load of this index is in flight; touching it now would
            # block the event loop until it finishes.
            pending.append(kind)
        # Otherwise nothing is loading it, so the property opens it on demand —
        # which is the documented behaviour when the retriever was built without
        # preloading, and cheap enough for the phage index.
    if not pending:
        return
    raise HTTPException(
        status_code=503,
        detail=f"The {' and '.join(pending)} sequence index is still loading; "
               "retry later (GET /health reports progress). The protein index "
               "takes about 17 minutes to open on a full build.",
        headers={"Retry-After": "60"},
    )


def _require_query_or_ids(query, ids, field: str) -> None:
    """Reject a request that names nothing to fetch, before any index is touched.

    This has to run before :func:`_require_index`, or a request that was never
    valid is what starts the protein index loading — about 17 minutes and 43 GB
    on a full build, spent on a 400.
    """
    if not query and not ids:
        raise HTTPException(
            status_code=400, detail=f"Either 'query' or '{field}' must be provided"
        )


def get_data_paths():
    """Get paths to database and FASTA files from environment or defaults."""
    base_path = Path(os.getenv('DATA_PATH', 'data/processed'))
    # Private sequences live outside the data volume, under the private-data
    # mount. Always resolved through PBI_PRIVATE_DATA_DIR, never hardcoded.
    private_path = Path(os.getenv('PBI_PRIVATE_DATA_DIR', 'private_data'))

    return {
        'private_phage_mapping': str(private_path / 'private_phage_mapping.json'),
        'database': str(base_path / 'databases' / 'phage_database_optimized.duckdb'),
        'phage_fasta': str(base_path / 'sequences' / 'all_phages.fasta'),
        'protein_fasta': str(base_path / 'sequences' / 'all_proteins.fasta'),
        'host_mapping': str(base_path / 'sequences' / 'host_fasta_mapping.json'),
        'host_fasta': str(base_path / 'sequences' / 'all_hosts.fasta'),
        'blast_db': str(base_path / 'blast_db'),
        'gff3_dir': str(base_path / 'gff3'),
        'gff3_index': str(base_path / 'gff3' / 'gff3_index.json'),
    }


# ── Lifespan ─────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifespan context manager for startup and shutdown."""
    global retriever, gff3_retriever, blast_searcher

    try:
        paths = get_data_paths()
        logger.info(f"Connecting to database: {paths['database']}")
        logger.info(f"Phage FASTA: {paths['phage_fasta']}")
        logger.info(f"Protein FASTA: {paths['protein_fasta']}")

        # Check required files — if missing, start in degraded mode
        missing = [
            name for name in ['database', 'phage_fasta', 'protein_fasta']
            if not Path(paths[name]).exists()
        ]
        if missing:
            logger.warning(
                "Missing data files: %s. API running in degraded mode "
                "(metadata/sequence endpoints unavailable).",
                ", ".join(missing),
            )
        else:
            # Optional host files
            host_mapping = paths.get('host_mapping')
            host_fasta = paths.get('host_fasta')
            if host_mapping and Path(host_mapping).exists():
                logger.info(f"Host mapping: {host_mapping}")
            if host_fasta and Path(host_fasta).exists():
                logger.info(f"Host FASTA: {host_fasta}")

            private_mapping = paths.get('private_phage_mapping')
            if private_mapping and Path(private_mapping).exists():
                logger.info(f"Private phage mapping: {private_mapping}")
            else:
                logger.info(
                    "No private phage mapping at %s; private sequences will not be "
                    "served (mount ./private_data into this container to serve them)",
                    private_mapping,
                )
                private_mapping = None

            retriever = SequenceRetriever(
                paths['database'],
                paths['phage_fasta'],
                paths['protein_fasta'],
                host_fasta_path=host_fasta if host_fasta and Path(host_fasta).exists() else None,
                host_mapping_path=host_mapping if host_mapping and Path(host_mapping).exists() else None,
                private_phage_mapping_path=private_mapping,
            )
            logger.info("Successfully connected to database")

            # Log row counts only. retriever.get_stats() would also count the FASTA
            # indexes, which blocks startup until the protein index has loaded
            # (~17 min and ~43 GB on a full build); the indexes keep loading in the
            # background and /health reports when they are ready.
            phage_rows = retriever.conn.execute("SELECT COUNT(*) FROM fact_phages").fetchone()[0]
            logger.info(f"Database connected: {phage_rows:,} phage records")

        # Initialize GFF3 retriever (optional)
        gff3_index = paths.get('gff3_index')
        gff3_dir = paths.get('gff3_dir')
        if gff3_index and Path(gff3_index).exists():
            gff3_retriever = GFF3Retriever(gff3_dir, gff3_index)
            gff3_stats = gff3_retriever.stats()
            logger.info(f"GFF3 index loaded: {gff3_stats['total_phages']:,} phages")
        else:
            logger.warning("GFF3 index not found, GFF3 endpoints will be unavailable")

        # Initialize BLAST searcher (optional)
        blast_db_dir = Path(paths['blast_db'])
        if blast_db_dir.exists():
            try:
                blast_searcher = BlastSearcher(blast_db_dir)
                blast_dbs = blast_searcher.list_databases()
                ready = sum(1 for d in blast_dbs.values() if d["exists"])
                logger.info(f"BLAST databases initialized: {ready}/{len(blast_dbs)} ready")
            except Exception as e:
                logger.warning(f"BLAST initialization failed: {e}")
                blast_searcher = None
        else:
            logger.warning("BLAST database directory not found, BLAST endpoints will be unavailable")

    except Exception as e:
        logger.error(f"Startup error (non-blocking): {e}")

    yield

    if retriever:
        retriever.close()
        logger.info("Database connection closed")


# ── App ──────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="PBI Database API",
    description="API for querying the Phage Bacteria Interactions database",
    version=PBI_VERSION,  # one version for package and API; never hard-code it
    lifespan=lifespan
)


@app.middleware("http")
async def api_key_auth(request: Request, call_next):
    """Require X-API-Key on non-exempt routes when PBI_API_KEY is set."""
    path = request.url.path
    if path in _AUTH_EXEMPT_PATHS or path.startswith("/docs/") or path == "/openapi.json":
        return await call_next(request)
    api_key = os.getenv("PBI_API_KEY")
    if api_key:
        provided = request.headers.get("X-API-Key")
        if not provided or provided != api_key:
            return JSONResponse(status_code=401, content={"detail": "Missing or invalid API key"})
    return await call_next(request)


def custom_openapi():
    """Expose an ApiKeyHeader security scheme so /docs and n8n spec import work."""
    if app.openapi_schema:
        return app.openapi_schema
    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    openapi_schema.setdefault("components", {}).setdefault("securitySchemes", {})[
        "ApiKeyHeader"
    ] = {"type": "apiKey", "in": "header", "name": "X-API-Key"}
    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi


# ── Request models ───────────────────────────────────────────────────────────

class QueryRequest(BaseModel):
    query: str
    limit: Optional[int] = 1000


class PhageSequenceRequest(BaseModel):
    query: Optional[str] = None
    phage_ids: Optional[List[str]] = None
    limit: Optional[int] = 1000


class ProteinSequenceRequest(BaseModel):
    query: Optional[str] = None
    protein_ids: Optional[List[str]] = None
    limit: Optional[int] = 1000


class BlastSearchRequest(BaseModel):
    sequence: str
    program: str = "blastn"
    db: Optional[str] = None
    max_hits: int = Field(default=10, ge=1, le=100, description="Max hits to return (1-100)")
    evalue: float = 1e-5
    timeout: int = Field(default=1800, ge=1, le=86400, description="BLAST timeout in seconds (default 1800 = 30 min)")
    num_threads: int = Field(default=1, ge=1, le=16, description="Number of BLAST threads (default 1)")


class BlastJobCreateResponse(BaseModel):
    job_id: str
    status: str = "queued"


class BlastJobResponse(BaseModel):
    job_id: str
    status: str
    created_at: float
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    program: Optional[str] = None
    db: Optional[str] = None
    hits: Optional[int] = None
    results: Optional[List[dict]] = None
    error: Optional[str] = None


class BlastJobListResponse(BaseModel):
    jobs: List[dict]


# ── Utility endpoints ────────────────────────────────────────────────────────

@app.get("/")
async def root():
    """Root endpoint with API information."""
    return {
        "name": "PBI Database API",
        "version": PBI_VERSION,
        "status": "running",
        "endpoints": {
            "health": "/health",
            "stats": "/stats",
            "tables": "/tables",
            "query": "/query (POST)",
            # Metadata
            "phage_metadata": "/phage-metadata",
            "host_metadata": "/host-metadata",
            "phage_host_metadata": "/phage-host-metadata",
            "phage_host_pairs": "/phage-host-pairs",
            "protein_metadata": "/protein-metadata",
            # Interactions, conditions and measurements (0.10.0). A build made
            # before 0.10.0 answers 400 on these rather than an empty 200.
            "interactions": "/interactions",
            "interaction_conditions": "/interaction-conditions",
            "interaction_measurements": "/interaction-measurements",
            "interaction_attributes": "/interaction-attributes",
            "compounds": "/compounds",
            # Sequences
            "phages": "/phages (POST)",
            "proteins": "/proteins (POST)",
            "phages_fasta": "/phages/fasta (POST)",
            "proteins_fasta": "/proteins/fasta (POST)",
            "phage_sequence": "/phage/{phage_id}/sequence",
             # Genomes
             "phage_genome": "/phage/{phage_id}/genome",
             "host_genome": "/host/{host_id}/genome",
             "host_genome_stats": "/host/{host_id}/genome-stats",
             # GFF3
             "phage_gff3": "/phage/{phage_id}/gff3",
             "gff3_stats": "/gff3/stats",
             "gff3_sources": "/gff3/sources",
             # BLAST
             "blast_search": "/blast/search (POST)",
             "blast_databases": "/blast/databases",
             "blast_status": "/blast/status",
        }
    }


@app.get("/health")
async def health_check():
    """Health check endpoint.

    Returns 200 in both healthy and degraded modes.  Clients should check
    ``database_connected`` to determine if metadata/sequence endpoints are
    available.
    """
    return {
        "status": "healthy" if retriever is not None else "degraded",
        "database_connected": retriever is not None,
        # The phage index loads in the background after startup; the protein one
        # opens only when a protein sequence is first requested, because it costs
        # about 43 GB and 17 minutes on a full build. Until an index is open, the
        # requests that need it answer 503 with Retry-After.
        "sequences_ready": bool(retriever is not None and retriever.is_ready()),
        "indexes_loaded": retriever.index_status() if retriever is not None else {},
        "protein_index": retriever.protein_index_state() if retriever is not None else "closed",
        "blast_available": blast_searcher is not None,
    }


@app.get("/stats")
async def get_statistics():
    """Get database statistics."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    # get_stats() no longer counts the protein index, so asking for statistics
    # must not be what opens 43 GB of it.
    _require_index("phage")
    try:
        return retriever.get_stats()
    except Exception as e:
        logger.error(f"Error getting statistics: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/tables")
async def list_tables():
    """List all tables and views in the database."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    try:
        tables_result = retriever.conn.execute("SHOW TABLES").fetchdf()
        tables = tables_result['name'].tolist() if 'name' in tables_result.columns else []

        views_result = retriever.conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_type = 'VIEW'"
        ).fetchdf()
        views = views_result['table_name'].tolist() if 'table_name' in views_result.columns else []

        table_names = [t for t in tables if t not in views]

        return {
            "success": True,
            "rows": len(tables),
            "tables": len(table_names),
            "views": len(views),
            "data": [{"name": name, "type": "view" if name in views else "table"} for name in tables]
        }
    except Exception as e:
        logger.error(f"Error listing tables: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/query")
async def execute_query(request: QueryRequest):
    """Execute a read-only SQL query against the database."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")

    # Enforce SELECT-only
    if not _SAFE_QUERY_RE.match(request.query):
        raise HTTPException(status_code=400, detail="Only SELECT queries are allowed")

    try:
        result = retriever.conn.execute(request.query).fetchdf()
        if request.limit:
            result = result.head(request.limit)
        return {
            "success": True,
            "rows": len(result),
            "data": _df_to_records(result)
        }
    except Exception as e:
        logger.error(f"Query error: {e}")
        raise HTTPException(status_code=400, detail=f"Query error: {str(e)}")


# ── Metadata endpoints ───────────────────────────────────────────────────────

@app.get("/phage-metadata")
async def get_phage_metadata(
    where: Optional[str] = Query(None, description="SQL WHERE clause fragment (without WHERE keyword)"),
    limit: Optional[int] = Query(None, ge=1, le=MAX_ROW_LIMIT, description=LIMIT_QUERY_DESCRIPTION)
):
    """Get phage metadata from fact_phages with optional filtering."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    where = _validate_where_clause(where)
    limit = _effective_limit(where, limit)
    try:
        df = retriever.get_phage_metadata(where_clause=where, limit=limit)
        return {"success": True, "rows": len(df), "data": _df_to_records(df)}
    except Exception as e:
        logger.error(f"Error getting phage metadata: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/host-metadata")
async def get_host_metadata(
    where: Optional[str] = Query(None, description="SQL WHERE clause fragment (without WHERE keyword)"),
    limit: Optional[int] = Query(None, ge=1, le=MAX_ROW_LIMIT, description=LIMIT_QUERY_DESCRIPTION)
):
    """Get host metadata from dim_hosts with optional filtering."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    where = _validate_where_clause(where)
    limit = _effective_limit(where, limit)
    try:
        df = retriever.get_host_metadata(where_clause=where, limit=limit)
        return {"success": True, "rows": len(df), "data": _df_to_records(df)}
    except ValueError as e:
        # Host data table doesn't exist - return informative error
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting host metadata: {e}")
        raise HTTPException(status_code=500, detail=str(e))



HOST_EVIDENCE_QUERY_DESCRIPTION = (
    "Keep only pairs whose upstream host evidence is one of these values "
    "(repeat the parameter for several): predicted, source_provided_unspecified, "
    "missing, private_user_supplied. There is no 'experimental' category. "
    "Omit to keep every pair. Requires a database built with host provenance."
)


def _check_host_evidence(host_evidence: Optional[List[str]]) -> Optional[List[str]]:
    """Validate a host_evidence filter up front, as a 400 rather than a 404.

    An unknown value or a database without provenance is a client error with a
    clear remedy; letting it surface from the query would report it as
    'not found', which reads like an empty result.
    """
    if not host_evidence:
        return None
    from pbi.query_utils import host_evidence_condition, require_host_provenance
    try:
        host_evidence_condition(host_evidence)
        require_host_provenance(retriever.conn, "The host_evidence parameter")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return host_evidence


@app.get("/phage-host-metadata")
async def get_phage_host_metadata(
    where: Optional[str] = Query(None, description="SQL WHERE clause fragment (without WHERE keyword)"),
    limit: Optional[int] = Query(None, ge=1, le=MAX_ROW_LIMIT, description=LIMIT_QUERY_DESCRIPTION),
    host_evidence: Optional[List[str]] = Query(None, description=HOST_EVIDENCE_QUERY_DESCRIPTION),
):
    """Get combined phage-host metadata with optional filtering."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    where = _validate_where_clause(where)
    limit = _effective_limit(where, limit)
    host_evidence = _check_host_evidence(host_evidence)
    try:
        df = retriever.get_phage_host_metadata(
            where_clause=where, limit=limit, host_evidence=host_evidence,
        )
        return {"success": True, "rows": len(df), "data": _df_to_records(df)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting phage-host metadata: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/phage-host-pairs")
async def get_phage_host_pairs(
    where: Optional[str] = Query(None, description="SQL WHERE clause fragment"),
    limit: Optional[int] = Query(None, ge=1, le=MAX_ROW_LIMIT, description=LIMIT_QUERY_DESCRIPTION),
    host_contig_mode: str = Query("concat", description="Host genome: 'concat' (all contigs joined) or 'first' (first contig)"),
    phage_contig_mode: str = Query("concat", description="Phage genome: has no effect, a phage is a single FASTA record"),
    host_evidence: Optional[List[str]] = Query(None, description=HOST_EVIDENCE_QUERY_DESCRIPTION),
):
    """Get phage-host pairs with sequences and metadata.

    ``requested`` is the number of pairs the query selected and ``skipped`` how many
    were left out because a sequence was missing. To page with ``LIMIT … OFFSET …``
    in ``where``, stop when ``requested`` is below the page size — not ``rows``.
    """
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_index("phage")
    for name, value in (("host_contig_mode", host_contig_mode), ("phage_contig_mode", phage_contig_mode)):
        if value not in ("first", "concat"):
            raise HTTPException(status_code=400, detail=f"{name} must be 'first' or 'concat', got '{value}'")
    where = _validate_where_clause(where)
    limit = _effective_limit(where, limit)
    host_evidence = _check_host_evidence(host_evidence)
    try:
        df = retriever.get_phage_host_pairs(
            where_clause=where,
            limit=limit,
            host_contig_mode=host_contig_mode,
            phage_contig_mode=phage_contig_mode,
            host_evidence=host_evidence,
        )
        return {
            "success": True,
            "rows": len(df),
            "requested": int(df.attrs.get("requested_pairs", len(df))),
            "skipped": int(df.attrs.get("skipped_pairs", 0)),
            "data": _df_to_records(df),
        }
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting phage-host pairs: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/protein-metadata")
async def get_protein_metadata(
    where: Optional[str] = Query(None, description="SQL WHERE clause fragment"),
    limit: Optional[int] = Query(None, ge=1, le=MAX_ROW_LIMIT, description=LIMIT_QUERY_DESCRIPTION)
):
    """Get protein metadata from dim_proteins with optional filtering."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    where = _validate_where_clause(where)
    limit = _effective_limit(where, limit)
    try:
        df = retriever.get_protein_metadata(where_clause=where, limit=limit)
        return {"success": True, "rows": len(df), "data": _df_to_records(df)}
    except Exception as e:
        logger.error(f"Error getting protein metadata: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ── Interactions, conditions, measurements and compounds (0.10.0) ────────────
#
# These serve the private-data tables that record *what was done to the
# bacterium* and *what was measured*. They follow the ``host_evidence``
# precedent above on one point that matters for a remote client: a build that
# cannot answer the question answers **400**, not an empty 200. A client cannot
# inspect the schema over HTTP, so an empty 200 is indistinguishable from
# "nothing was recorded", which is the opposite of the truth.
#
# ⚠️ That applies to the *table being absent*, not to filter values. ``Metric``,
# ``Call`` and ``Condition_Type`` are **open vocabularies** - ingestion stores
# them as given - so the API must not reject an unrecognised one: it would then
# be unable to query data the database legitimately holds. ``key_type`` is the
# one closed vocabulary (``compound_key()`` only ever produces ``inchikey`` or
# ``name``), so there an unknown value really is a client error.

CONDITION_TABLE = "private_interaction_conditions"
MEASUREMENT_TABLE = "private_interaction_measurements"
ATTRIBUTE_TABLE = "private_entity_attributes"
COMPOUND_TABLE = "dim_compound"


def _require_private_table(table: str, what: str) -> None:
    """400 when this build has no such table, rather than an empty 200.

    ⚠️ The message says the table is **absent**, not why. Since 0.10.0 the
    pipeline creates these tables whether or not any private data exist
    (``pbi.private_data.ensure_private_tables``), so a 0.10.0 build with no
    private data answers an honest empty 200 and only an older build reaches
    here. But a database can also be built by other means, so claiming a
    version outright would be asserting something this function cannot check.
    """
    from pbi.query_utils import table_exists
    if not table_exists(retriever.conn, table):
        raise HTTPException(
            status_code=400,
            detail=(
                f"{what} is not available on this build: it has no '{table}' table. "
                "Databases built by PBI-Scope 0.10.0 and later always have it, empty "
                "if no private data were ingested, so this build predates 0.10.0. "
                "Rebuild the database to use this endpoint."
            ),
        )


@app.get("/interactions")
async def get_interactions_endpoint(
    source_db: Optional[str] = Query(None, description="Keep one private source only"),
    interaction: Optional[str] = Query(None, description="Keep one label only (case-insensitive)"),
    asserts_interaction: Optional[bool] = Query(
        None,
        description="true for asserted interactions, false for tested non-interactions, omit for both",
    ),
    has_condition: Optional[bool] = Query(
        None,
        description=(
            "true for observations made under a perturbation (an antibiotic, an inducer). "
            "These are deliberately absent from phage_host_associations, so this is the only "
            "way to reach one. Always false on a database written before 0.10.0."
        ),
    ),
    limit: Optional[int] = Query(None, ge=1, le=MAX_ROW_LIMIT, description=LIMIT_QUERY_DESCRIPTION),
):
    """Private interaction rows with their own labels and identities.

    ``phage_host_associations`` holds asserted, condition-free interactions only,
    so a pair a user labelled as a tested non-infection, or one tested only under
    an antibiotic, is not there. This is where those rows live, one per recorded
    observation, identified by ``Interaction_ID``.
    """
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_private_table("private_interactions", "Private interactions")
    try:
        df = retriever.get_private_interactions(
            source_db=source_db,
            interaction=interaction,
            asserts_interaction=asserts_interaction,
            has_condition=has_condition,
            limit=limit,
        )
        return {"success": True, "rows": len(df), "data": _df_to_records(df)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting private interactions: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/interaction-conditions")
async def get_interaction_conditions_endpoint(
    interaction_id: Optional[str] = Query(None, description="One interaction only"),
    source_db: Optional[str] = Query(None, description="One private source only"),
    agent: Optional[str] = Query(None, description="The agent as written (case-insensitive)"),
    compound: Optional[str] = Query(
        None,
        description=(
            "A Compound_Key: an InChIKey, or 'name:<slug>'. Matches the *resolved* "
            "molecule, so it finds rows whatever spelling of the name they used."
        ),
    ),
    condition_type: Optional[str] = Query(
        None,
        description="compound, genetic, physical or none. An open vocabulary: not validated.",
    ),
    where: Optional[str] = Query(None, description="SQL WHERE clause fragment"),
    limit: Optional[int] = Query(None, ge=1, le=MAX_ROW_LIMIT, description=LIMIT_QUERY_DESCRIPTION),
):
    """What was applied to the bacterium, per interaction.

    A condition is not necessarily a compound: a host induced to filament against
    an ``mreB`` construct is perturbed too. The compound's name, InChIKey and
    molecular weight are joined in, so a client reading a dose does not need a
    second request to learn what it was a dose of.
    """
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_private_table(CONDITION_TABLE, "Interaction conditions")
    where = _validate_where_clause(where)
    limit = _effective_limit(where, limit)
    try:
        df = retriever.get_interaction_conditions(
            interaction_id=interaction_id,
            source_db=source_db,
            agent=agent,
            compound=compound,
            condition_type=condition_type,
            where_clause=where,
            limit=limit,
        )
        return {"success": True, "rows": len(df), "data": _df_to_records(df)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting interaction conditions: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/interaction-measurements")
async def get_interaction_measurements_endpoint(
    interaction_id: Optional[str] = Query(None, description="One interaction only"),
    source_db: Optional[str] = Query(None, description="One private source only"),
    metric: Optional[str] = Query(
        None,
        description="plaque_radius_mm, MIC, FICI, ... An open vocabulary: not validated.",
    ),
    call: Optional[str] = Query(
        None,
        description=(
            "synergy, additive, indifferent, antagonistic. An open vocabulary: not "
            "validated. A call is returned with the thresholds that produced it, "
            "because published work does not agree on the cutoffs."
        ),
    ),
    summary_only: bool = Query(
        False,
        description=(
            "Drop rows that carry an Observation_Index, keeping the summary rows "
            "(N, Dispersion) only. Without it a client averaging Value mixes a mean "
            "into the population it summarises."
        ),
    ),
    where: Optional[str] = Query(None, description="SQL WHERE clause fragment"),
    limit: Optional[int] = Query(None, ge=1, le=MAX_ROW_LIMIT, description=LIMIT_QUERY_DESCRIPTION),
):
    """What was measured, per interaction.

    Long rather than wide, so one interaction can have several rows: a plaque
    radius and a cell length from the same assay are two measurements of one
    observation, not two observations.
    """
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_private_table(MEASUREMENT_TABLE, "Interaction measurements")
    where = _validate_where_clause(where)
    limit = _effective_limit(where, limit)
    try:
        df = retriever.get_interaction_measurements(
            interaction_id=interaction_id,
            source_db=source_db,
            metric=metric,
            call=call,
            summary_only=summary_only,
            where_clause=where,
            limit=limit,
        )
        return {"success": True, "rows": len(df), "data": _df_to_records(df)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting interaction measurements: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/interaction-attributes")
async def get_interaction_attributes_endpoint(
    interaction_id: Optional[str] = Query(None, description="One interaction only"),
    source_db: Optional[str] = Query(None, description="One private source only"),
    attribute_key: Optional[str] = Query(None, description="One column name only (case-insensitive)"),
    numeric_only: bool = Query(False, description="Keep only values that parsed as a number"),
    where: Optional[str] = Query(None, description="SQL WHERE clause fragment"),
    limit: Optional[int] = Query(None, ge=1, le=MAX_ROW_LIMIT, description=LIMIT_QUERY_DESCRIPTION),
):
    """Columns a dataset carried that PBI-Scope does not model.

    ``attribute_value`` is always the text as written; ``attribute_value_num``
    holds the number where it parsed as one, so an MIC can be compared and
    ordered. Rows are keyed on ``Interaction_ID`` — on a database written before
    0.10.0 they are keyed on the pair instead, which cannot tell two observations
    of one pair apart.
    """
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_private_table(ATTRIBUTE_TABLE, "Interaction attributes")
    where = _validate_where_clause(where)
    limit = _effective_limit(where, limit)
    try:
        df = retriever.get_interaction_attributes(
            interaction_id=interaction_id,
            source_db=source_db,
            attribute_key=attribute_key,
            numeric_only=numeric_only,
            where_clause=where,
            limit=limit,
        )
        return {"success": True, "rows": len(df), "data": _df_to_records(df)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting interaction attributes: {e}")
        raise HTTPException(status_code=500, detail=str(e))


#: ``compound_key()`` only ever produces these two, so unlike Metric and Call
#: this really is closed and an unknown value really is a client error.
COMPOUND_KEY_TYPES = ("inchikey", "name")


@app.get("/compounds")
async def get_compounds_endpoint(
    compound: Optional[str] = Query(None, description="One Compound_Key"),
    name: Optional[str] = Query(None, description="Match the name, case-insensitively"),
    key_type: Optional[str] = Query(
        None,
        description=(
            "inchikey (keyed on structure, joins across laboratories) or name "
            "(joins only with rows that spelled the name the same way). Passing "
            "'name' is the quickest way to see what a build failed to resolve."
        ),
    ),
    used_only: bool = Query(
        False,
        description=(
            "Keep only compounds some condition refers to. The shipped seed is "
            "loaded whether or not a dataset uses it, so without this the answer "
            "is mostly the seed."
        ),
    ),
    where: Optional[str] = Query(None, description="SQL WHERE clause fragment"),
    limit: Optional[int] = Query(None, ge=1, le=MAX_ROW_LIMIT, description=LIMIT_QUERY_DESCRIPTION),
):
    """The compound dimension.

    A compound is shared rather than private — ciprofloxacin is ciprofloxacin,
    and only a measurement made with it is confidential — so this table carries
    no ``source_type`` and is the one part of the private layer that can be
    handed to a colleague.
    """
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_private_table(COMPOUND_TABLE, "Compounds")
    if key_type is not None and key_type.strip().lower() not in COMPOUND_KEY_TYPES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"key_type must be one of {', '.join(COMPOUND_KEY_TYPES)}, got '{key_type}'"
            ),
        )
    if used_only:
        _require_private_table(CONDITION_TABLE, "used_only")
    where = _validate_where_clause(where)
    limit = _effective_limit(where, limit)
    try:
        df = retriever.get_compounds(
            compound=compound,
            name=name,
            key_type=key_type,
            used_only=used_only,
            where_clause=where,
            limit=limit,
        )
        return {"success": True, "rows": len(df), "data": _df_to_records(df)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting compounds: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ── Sequence endpoints ───────────────────────────────────────────────────────

@app.get("/phage/{phage_id}/sequence")
async def get_phage_sequence(phage_id: str):
    """Get the DNA sequence for a single phage."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_index("phage")
    try:
        seq = retriever.get_phage_sequence(phage_id)
        if seq is None:
            raise HTTPException(status_code=404, detail=f"Phage not found: {phage_id}")
        return {"success": True, "phage_id": phage_id, "sequence": seq, "length": len(seq)}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting phage sequence: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/phages")
async def get_phages(request: PhageSequenceRequest):
    """Get phage sequences based on query or IDs."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_query_or_ids(request.query, request.phage_ids, "phage_ids")
    _require_index("phage")
    try:
        if request.query:
            result = retriever.get_phage_sequences(request.query, limit=request.limit)
        elif request.phage_ids:
            result = retriever.get_phage_sequences(
                _ids_query('fact_phages', 'Phage_ID', request.phage_ids), limit=request.limit)
        else:
            raise HTTPException(status_code=400, detail="Either 'query' or 'phage_ids' must be provided")
        return {"success": True, "count": len(result), "sequences": result.to_dict(orient='records')}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving phages: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/proteins")
async def get_proteins(request: ProteinSequenceRequest):
    """Get protein sequences based on query or IDs."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_query_or_ids(request.query, request.protein_ids, "protein_ids")
    _require_index("protein")
    try:
        if request.query:
            result = retriever.get_protein_sequences(request.query, limit=request.limit)
        elif request.protein_ids:
            result = retriever.get_protein_sequences(
                _ids_query('dim_proteins', 'Protein_ID', request.protein_ids), limit=request.limit)
        else:
            raise HTTPException(status_code=400, detail="Either 'query' or 'protein_ids' must be provided")
        return {"success": True, "count": len(result), "sequences": result.to_dict(orient='records')}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving proteins: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/phages/fasta", response_class=PlainTextResponse)
async def get_phages_fasta(request: PhageSequenceRequest):
    """Get phage sequences in FASTA format."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_query_or_ids(request.query, request.phage_ids, "phage_ids")
    _require_index("phage")
    try:
        if request.query:
            result = retriever.get_phage_sequences(request.query, limit=request.limit)
        elif request.phage_ids:
            result = retriever.get_phage_sequences(
                _ids_query('fact_phages', 'Phage_ID', request.phage_ids), limit=request.limit)
        else:
            raise HTTPException(status_code=400, detail="Either 'query' or 'phage_ids' must be provided")
        return _to_fasta(result, 'Phage_ID')
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error generating FASTA: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/proteins/fasta", response_class=PlainTextResponse)
async def get_proteins_fasta(request: ProteinSequenceRequest):
    """Get protein sequences in FASTA format."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_query_or_ids(request.query, request.protein_ids, "protein_ids")
    _require_index("protein")
    try:
        if request.query:
            result = retriever.get_protein_sequences(request.query, limit=request.limit)
        elif request.protein_ids:
            result = retriever.get_protein_sequences(
                _ids_query('dim_proteins', 'Protein_ID', request.protein_ids), limit=request.limit)
        else:
            raise HTTPException(status_code=400, detail="Either 'query' or 'protein_ids' must be provided")
        return _to_fasta(result, 'Protein_ID')
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error generating FASTA: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ── Genome endpoints ─────────────────────────────────────────────────────────

@app.get("/phage/{phage_id}/genome")
async def get_phage_genome(
    phage_id: str,
    mode: str = Query("concat", description="Return mode: concat, first, list, dict"),
    gap: int = Query(0, ge=0, description="Number of N characters between contigs in concat mode"),
    order: str = Query("length_desc", description="Contig order: 'length_desc' (longest first, deterministic) or 'file' (as stored)"),
):
    """Get full phage genome with multi-contig assembly support."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    _require_index("phage")
    if mode not in ("concat", "first", "list", "dict"):
        raise HTTPException(status_code=400, detail="mode must be one of: concat, first, list, dict")
    if order not in ("length_desc", "file"):
        raise HTTPException(status_code=400, detail="order must be 'length_desc' or 'file'")
    try:
        result = retriever.get_phage_genome(phage_id, mode=mode, gap=gap, order=order)
        if result is None:
            raise HTTPException(status_code=404, detail=f"Phage not found: {phage_id}")
        if mode == "concat":
            return {"success": True, "phage_id": phage_id, "mode": mode, "sequence": result, "length": len(result)}
        elif mode == "first":
            return {"success": True, "phage_id": phage_id, "mode": mode, "sequence": result, "length": len(result)}
        elif mode == "list":
            return {"success": True, "phage_id": phage_id, "mode": mode, "contigs": result, "count": len(result)}
        else:
            return {"success": True, "phage_id": phage_id, "mode": mode, "contigs": result}
    except HTTPException:
        raise
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e).strip("'\""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting phage genome: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/host/{host_id}/genome")
async def get_host_genome(
    host_id: str,
    mode: str = Query("concat", description="Return mode: concat, first, list, dict"),
    gap: int = Query(0, ge=0, description="Number of N characters between contigs in concat mode"),
    order: str = Query("length_desc", description="Contig order: 'length_desc' (longest first, deterministic) or 'file' (as stored)"),
):
    """Get full host genome with multi-contig assembly support."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    if not getattr(retriever, "_has_host_data", True):
        raise HTTPException(status_code=503, detail="Host genomes are not available in this build")
    if mode not in ("concat", "first", "list", "dict"):
        raise HTTPException(status_code=400, detail="mode must be one of: concat, first, list, dict")
    if order not in ("length_desc", "file"):
        raise HTTPException(status_code=400, detail="order must be 'length_desc' or 'file'")
    try:
        result = retriever.get_host_genome(host_id, mode=mode, gap=gap, order=order)
        if result is None:
            raise HTTPException(status_code=404, detail=f"Host not found: {host_id}")
        if mode == "concat":
            return {"success": True, "host_id": host_id, "mode": mode, "sequence": result, "length": len(result)}
        elif mode == "first":
            return {"success": True, "host_id": host_id, "mode": mode, "sequence": result, "length": len(result)}
        elif mode == "list":
            return {"success": True, "host_id": host_id, "mode": mode, "contigs": result, "count": len(result)}
        else:
            return {"success": True, "host_id": host_id, "mode": mode, "contigs": result}
    except HTTPException:
        raise
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e).strip("'\""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting host genome: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/host/{host_id}/genome-stats")
async def get_host_genome_stats(host_id: str):
    """Get contig statistics for a host genome without loading full sequence."""
    if retriever is None:
        raise HTTPException(status_code=503, detail="Database not connected")
    if not getattr(retriever, "_has_host_data", True):
        raise HTTPException(status_code=503, detail="Host genomes are not available in this build")
    try:
        stats = retriever.get_host_genome_stats(host_id)
        if stats is None:
            raise HTTPException(status_code=404, detail=f"Host not found: {host_id}")
        return {"success": True, "host_id": host_id, "stats": stats}
    except HTTPException:
        raise
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e).strip("'\""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error getting host genome stats: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ── GFF3 endpoints ───────────────────────────────────────────────────────────

@app.get("/phage/{phage_id}/gff3", response_class=PlainTextResponse)
async def get_phage_gff3(phage_id: str):
    """Get GFF3 annotations for a single phage."""
    if gff3_retriever is None:
        raise HTTPException(status_code=503, detail="GFF3 index not loaded")
    try:
        gff3_content = gff3_retriever.get_gff3(phage_id)
        if not gff3_content:
            raise HTTPException(status_code=404, detail=f"GFF3 not found for phage: {phage_id}")
        # The index points at one phage's block inside a per-source file, whose
        # "##gff-version 3" pragma sits once at the top of that file. A block on
        # its own is therefore not a valid GFF3 document, so put the pragma back.
        if not gff3_content.lstrip().startswith("##gff-version"):
            gff3_content = "##gff-version 3\n" + gff3_content
        return gff3_content
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting GFF3 for phage {phage_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/gff3/stats")
async def get_gff3_stats():
    """Get GFF3 index statistics."""
    if gff3_retriever is None:
        raise HTTPException(status_code=503, detail="GFF3 index not loaded")
    try:
        stats = gff3_retriever.stats()
        return {"success": True, "stats": stats}
    except Exception as e:
        logger.error(f"Error getting GFF3 stats: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/gff3/sources")
async def get_gff3_sources():
    """Get list of source databases in the GFF3 index."""
    if gff3_retriever is None:
        raise HTTPException(status_code=503, detail="GFF3 index not loaded")
    try:
        stats = gff3_retriever.stats()
        sources = sorted(stats['sources'].keys())
        return {"success": True, "count": len(sources), "sources": sources}
    except Exception as e:
        logger.error(f"Error getting GFF3 sources: {e}")
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)


# ── BLAST endpoints ───────────────────────────────────────────────────────────

async def _run_blast_job(job_id: str, request: BlastSearchRequest) -> None:
    """Run a BLAST search in a worker thread and update the in-memory job store."""
    _BLAST_JOBS[job_id]["status"] = "running"
    _BLAST_JOBS[job_id]["started_at"] = time.time()
    try:
        loop = asyncio.get_event_loop()
        df = await loop.run_in_executor(
            None,
            lambda: blast_searcher.search_sequence(
                request.sequence,
                program=request.program,
                db=request.db,
                max_hits=request.max_hits,
                evalue=request.evalue,
                timeout=request.timeout,
                num_threads=request.num_threads,
            ),
        )
        _BLAST_JOBS[job_id]["status"] = "done"
        _BLAST_JOBS[job_id]["hits"] = len(df)
        _BLAST_JOBS[job_id]["results"] = _df_to_records(df)
        _BLAST_JOBS[job_id]["completed_at"] = time.time()
    except Exception as e:
        logger.error(f"BLAST job {job_id} failed: {e}")
        _BLAST_JOBS[job_id]["status"] = "failed"
        _BLAST_JOBS[job_id]["error"] = str(e)
        _BLAST_JOBS[job_id]["completed_at"] = time.time()


@app.post("/blast/search")
def blast_search(request: BlastSearchRequest):
    """Search a sequence against BLAST databases (synchronous, blocks until done).

    Runs in FastAPI's threadpool so it does not block the event loop; prefer
    /blast/jobs for long searches called from n8n.
    """
    if blast_searcher is None:
        raise HTTPException(status_code=503, detail="BLAST databases not available")
    try:
        df = blast_searcher.search_sequence(
            request.sequence,
            program=request.program,
            db=request.db,
            max_hits=request.max_hits,
            evalue=request.evalue,
            timeout=request.timeout,
            num_threads=request.num_threads,
        )
        return {
            "success": True,
            "program": request.program,
            "db": request.db or "auto",
            "hits": len(df),
            "results": _df_to_records(df),
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"BLAST search error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/blast/jobs", response_model=BlastJobCreateResponse, status_code=202)
async def create_blast_job(request: BlastSearchRequest):
    """Queue a BLAST search and return a job id for polling (n8n-friendly)."""
    if blast_searcher is None:
        raise HTTPException(status_code=503, detail="BLAST databases not available")
    job_id = str(uuid.uuid4())
    _BLAST_JOBS[job_id] = {
        "job_id": job_id,
        "status": "queued",
        "created_at": time.time(),
        "program": request.program,
        "db": request.db,
    }
    asyncio.create_task(_run_blast_job(job_id, request))
    return {"job_id": job_id, "status": "queued"}


@app.get("/blast/jobs/{job_id}", response_model=BlastJobResponse)
async def get_blast_job(job_id: str):
    """Poll a BLAST job: queued | running | done | failed."""
    _evict_expired_blast_jobs()
    job = _BLAST_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.get("/blast/jobs", response_model=BlastJobListResponse)
async def list_blast_jobs():
    """List active BLAST jobs (expired jobs are evicted on each call)."""
    _evict_expired_blast_jobs()
    return {"jobs": list(_BLAST_JOBS.values())}


@app.get("/blast/databases")
async def get_blast_databases():
    """List available BLAST databases and their status."""
    if blast_searcher is None:
        raise HTTPException(status_code=503, detail="BLAST databases not available")
    try:
        dbs = blast_searcher.list_databases()
        return {"success": True, "databases": dbs}
    except Exception as e:
        logger.error(f"Error listing BLAST databases: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/blast/status")
async def get_blast_status():
    """Get BLAST installation and database status."""
    import shutil
    blastn_path = shutil.which("blastn")
    blast_installed = blastn_path is not None

    databases_built = False
    available_dbs = []
    if blast_searcher is not None:
        try:
            dbs = blast_searcher.list_databases()
            available_dbs = [name for name, info in dbs.items() if info["exists"]]
            databases_built = len(available_dbs) > 0
        except Exception:
            pass

    return {
        "success": True,
        "blast_installed": blast_installed,
        "databases_built": databases_built,
        "available_databases": available_dbs,
    }
