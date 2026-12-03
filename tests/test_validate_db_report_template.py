"""The database validation report must interpolate its row counts.

The schema section of ``validate_db.generate_html_report`` was a plain string,
so the published report showed ``{results['tables'].get(...)}`` verbatim
instead of numbers. Any string literal that mentions ``{results[`` must be
part of an f-string.
"""

import ast
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "workflow" / "scripts" / "database" / "validate_db.py"


def _plain_strings(tree):
    """String constants that are not part of an f-string."""
    in_fstring = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for value in node.values:
                in_fstring.add(id(value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in in_fstring:
            yield node


def test_no_plain_string_contains_a_results_placeholder():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    offenders = [n.lineno for n in _plain_strings(tree) if "{results[" in n.value]
    assert offenders == [], f"plain strings with {{results[...]}} placeholders at lines {offenders}"


def test_schema_section_states_the_composite_key():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "PK: Phage_ID" not in text
    assert "(Phage_ID, Source_DB)" in text
