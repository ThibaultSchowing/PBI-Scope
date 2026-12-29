"""
query_utils.py
===============

SQL query parsing utilities for PBI-Scope.

Provides ``parse_where_clause`` which is used by both ``sequence_retrieval.py``
and ``streaming_dataset.py`` to parse user-supplied WHERE clauses that may
contain LIMIT and/or OFFSET.
"""

from __future__ import annotations

import re
from typing import Optional, Tuple, Sequence

# Deterministic row orders, keyed on what actually identifies a row.
#
# SQL guarantees no row order without ORDER BY, and DuckDB genuinely varies it
# between connections: the same ``LIMIT 4`` over the pair query returned three
# *different sets of phages* in three runs, not merely the same four reordered.
# So an unordered ``limit=N`` is an arbitrary subset, which makes any
# reproducible-subset claim false and left the notebooks sampling different
# records on every execution.
#
# These name projected output columns rather than table-qualified ones, because
# ``SELECT DISTINCT`` can only be ordered by its own select list. Keep them in
# step with the projections they are passed alongside.
PAIR_ROW_ORDER = "Phage_ID, Host_ID, Phage_Source"
PHAGE_ROW_ORDER = "Phage_ID, Source_DB"
HOST_ROW_ORDER = "Host_ID"
PROTEIN_ROW_ORDER = "Protein_ID, Source_DB, Phage_ID"
# One interaction can have several conditions and several measurements, so the
# identity alone does not order them; the second term is what makes a
# ``limit=N`` over these tables return the same rows twice running.
INTERACTION_ROW_ORDER = "Phage_ID, Host_ID, Source_DB, Interaction_ID"
CONDITION_ROW_ORDER = "Interaction_ID, Agent, Dose_Value"
MEASUREMENT_ROW_ORDER = "Interaction_ID, Metric, Observation_Index"
COMPOUND_ROW_ORDER = "Name, Compound_Key"
ATTRIBUTE_ROW_ORDER = "entity_id, attribute_key"


def parse_where_clause(where_clause: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """
    Split a where_clause into its WHERE conditions and its trailing clauses.

    The trailing part is everything from the first ``ORDER BY`` or ``LIMIT``
    onwards. Keeping ``ORDER BY`` out of the conditions matters: callers wrap
    the conditions in parentheses to add their own filters (see
    :func:`add_host_evidence_filter`), which is invalid SQL around an
    ``ORDER BY``. Pass the trailing part to :func:`compose_result_clause` to
    build the suffix of the query.

    Args:
        where_clause: The clause to parse (e.g., "LIMIT 100", "p.Length > 1000 LIMIT 50",
                     "p.Length > 1000 ORDER BY p.Phage_ID LIMIT 50", etc.)

    Returns:
        Tuple of (where_conditions, trailing_clause)
        - where_conditions: The WHERE conditions only, or None
        - trailing_clause: The ORDER BY / LIMIT / OFFSET part, or None

    Examples:
        >>> parse_where_clause("LIMIT 100")
        (None, 'LIMIT 100')
        >>> parse_where_clause("p.Length > 1000 LIMIT 50")
        ('p.Length > 1000', 'LIMIT 50')
        >>> parse_where_clause("p.Length > 1000 ORDER BY p.Length DESC LIMIT 5")
        ('p.Length > 1000', 'ORDER BY p.Length DESC LIMIT 5')
        >>> parse_where_clause("LIMIT 1000 OFFSET 5000")
        (None, 'LIMIT 1000 OFFSET 5000')
        >>> parse_where_clause("p.GC > 0.5")
        ('p.GC > 0.5', None)
    """
    if not where_clause or not where_clause.strip():
        return None, None

    clause = ' '.join(where_clause.split())
    clause_upper = clause.upper()

    positions = [p for p in (clause_upper.find(' ORDER BY '), clause_upper.find(' LIMIT ')) if p != -1]
    tail_pos = min(positions) if positions else -1

    if clause_upper.startswith('LIMIT ') or clause_upper.startswith('ORDER BY '):
        tail_pos = 0

    if tail_pos == -1:
        return clause.strip(), None
    elif tail_pos == 0:
        return None, clause.strip()
    else:
        where_part = clause[:tail_pos].strip()
        tail_part = clause[tail_pos:].strip()
        return where_part if where_part else None, tail_part if tail_part else None


def split_trailing_clause(trailing: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Split a trailing clause into its ORDER BY part and its LIMIT/OFFSET part."""
    if not trailing:
        return None, None

    clause = ' '.join(trailing.split())
    upper = clause.upper()
    limit_pos = 0 if upper.startswith('LIMIT ') else upper.find(' LIMIT ')

    if limit_pos == -1:
        return clause or None, None
    if limit_pos == 0:
        return None, clause or None
    return clause[:limit_pos].strip() or None, clause[limit_pos:].strip() or None


def compose_result_clause(
    trailing: Optional[str],
    limit: Optional[int] = None,
    default_order: Optional[str] = None,
) -> str:
    """
    Build the ``ORDER BY``/``LIMIT`` suffix of a query, ready to append.

    An explicit ``limit`` argument overrides a ``LIMIT`` written in the clause,
    which is the behaviour the retrieval methods have always had; an
    ``ORDER BY`` in the clause always wins, so a caller who asks for a
    particular order still gets it.

    ``default_order`` supplies an ``ORDER BY`` when the caller gave none — e.g.
    :data:`PAIR_ROW_ORDER`. Without it the row order, and therefore *which* rows
    a ``LIMIT`` returns, varies between runs; see the note on those constants.

    Returns the suffix with a leading space, or ``""`` when there is nothing to
    append.
    """
    order_by, clause_limit = split_trailing_clause(trailing)

    parts = []
    if order_by:
        parts.append(order_by)
    elif default_order:
        parts.append(f"ORDER BY {default_order}")
    if limit:
        parts.append(f"LIMIT {int(limit)}")
        # The explicit limit replaces the clause's LIMIT, not its OFFSET: the REST
        # API always passes a limit, so dropping the OFFSET made paging impossible
        # (every page came back as the first one).
        offset = re.search(r"\bOFFSET\s+(\d+)\b", clause_limit or "", re.IGNORECASE)
        if offset:
            parts.append(f"OFFSET {int(offset.group(1))}")
    elif clause_limit:
        parts.append(clause_limit)

    return f" {' '.join(parts)}" if parts else ""


def apply_query_limit(query: str, limit: Optional[int]) -> str:
    """
    Append ``LIMIT`` to a complete SELECT, unless it already has one.

    The sequence methods take a whole query from the caller and cap it with
    ``limit``. Appending unconditionally produced ``... LIMIT 2 LIMIT 1000`` —
    a parser error — for any caller whose query ended in its own LIMIT, which
    is what the REST API sends by default.
    """
    if not limit:
        return query

    tail = ' '.join(query.split()).upper()
    if ' LIMIT ' in f' {tail} ':
        return query

    return f"{query} LIMIT {int(limit)}"


#: Evidence values the database can carry. ``predicted`` covers BLAST and
#: DeepHost inference; ``source_provided_unspecified`` is a host supplied by the
#: source database with no recorded evidence type — explicitly **not** a claim of
#: experimental validation; ``private_user_supplied`` marks pairs ingested from
#: private data.
HOST_EVIDENCE_VALUES = (
    "predicted",
    "source_provided_unspecified",
    "missing",
    "private_user_supplied",
)


def host_evidence_condition(
    host_evidence: Optional[Sequence[str]],
    alias: str = "pha",
) -> Optional[str]:
    """Build the SQL condition for a host-evidence filter.

    Args:
        host_evidence: Evidence values to keep, or ``None`` for no filter.
        alias: Table alias of ``phage_host_associations`` in the query.

    Returns:
        A SQL condition, or ``None`` when no filter applies.

    Raises:
        ValueError: if a value is not in :data:`HOST_EVIDENCE_VALUES`. A typo
            would otherwise silently match nothing and look like an empty
            dataset, which is the failure mode most likely to be mistaken for a
            data problem.
    """
    if not host_evidence:
        return None

    values = list(dict.fromkeys(host_evidence))
    unknown = [v for v in values if v not in HOST_EVIDENCE_VALUES]
    if unknown:
        raise ValueError(
            f"Unknown host_evidence value(s): {unknown}. "
            f"Valid values: {list(HOST_EVIDENCE_VALUES)}. "
            "Note there is no 'experimental' category: the upstream snapshot "
            "records no per-association experimental evidence."
        )

    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    return f"{alias}.Host_Evidence IN ({quoted})"


def require_host_provenance(conn, context: str = "host_evidence filtering") -> None:
    """Raise unless the connected database carries host provenance.

    Without provenance every public association has ``Host_Evidence IS NULL``,
    so an evidence filter would quietly return nothing. Failing loudly with the
    remedy is far better than handing back an empty dataset.
    """
    try:
        has_table = bool(
            conn.execute(
                "SELECT COUNT(*) FROM duckdb_tables() "
                "WHERE table_name = 'dim_host_provenance'"
            ).fetchone()[0]
        )
    except Exception:  # pragma: no cover - defensive
        has_table = False

    if not has_table:
        raise ValueError(
            f"{context} requires a database built with host provenance, but this "
            "one has no dim_host_provenance table. Rebuild it with "
            "host provenance enabled — `host_provenance.source` is `vendored` by "
            "default in workflow/config/config.yaml, so re-running `create_duckdb` "
            "with the current workflow adds it (see "
            "docs/database/host-resolution.md) — or omit the filter."
        )


def add_host_evidence_filter(
    conn,
    where_conditions: Optional[str],
    host_evidence: Optional[Sequence[str]],
    alias: str = "pha",
    context: str = "host_evidence filtering",
) -> Optional[str]:
    """AND a host-evidence filter onto parsed WHERE conditions.

    The user's own clause is parenthesised, so an ``OR`` in it cannot escape
    the evidence filter. Returns ``where_conditions`` unchanged when no filter
    is requested; otherwise checks that the database carries provenance first,
    because without it the filter would silently match nothing.
    """
    condition = host_evidence_condition(host_evidence, alias=alias)
    if not condition:
        return where_conditions
    require_host_provenance(conn, context)
    return f"({where_conditions}) AND {condition}" if where_conditions else condition


def table_exists(conn, table_name: str) -> bool:
    """True when the database holds a table or view of that name."""
    try:
        return bool(
            conn.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_name = ? LIMIT 1",
                [table_name],
            ).fetchone()
        )
    except Exception:  # pragma: no cover - connection closed or catalogue unreadable
        return False


def column_exists(conn, table_name: str, column_name: str) -> bool:
    """True when that table or view has that column."""
    try:
        return bool(
            conn.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = ? AND column_name = ? LIMIT 1",
                [table_name, column_name],
            ).fetchone()
        )
    except Exception:  # pragma: no cover - as above
        return False


def association_evidence_columns(conn, alias: str = "pha") -> str:
    """SELECT-list fragment for ``Host_Evidence`` and ``Host_Method``.

    Databases built before host provenance existed have no such columns on
    ``phage_host_associations``; for those the fragment yields NULLs, so the
    same query works against old and new databases alike.
    """
    try:
        present = {
            row[0]
            for row in conn.execute("DESCRIBE phage_host_associations").fetchall()
        }
    except Exception:  # pragma: no cover - view missing; the main query will say so
        present = set()
    if {"Host_Evidence", "Host_Method"} <= present:
        return f"{alias}.Host_Evidence, {alias}.Host_Method"
    return "NULL::VARCHAR AS Host_Evidence, NULL::VARCHAR AS Host_Method"


def association_phage_join(conn, pha: str = "pha", p: str = "p") -> str:
    """ON condition joining ``phage_host_associations`` to ``fact_phages``.

    ``Phage_ID`` is not unique across sources: IMG/VR and MetaVR share 22,720
    ``IMGVR_UViG_*`` accessions. Joining on ``Phage_ID`` alone pairs each such
    association with *both* phage records, so it is returned twice, once under
    the wrong ``Phage_Source`` — 41,849 extra rows on the 2026-12 build — and
    with the other record's metadata. Since every one of those IMG/VR/MetaVR
    pairs carries a different host evidence label, the duplicate is not
    harmless once evidence is in play.

    ⚠️ **The column it joins on is ``Phage_Source_DB``, not ``Source_DB``.**
    ``Source_DB`` is *who observed*; ``Phage_Source_DB`` is *where the phage
    lives*. They were the same thing while entities and observations always
    came from one source, and they are still equal in every public row and in
    every private row written before cross-source references existed - so this
    changes nothing that already exists. Once a private source records an
    interaction against a phage held by another source, the association carries
    the observer's name in ``Source_DB`` and joining on it finds **nothing**,
    turning the fix above into a silent data loss.

    Databases built before either column was carried onto the associations
    cannot tell the two apart; for those the older join is the best available
    and is kept so they still answer.
    """
    try:
        cols = {row[0] for row in conn.execute("DESCRIBE phage_host_associations").fetchall()}
    except Exception:  # pragma: no cover - view missing; the main query will say so
        cols = set()
    condition = f"{pha}.Phage_ID = {p}.Phage_ID"
    if "Phage_Source_DB" in cols:
        condition += f" AND {pha}.Phage_Source_DB = {p}.Source_DB"
    elif "Source_DB" in cols:
        condition += f" AND {pha}.Source_DB = {p}.Source_DB"
    return condition
