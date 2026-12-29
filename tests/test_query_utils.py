"""
Unit tests for query_utils.py — parse_where_clause function.
"""

import pytest
from pbi.query_utils import apply_query_limit, compose_result_clause, parse_where_clause


class TestParseWhereClause:
    """Tests for parse_where_clause()."""

    def test_none_input(self):
        assert parse_where_clause(None) == (None, None)

    def test_empty_string(self):
        assert parse_where_clause("") == (None, None)

    def test_whitespace_only(self):
        assert parse_where_clause("   ") == (None, None)

    def test_limit_only(self):
        assert parse_where_clause("LIMIT 100") == (None, "LIMIT 100")

    def test_limit_with_offset(self):
        assert parse_where_clause("LIMIT 1000 OFFSET 5000") == (None, "LIMIT 1000 OFFSET 5000")

    def test_where_only(self):
        assert parse_where_clause("p.GC > 0.5") == ("p.GC > 0.5", None)

    def test_where_and_limit(self):
        assert parse_where_clause("p.Length > 1000 LIMIT 50") == ("p.Length > 1000", "LIMIT 50")

    def test_where_and_limit_and_offset(self):
        assert parse_where_clause("p.Length > 1000 LIMIT 50 OFFSET 100") == (
            "p.Length > 1000", "LIMIT 50 OFFSET 100"
        )

    def test_limit_at_start(self):
        assert parse_where_clause("LIMIT 100") == (None, "LIMIT 100")

    def test_complex_where(self):
        where, limit = parse_where_clause("p.Lifestyle = 'Lytic' AND p.Length > 50000 LIMIT 100")
        assert where == "p.Lifestyle = 'Lytic' AND p.Length > 50000"
        assert limit == "LIMIT 100"

    def test_whitespace_normalization(self):
        assert parse_where_clause("  p.GC > 0.5   LIMIT   50  ") == ("p.GC > 0.5", "LIMIT 50")

    def test_case_insensitive_limit(self):
        assert parse_where_clause("p.GC > 0.5 limit 50") == ("p.GC > 0.5", "limit 50")

    def test_limit_in_middle_of_where(self):
        # LIMIT should only be recognized as a keyword, not as part of a value
        where, limit = parse_where_clause("p.Name LIKE '%LIMIT%' LIMIT 10")
        assert where == "p.Name LIKE '%LIMIT%'"
        assert limit == "LIMIT 10"


class TestOrderByInWhereClause:
    """``ORDER BY`` must be split off with LIMIT, not left among the conditions.

    Callers wrap the conditions in parentheses to add their own filters (the
    host-evidence filter does), which is invalid SQL around an ``ORDER BY`` —
    so a reproducible subset (``"... ORDER BY pha.Phage_ID LIMIT 8"``) used to
    fail with a parser error as soon as a filter was combined with it.
    """

    def test_order_by_goes_to_the_trailing_clause(self):
        assert parse_where_clause("p.Length > 1000 ORDER BY p.Phage_ID LIMIT 8") == (
            "p.Length > 1000", "ORDER BY p.Phage_ID LIMIT 8")

    def test_order_by_without_limit(self):
        assert parse_where_clause("p.Length > 1000 ORDER BY p.Length DESC") == (
            "p.Length > 1000", "ORDER BY p.Length DESC")

    def test_clause_that_is_only_an_order_by(self):
        assert parse_where_clause("ORDER BY p.Phage_ID") == (None, "ORDER BY p.Phage_ID")

    def test_lowercase_order_by(self):
        assert parse_where_clause("p.GC > 0.5 order by p.GC limit 3") == (
            "p.GC > 0.5", "order by p.GC limit 3")

    def test_conditions_mentioning_order_by_in_a_literal_are_untouched(self):
        where, tail = parse_where_clause("p.Product LIKE '%ORDER BY%' LIMIT 2")
        assert (where, tail) == ("p.Product LIKE '%ORDER BY%'", "LIMIT 2")


class TestComposeResultClause:
    def test_nothing_to_append(self):
        assert compose_result_clause(None) == ""
        assert compose_result_clause(None, None) == ""

    def test_limit_only(self):
        assert compose_result_clause("LIMIT 50") == " LIMIT 50"
        assert compose_result_clause("LIMIT 1000 OFFSET 5000") == " LIMIT 1000 OFFSET 5000"

    def test_order_by_is_kept_and_the_explicit_limit_wins(self):
        assert compose_result_clause("ORDER BY p.Phage_ID LIMIT 50", 8) == " ORDER BY p.Phage_ID LIMIT 8"

    def test_explicit_limit_without_a_clause(self):
        assert compose_result_clause(None, 8) == " LIMIT 8"

    def test_order_by_survives_an_explicit_limit_even_with_no_clause_limit(self):
        assert compose_result_clause("ORDER BY p.GC DESC", 5) == " ORDER BY p.GC DESC LIMIT 5"

    def test_order_by_comes_before_the_limit(self):
        suffix = compose_result_clause("ORDER BY a, b DESC LIMIT 2 OFFSET 4")
        assert suffix == " ORDER BY a, b DESC LIMIT 2 OFFSET 4"

    def test_explicit_limit_keeps_the_clause_offset(self):
        # The REST API always passes a limit; dropping OFFSET made every page
        # come back as the first one.
        assert (compose_result_clause("ORDER BY p.Phage_ID LIMIT 3 OFFSET 6", 3)
                == " ORDER BY p.Phage_ID LIMIT 3 OFFSET 6")
        assert compose_result_clause("LIMIT 50 offset 100", 10) == " LIMIT 10 OFFSET 100"


class TestDefaultOrder:
    """Without ORDER BY, SQL guarantees no row order, and DuckDB really does
    vary it: the same unordered ``LIMIT 4`` over the pair query returned three
    *different sets of phages* in three runs. So ``limit=N`` was an arbitrary
    subset, not a reproducible one."""

    def test_the_default_applies_when_the_caller_gave_no_order(self):
        from pbi.query_utils import PAIR_ROW_ORDER

        assert (compose_result_clause(None, None, default_order=PAIR_ROW_ORDER)
                == f" ORDER BY {PAIR_ROW_ORDER}")
        assert (compose_result_clause(None, 8, default_order=PAIR_ROW_ORDER)
                == f" ORDER BY {PAIR_ROW_ORDER} LIMIT 8")
        assert (compose_result_clause("LIMIT 5", None, default_order=PAIR_ROW_ORDER)
                == f" ORDER BY {PAIR_ROW_ORDER} LIMIT 5")

    def test_a_caller_order_always_wins(self):
        from pbi.query_utils import PAIR_ROW_ORDER

        assert (compose_result_clause("ORDER BY p.GC DESC", 5, default_order=PAIR_ROW_ORDER)
                == " ORDER BY p.GC DESC LIMIT 5")
        assert (compose_result_clause("ORDER BY p.Length LIMIT 3", None, default_order=PAIR_ROW_ORDER)
                == " ORDER BY p.Length LIMIT 3")

    def test_omitting_the_default_keeps_the_old_behaviour(self):
        assert compose_result_clause(None, 8) == " LIMIT 8"
        assert compose_result_clause(None, None) == ""

    def test_every_row_returning_query_asks_for_an_order(self):
        """The point of the fix: no caller may leave the order to chance.

        Checked by source inspection rather than by naming each site, so a new
        query added without a default_order is caught here instead of by a
        notebook producing different numbers on a later run.

        ⚠️ The inspection reads the whole **call**, not the line the call starts
        on. A line-by-line version of this check was disarmed by nothing more
        than wrapping the arguments over two lines, which any formatter will do
        once a call grows - so it reported four accessors that do pass a
        default_order, and would equally have passed one that did not.
        """
        import ast
        import pathlib

        root = pathlib.Path(__file__).parent.parent / "src" / "pbi"
        offenders = []
        for path in sorted(root.glob("*.py")):
            tree = ast.parse(path.read_text(), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
                if name != "compose_result_clause":
                    continue
                keywords = {kw.arg for kw in node.keywords}
                # ``**kwargs`` forwarding appears as arg=None; a positional
                # third argument is the default_order too.
                if (
                    "default_order" not in keywords
                    and None not in keywords
                    and len(node.args) < 3
                ):
                    offenders.append(f"{path.name}:{node.lineno}")

        assert not offenders, (
            "these build a result clause without a deterministic order, so which "
            "rows a LIMIT returns varies between runs: " + ", ".join(offenders)
        )

    def test_the_orders_name_columns_the_queries_project(self):
        """An ORDER BY on a SELECT DISTINCT may only name its own select list,
        so these have to be output column names, not table-qualified ones."""
        from pbi.query_utils import (
            HOST_ROW_ORDER,
            PAIR_ROW_ORDER,
            PHAGE_ROW_ORDER,
            PROTEIN_ROW_ORDER,
        )

        for order in (HOST_ROW_ORDER, PAIR_ROW_ORDER, PHAGE_ROW_ORDER, PROTEIN_ROW_ORDER):
            for column in order.split(","):
                assert "." not in column, (
                    f"{column.strip()!r} is table-qualified; SELECT DISTINCT cannot order by it"
                )


class TestApplyQueryLimit:
    """``limit`` caps a caller's complete query, so it must not collide with a
    LIMIT the caller already wrote — that produced "LIMIT 2 LIMIT 1000"."""

    def test_no_limit_argument_leaves_the_query_alone(self):
        assert apply_query_limit("SELECT Phage_ID FROM fact_phages", None) == (
            "SELECT Phage_ID FROM fact_phages")

    def test_limit_is_appended(self):
        assert apply_query_limit("SELECT Phage_ID FROM fact_phages", 5) == (
            "SELECT Phage_ID FROM fact_phages LIMIT 5")

    def test_an_existing_limit_wins(self):
        query = "SELECT Phage_ID FROM fact_phages ORDER BY Phage_ID LIMIT 2"
        assert apply_query_limit(query, 1000) == query

    def test_an_existing_lowercase_limit_wins(self):
        query = "SELECT Phage_ID FROM fact_phages limit 2"
        assert apply_query_limit(query, 1000) == query

    def test_a_column_named_like_limit_is_not_mistaken_for_one(self):
        query = "SELECT Phage_ID FROM fact_phages WHERE Product = 'LIMITER'"
        assert apply_query_limit(query, 3) == f"{query} LIMIT 3"
