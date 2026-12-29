"""A second source about the same strains, referenced rather than copied.

The normal shape of a collaboration: a host-range panel arrives first, the
synergy work follows months later, and the strains are the same strains.
Re-uploading 357 MB of assemblies to say "the same phages, now with meropenem"
is the behaviour these tests exist to remove.

Four properties are load-bearing, and each has its own class:

* **The declaration is read, not inferred.** ``source.yaml`` names the sources a
  source depends on, so the dependency graph can be built without parsing every
  ``metadata.csv``, and a typo in it is caught rather than silently ignored.
* **Discovery is dependency-ordered, not alphabetical.** Today's alphabetical
  order happens to work for ``lab_hostrange`` before ``lab_pas``; it fails for
  ``aaa_synergy`` referencing ``zzz_hostrange``, which is luck, not design.
* **A pointer is per row and per entity.** ``Phage_Source_DB`` completes the
  composite key ``(Phage_ID, Source_DB)`` for the phage, which the interaction's
  own ``Source_DB`` only did while entities and observations shared a source.
  Two laboratories' ``P1``, tested identically, must not share an identity.
* **Removing a referenced source is refused, and changing one is noticed.**
  Otherwise a referrer's rows point at nothing, or are reported fresh while they
  are stale.

⚠️ Every source that owns its entities - which is every source that exists
today - must be unaffected in meaning. ``TestEverySelfContainedSourceIsUnaffected``
is the test that says so, and it is the one to read first if any of this
changes.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from pbi.interaction_id import compute_interaction_id
from pbi.private_data import (
    SOURCE_CONFIG_FILENAME,
    build_private_manifest,
    ingest_private_sources_into_db,
    order_private_sources,
    read_source_references,
    validate_private_roots,
    validate_private_source,
    validate_private_sources,
)

from test_interaction_conditions import fresh_db, frame, write_source


def write_referencing_source(
    root: Path,
    source_db: str,
    rows: list[dict],
    *,
    references: list[str] | None = None,
    public_references: list[str] | None = None,
    own_phages: list[str] | None = None,
    own_hosts: list[str] | None = None,
    config: str | None = None,
) -> Path:
    """Write a source that carries only the sequences it owns.

    ``own_phages``/``own_hosts`` list the identifiers to write locally; ``None``
    writes nothing, which is the referencing case, and a list writes those only,
    which is the mixed case. ``config`` overrides the generated ``source.yaml``
    verbatim, for the malformed cases.
    """
    source = root / source_db
    source.mkdir(parents=True)
    frame_ = pd.DataFrame(rows)
    if "Source_DB" not in frame_.columns:
        frame_["Source_DB"] = source_db
    frame_.to_csv(source / "metadata.csv", index=False)

    if config is not None:
        (source / SOURCE_CONFIG_FILENAME).write_text(config, encoding="utf-8")
    elif references or public_references:
        lines = []
        if references:
            lines.append("references:")
            lines.extend(f"  - {name}" for name in references)
        if public_references:
            lines.append("public_references:")
            lines.extend(f"  - {name}" for name in public_references)
        (source / SOURCE_CONFIG_FILENAME).write_text("\n".join(lines) + "\n", encoding="utf-8")

    if own_phages:
        with open(source / "phage.fasta", "w") as handle:
            for phage_id in own_phages:
                handle.write(f">{phage_id} test phage\nACGTACGTAC\n")
    if own_hosts:
        (source / "hosts").mkdir()
        for host_id in own_hosts:
            (source / "hosts" / f"{host_id}.fna").write_text(
                f">{host_id} test host\nACGTACGTACGTACGT\n", encoding="utf-8"
            )
    return source


def public_build(tmp_path: Path, phages: list[tuple[str, str]] | None = None):
    """A connection shaped like a real build, with public phage rows.

    ⚠️ ``fact_phages`` carries the duplicate-detection columns here, as
    ``create_duckdb.py`` materialises them when it creates the table. Without
    them ``_ensure_duplicate_columns`` adds them inside the ingestion
    transaction, and DuckDB refuses to commit a transaction that both alters a
    table and modifies one another transaction has already written to - which is
    an artefact of a minimal fixture, not of the ingestion.
    """
    import duckdb

    conn = duckdb.connect(str(tmp_path / "public.duckdb"))
    conn.execute(
        """
        CREATE TABLE fact_phages (
            Phage_ID VARCHAR, Source_DB VARCHAR, Length BIGINT, GC_content DOUBLE,
            Taxonomy VARCHAR, Completeness VARCHAR, Host VARCHAR, Lifestyle VARCHAR,
            Cluster VARCHAR, Subcluster VARCHAR, Phage_Source VARCHAR,
            source_type VARCHAR, is_duplicate_of_public BOOLEAN DEFAULT FALSE,
            duplicate_public_id VARCHAR, duplicate_pident DOUBLE, duplicate_qcovs DOUBLE
        )
        """
    )
    for phage_id, source_db in [("P1", "RefSeq")] if phages is None else phages:
        conn.execute(
            "INSERT INTO fact_phages (Phage_ID, Source_DB, source_type) VALUES (?, ?, 'public')",
            [phage_id, source_db],
        )
    return conn


#: The panel that comes first: two phages on one host, tested for infection.
PANEL_ROWS = [
    {"Phage_ID": "P1", "Host_ID": "K1", "Host_name": "Klebsiella pneumoniae K1",
     "interaction": "infection"},
    {"Phage_ID": "P2", "Host_ID": "K1", "Host_name": "Klebsiella pneumoniae K1",
     "interaction": "no_infection"},
]


def synergy_rows(
    owner: str, host_owner: str | None = None, phage_id: str = "P1"
) -> list[dict]:
    """The follow-up: the same pair, now with an antibiotic.

    ``host_owner`` defaults to ``owner``, because the usual case is that both
    entities live in the panel. Passing it separately is how the public-genome
    case is written: a public phage against the laboratory's own strain.
    """
    return [
        {
            "Phage_ID": phage_id, "Host_ID": "K1",
            "Host_name": "Klebsiella pneumoniae K1", "interaction": "infection",
            "Phage_Source_DB": owner,
            "Host_Source_DB": owner if host_owner is None else host_owner,
            "assay": "plaque_assay", "model_system": "in_vitro",
            "Condition_Type": "compound", "Agent": "meropenem",
            "Dose_Value": "0.5", "Dose_Unit": "mg/L",
            "Metric": "plaque_radius_mm", "Value": "0.91", "Unit": "mm",
        }
    ]


class TestDeclaringAReference:
    """``source.yaml``: optional, declared, and checked."""

    def test_a_source_without_the_file_declares_nothing(self, tmp_path):
        source = write_source(tmp_path / "sources", "lab", PANEL_ROWS)
        declared = read_source_references(source)

        assert declared.references == []
        assert declared.public_references == []
        assert declared.errors == []

    def test_the_declared_names_are_read_in_order(self, tmp_path):
        source = write_referencing_source(
            tmp_path / "sources", "lab_pas", synergy_rows("lab_panel"),
            references=["lab_panel", "lab_other"],
        )
        declared = read_source_references(source)

        assert declared.references == ["lab_panel", "lab_other"]
        assert declared.errors == []

    def test_a_public_reference_is_its_own_list(self, tmp_path):
        """A private observation on a public genome is allowed deliberately.

        Keeping it in a separate list is what makes that deliberate: a public
        ``Source_DB`` cannot be resolved against the private root, so folding
        the two lists together would turn "I meant RefSeq" and "I misspelt my
        colleague's directory" into the same declaration.
        """
        source = write_referencing_source(
            tmp_path / "sources", "lab_pas", synergy_rows("RefSeq"),
            public_references=["RefSeq"],
        )
        declared = read_source_references(source)

        assert declared.references == []
        assert declared.public_references == ["RefSeq"]

    def test_a_misspelt_key_is_reported_rather_than_ignored(self, tmp_path):
        """The failure this guards is silent: ``reference:`` instead of
        ``references:`` would leave the source referencing nothing, and the
        error a reader then sees is about a missing ``phage.fasta``."""
        source = write_referencing_source(
            tmp_path / "sources", "lab_pas", synergy_rows("lab_panel"),
            config="reference:\n  - lab_panel\n",
        )
        declared = read_source_references(source)

        assert declared.references == []
        assert any("reference" in message for message in declared.errors), declared

    @pytest.mark.parametrize(
        "name",
        ["../lab_panel", "sub/lab_panel", "/abs/lab_panel"],
    )
    def test_a_reference_is_a_directory_name_not_a_path(self, tmp_path, name):
        source = write_referencing_source(
            tmp_path / "sources", "lab_pas", synergy_rows("lab_panel"),
            config=f"references:\n  - {name}\n",
        )
        declared = read_source_references(source)

        assert declared.errors, f"{name} was accepted"
        assert declared.references == []

    def test_a_source_cannot_reference_itself(self, tmp_path):
        source = write_referencing_source(
            tmp_path / "sources", "lab_pas", synergy_rows("lab_pas"),
            config="references:\n  - lab_pas\n",
        )
        declared = read_source_references(source)

        assert any("itself" in message for message in declared.errors), declared

    def test_a_scalar_where_a_list_belongs_is_an_error(self, tmp_path):
        source = write_referencing_source(
            tmp_path / "sources", "lab_pas", synergy_rows("lab_panel"),
            config="references: lab_panel\n",
        )
        declared = read_source_references(source)

        assert declared.errors, declared

    def test_unparseable_yaml_names_the_file(self, tmp_path):
        source = write_referencing_source(
            tmp_path / "sources", "lab_pas", synergy_rows("lab_panel"),
            config="references:\n  - [unclosed\n",
        )
        declared = read_source_references(source)

        assert any(SOURCE_CONFIG_FILENAME in message for message in declared.errors), declared


class TestDiscoveryIsDependencyOrdered:
    """Alphabetical order is luck; this replaces it with the dependency graph."""

    def test_a_referrer_sorting_first_is_still_ordered_second(self, tmp_path):
        """``aaa`` before ``zzz`` alphabetically, after it by dependency.

        MUTATION: return the sources in name order from
        ``order_private_sources``, keeping its error reporting intact, and four
        tests fail: this one, ``test_a_chain_of_three_is_ordered_through``, and
        both mixed-source tests - the last two because ``lab_mixed`` sorts
        before the ``lab_panel`` it resolves against, so its rows are checked
        against a source that has not been read yet. The ordering is therefore
        load-bearing for validation, not only for tidiness.
        """
        root = tmp_path / "sources"
        write_source(root, "zzz_panel", PANEL_ROWS)
        write_referencing_source(
            root, "aaa_synergy", synergy_rows("zzz_panel"), references=["zzz_panel"]
        )

        ordered, errors = order_private_sources(sorted(root.iterdir()))

        assert errors == []
        assert [path.name for path in ordered] == ["zzz_panel", "aaa_synergy"]

    def test_independent_sources_keep_the_alphabet(self, tmp_path):
        """Ties break alphabetically, so the order stays deterministic."""
        root = tmp_path / "sources"
        for name in ("lab_c", "lab_a", "lab_b"):
            write_source(root, name, PANEL_ROWS)

        ordered, errors = order_private_sources(sorted(root.iterdir()))

        assert errors == []
        assert [path.name for path in ordered] == ["lab_a", "lab_b", "lab_c"]

    def test_a_missing_reference_names_both_sources(self, tmp_path):
        root = tmp_path / "sources"
        write_referencing_source(
            root, "lab_pas", synergy_rows("lab_panel"), references=["lab_panel"]
        )

        ordered, errors = order_private_sources(sorted(root.iterdir()))

        assert errors, "a dangling reference was accepted"
        assert any("lab_pas" in message and "lab_panel" in message for message in errors), errors
        assert [path.name for path in ordered] == ["lab_pas"]

    def test_a_cycle_names_the_sources_involved(self, tmp_path):
        root = tmp_path / "sources"
        write_referencing_source(
            root, "lab_a", synergy_rows("lab_b"), references=["lab_b"]
        )
        write_referencing_source(
            root, "lab_b", synergy_rows("lab_a"), references=["lab_a"]
        )

        ordered, errors = order_private_sources(sorted(root.iterdir()))

        assert errors, "a cycle was accepted"
        joined = " ".join(errors)
        assert "lab_a" in joined and "lab_b" in joined, errors

    def test_a_chain_of_three_is_ordered_through(self, tmp_path):
        root = tmp_path / "sources"
        write_source(root, "c_panel", PANEL_ROWS)
        write_referencing_source(
            root, "b_middle", synergy_rows("c_panel"), references=["c_panel"]
        )
        write_referencing_source(
            root, "a_last", synergy_rows("c_panel"), references=["b_middle", "c_panel"]
        )

        ordered, errors = order_private_sources(sorted(root.iterdir()))

        assert errors == []
        assert [path.name for path in ordered] == ["c_panel", "b_middle", "a_last"]


class TestAReferencingSourceNeedsNoSequences:
    """The point of the whole commit: 357 MB stays where it is."""

    @pytest.fixture
    def two_sources(self, tmp_path):
        root = tmp_path / "sources"
        panel = write_source(root, "lab_panel", PANEL_ROWS)
        pas = write_referencing_source(
            root, "lab_pas", synergy_rows("lab_panel"), references=["lab_panel"]
        )
        return root, panel, pas

    def test_it_validates_with_no_phage_fasta_and_no_hosts(self, two_sources):
        root, _, pas = two_sources
        summary = validate_private_roots([str(root)])

        by_name = {v.source_db: v for v in summary["sources"]}
        assert by_name["lab_pas"].errors == [], by_name["lab_pas"].errors
        assert not (pas / "phage.fasta").exists()
        assert not (pas / "hosts").exists()

    def test_the_same_source_alone_says_to_validate_the_root(self, two_sources):
        """It cannot be judged on its own, and the message has to say so.

        Otherwise the error a reader sees is "Missing required files:
        phage.fasta", which is both true and useless: the file is missing on
        purpose.
        """
        _, _, pas = two_sources
        result = validate_private_source(pas)

        assert result.errors, "a referencing source validated alone"
        assert any("root" in message.lower() for message in result.errors), result.errors
        assert not any("Missing required files" in message for message in result.errors), result.errors

    def test_both_sources_ingest_and_the_phage_is_stored_once(self, two_sources, tmp_path):
        root, _, _ = two_sources
        conn = fresh_db(tmp_path)
        ordered, errors = order_private_sources(sorted(root.iterdir()))
        assert errors == []

        result = ingest_private_sources_into_db(conn, [str(path) for path in ordered])
        assert result["skipped"] == [], result["skipped"]

        phages = frame(conn, "fact_phages")
        assert sorted(phages["Source_DB"].unique()) == ["lab_panel"], (
            "the referencing source must not create a second copy of the phage row"
        )
        interactions = frame(conn, "private_interactions")
        assert sorted(interactions["Source_DB"].unique()) == ["lab_panel", "lab_pas"]

    def test_the_interaction_records_whose_phage_it_is(self, two_sources, tmp_path):
        root, _, _ = two_sources
        conn = fresh_db(tmp_path)
        ordered, _ = order_private_sources(sorted(root.iterdir()))
        ingest_private_sources_into_db(conn, [str(path) for path in ordered])

        row = conn.execute(
            "SELECT Phage_Source_DB, Host_Source_DB, source_type FROM private_interactions "
            "WHERE Source_DB = 'lab_pas'"
        ).fetchone()

        assert row[0] == "lab_panel"
        assert row[1] == "lab_panel"
        assert row[2] == "private"


class TestAMixedSourceAddsItsOwn:
    """A panel that adds isolates to an existing set, which is the third kind."""

    def test_a_local_phage_and_a_referenced_one_both_resolve(self, tmp_path):
        root = tmp_path / "sources"
        write_source(root, "lab_panel", PANEL_ROWS)
        rows = synergy_rows("lab_panel") + [
            {
                "Phage_ID": "P9", "Host_ID": "K1",
                "Host_name": "Klebsiella pneumoniae K1", "interaction": "infection",
                "Phage_Source_DB": "", "Host_Source_DB": "lab_panel",
                "assay": "plaque_assay",
            }
        ]
        write_referencing_source(
            root, "lab_mixed", rows, references=["lab_panel"], own_phages=["P9"]
        )

        summary = validate_private_roots([str(root)])
        by_name = {v.source_db: v for v in summary["sources"]}

        assert by_name["lab_mixed"].errors == [], by_name["lab_mixed"].errors

    def test_the_new_phage_gets_its_own_row(self, tmp_path):
        root = tmp_path / "sources"
        write_source(root, "lab_panel", PANEL_ROWS)
        rows = [
            {
                "Phage_ID": "P9", "Host_ID": "K1",
                "Host_name": "Klebsiella pneumoniae K1", "interaction": "infection",
                "Host_Source_DB": "lab_panel",
            }
        ]
        write_referencing_source(
            root, "lab_mixed", rows, references=["lab_panel"], own_phages=["P9"]
        )
        conn = fresh_db(tmp_path)
        ordered, _ = order_private_sources(sorted(root.iterdir()))
        ingest_private_sources_into_db(conn, [str(path) for path in ordered])

        owners = conn.execute(
            "SELECT Phage_ID, Source_DB FROM fact_phages ORDER BY Phage_ID"
        ).fetchall()

        assert owners == [("P1", "lab_panel"), ("P2", "lab_panel"), ("P9", "lab_mixed")]


class TestAWrongPointerIsAnError:
    """A pointer that resolves to nothing must not pass validation."""

    def test_an_undeclared_source_is_refused(self, tmp_path):
        root = tmp_path / "sources"
        write_source(root, "lab_panel", PANEL_ROWS)
        write_referencing_source(
            root, "lab_pas", synergy_rows("lab_panel"), references=[]
        )

        summary = validate_private_roots([str(root)])
        by_name = {v.source_db: v for v in summary["sources"]}

        assert by_name["lab_pas"].errors, "an undeclared Phage_Source_DB was accepted"
        assert any("lab_panel" in m for m in by_name["lab_pas"].errors), by_name["lab_pas"].errors

    def test_a_declared_source_that_lacks_the_identifier_is_refused(self, tmp_path):
        root = tmp_path / "sources"
        write_source(root, "lab_panel", PANEL_ROWS)
        write_referencing_source(
            root, "lab_pas", synergy_rows("lab_panel", phage_id="P404"),
            references=["lab_panel"],
        )

        summary = validate_private_roots([str(root)])
        by_name = {v.source_db: v for v in summary["sources"]}

        assert any("P404" in m for m in by_name["lab_pas"].errors), by_name["lab_pas"].errors

    def test_a_declared_but_unused_reference_is_a_warning_not_an_error(self, tmp_path):
        """Checkable both ways, and the two are not equally serious: an unused
        declaration is untidy, a used-but-undeclared one is a dangling row."""
        root = tmp_path / "sources"
        write_source(root, "lab_panel", PANEL_ROWS)
        write_source(root, "lab_spare", PANEL_ROWS)
        write_referencing_source(
            root, "lab_pas", synergy_rows("lab_panel"),
            references=["lab_panel", "lab_spare"],
        )

        summary = validate_private_roots([str(root)])
        by_name = {v.source_db: v for v in summary["sources"]}

        assert by_name["lab_pas"].errors == [], by_name["lab_pas"].errors
        assert any("lab_spare" in m for m in by_name["lab_pas"].warnings), by_name["lab_pas"].warnings


class TestTheIdentityDistinguishesTheSourceOfThePhage:
    """The collision the key was completed to prevent, end to end."""

    def test_two_laboratories_p1_tested_identically_differ(self):
        shared = {
            "Source_DB": "lab_pas", "Phage_ID": "P1", "Host_ID": "K1",
            "interaction": "infection", "assay": "plaque_assay",
            "model_system": "in_vitro",
        }
        first = compute_interaction_id({**shared, "Phage_Source_DB": "lab_a",
                                        "Host_Source_DB": "lab_a"})
        second = compute_interaction_id({**shared, "Phage_Source_DB": "lab_b",
                                         "Host_Source_DB": "lab_b"})

        assert first != second

    def test_a_self_contained_source_hashes_as_it_did(self):
        """The default is the row's own source, so nothing already issued moves."""
        row = {
            "Source_DB": "lab", "Phage_ID": "P1", "Host_ID": "K1",
            "interaction": "infection",
        }

        assert compute_interaction_id(row) == compute_interaction_id(
            {**row, "Phage_Source_DB": "lab", "Host_Source_DB": "lab"}
        )


class TestRemovingAReferencedSourceIsRefused:
    """Deleting the panel would orphan the synergies, silently."""

    def test_the_referrer_is_named_in_the_refusal(self, tmp_path):
        root = tmp_path / "sources"
        panel = write_source(root, "lab_panel", PANEL_ROWS)
        write_referencing_source(
            root, "lab_pas", synergy_rows("lab_panel"), references=["lab_panel"]
        )
        conn = fresh_db(tmp_path)
        ordered, _ = order_private_sources(sorted(root.iterdir()))
        ingest_private_sources_into_db(conn, [str(path) for path in ordered])

        # The panel is removed from the private root; the synergy source stays.
        for path in sorted(panel.rglob("*"), reverse=True):
            path.rmdir() if path.is_dir() else path.unlink()
        panel.rmdir()

        result = ingest_private_sources_into_db(conn, [str(root / "lab_pas")])

        refusals = " ".join(result.get("refused", []))
        assert "lab_panel" in refusals and "lab_pas" in refusals, result
        assert conn.execute(
            "SELECT COUNT(*) FROM fact_phages WHERE Source_DB = 'lab_panel'"
        ).fetchone()[0] == 2, "the referenced phages were deleted anyway"


class TestTheFingerprintFollowsTheReference:
    """A referrer reported fresh while its resolved rows are stale."""

    def test_changing_the_referenced_source_changes_the_referrer(self, tmp_path):
        root = tmp_path / "sources"
        panel = write_source(root, "lab_panel", PANEL_ROWS)
        write_referencing_source(
            root, "lab_pas", synergy_rows("lab_panel"), references=["lab_panel"]
        )

        before = {s["source_db"]: s["fingerprint"] for s in build_private_manifest([str(root)])["sources"]}
        with open(panel / "phage.fasta", "a") as handle:
            handle.write(">P3 added later\nACGTACGTAC\n")
        after = {s["source_db"]: s["fingerprint"] for s in build_private_manifest([str(root)])["sources"]}

        assert before["lab_panel"] != after["lab_panel"]
        assert before["lab_pas"] != after["lab_pas"], (
            "the referrer's fingerprint ignored a change to what it resolves against"
        )

    def test_a_self_contained_source_is_unaffected_by_its_neighbour(self, tmp_path):
        root = tmp_path / "sources"
        write_source(root, "lab_a", PANEL_ROWS)
        other = write_source(root, "lab_b", PANEL_ROWS)

        before = {s["source_db"]: s["fingerprint"] for s in build_private_manifest([str(root)])["sources"]}
        with open(other / "phage.fasta", "a") as handle:
            handle.write(">P3 added later\nACGTACGTAC\n")
        after = {s["source_db"]: s["fingerprint"] for s in build_private_manifest([str(root)])["sources"]}

        assert before["lab_a"] == after["lab_a"]


class TestAPublicEntityMayBeReferenced:
    """A laboratory measuring a PhageScope genome against its own strain.

    The realistic layout, and the one these tests use: the phage is public, the
    host is the laboratory's own, so ``hosts/`` is local and only the phage
    points elsewhere.
    """

    def _source(self, root: Path, *, declared: bool = True) -> Path:
        return write_referencing_source(
            root, "lab_pas", synergy_rows("RefSeq", host_owner="lab_pas"),
            public_references=["RefSeq"] if declared else None,
            own_hosts=["K1"],
        )

    def test_a_declared_public_source_resolves(self, tmp_path):
        source = self._source(tmp_path / "sources")

        results = validate_private_sources([source])

        assert results[0].errors == [], results[0].errors

    def test_the_observation_stays_private_whatever_the_entity_is(self, tmp_path):
        """The sequence is public; the measurement is ours. Both are true and
        the row must say so, which is the same honesty rule the host-evidence
        work settled on."""
        source = self._source(tmp_path / "sources")
        conn = public_build(tmp_path)

        result = ingest_private_sources_into_db(conn, [str(source)])
        assert result["skipped"] == [], result["skipped"]

        row = conn.execute(
            "SELECT source_type, Phage_Source_DB FROM private_interactions"
        ).fetchone()
        assert row == ("private", "RefSeq")
        assert conn.execute(
            "SELECT COUNT(*) FROM fact_phages WHERE Phage_ID = 'P1'"
        ).fetchone()[0] == 1, "the public phage was duplicated as a private row"

    def test_a_public_phage_that_is_not_in_the_build_is_refused(self, tmp_path):
        """Validation cannot check it - there is no database yet - so ingestion
        must, or the interaction points at nothing and nothing says so."""
        source = self._source(tmp_path / "sources")
        conn = public_build(tmp_path, phages=[])

        result = ingest_private_sources_into_db(conn, [str(source)])

        assert result["skipped"], "a dangling public pointer was ingested"
        assert any("P1" in str(entry) for entry in result["skipped"]), result["skipped"]

    def test_an_undeclared_public_source_is_still_refused(self, tmp_path):
        """Allowed deliberately means declared; by omission means a typo in a
        colleague's directory name silently becomes 'some public source'."""
        source = self._source(tmp_path / "sources", declared=False)

        results = validate_private_sources([source])

        assert results[0].errors, "an undeclared public reference was accepted"
        assert any("RefSeq" in m for m in results[0].errors), results[0].errors


class TestTheJoinFollowsThePhageNotTheObserver:
    """``phage_host_associations`` joined to ``fact_phages``, across sources.

    ⚠️ This is the December correctness fix inverted. Joining on ``Phage_ID``
    alone produced 41,849 spurious rows, so the join gained ``Source_DB`` - but
    ``Source_DB`` on an association is *who observed*, and once an interaction
    points at a phage held elsewhere, joining on it matches **nothing**. An
    over-count became an under-count, and an under-count is silent.
    """

    @pytest.fixture
    def built(self, tmp_path):
        """Two private sources ingested, then the view rebuilt over them."""
        import importlib.util

        root = tmp_path / "sources"
        write_source(root, "lab_panel", PANEL_ROWS)
        write_referencing_source(
            root, "lab_pas",
            [dict(row, interaction="infection", Condition_Type="", Agent="",
                  Dose_Value="", Dose_Unit="", Metric="", Value="", Unit="")
             for row in synergy_rows("lab_panel")],
            references=["lab_panel"],
        )
        conn = fresh_db(tmp_path)
        ordered, errors = order_private_sources(sorted(root.iterdir()))
        assert errors == []
        result = ingest_private_sources_into_db(conn, [str(path) for path in ordered])
        assert result["skipped"] == [], result["skipped"]

        spec = importlib.util.spec_from_file_location(
            "ref_create_duckdb",
            Path(__file__).parent.parent / "workflow" / "scripts" / "database" / "create_duckdb.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module._create_phage_host_associations_view(conn)
        return conn

    def test_the_association_carries_the_phages_own_source(self, built):
        rows = built.execute(
            "SELECT Source_DB, Phage_Source_DB FROM phage_host_associations "
            "ORDER BY Source_DB"
        ).fetchall()

        assert ("lab_pas", "lab_panel") in rows, rows
        assert ("lab_panel", "lab_panel") in rows, rows

    def test_the_referenced_association_survives_the_join(self, built):
        """MUTATION: join on ``pha.Source_DB`` and this returns one row, not two.

        Nothing errors; the synergy observation simply stops existing for every
        consumer of the view, which is every training path there is.
        """
        from pbi.query_utils import association_phage_join

        joined = built.execute(
            "SELECT pha.Source_DB, p.Source_DB, p.Phage_ID "
            "FROM phage_host_associations pha JOIN fact_phages p ON "
            + association_phage_join(built)
            + " ORDER BY pha.Source_DB"
        ).fetchall()

        assert joined == [
            ("lab_panel", "lab_panel", "P1"),
            ("lab_pas", "lab_panel", "P1"),
        ], joined

    def test_the_join_names_the_phages_column(self, built):
        from pbi.query_utils import association_phage_join

        condition = association_phage_join(built)

        assert "pha.Phage_Source_DB = p.Source_DB" in condition
        assert "pha.Source_DB" not in condition


class TestEverySelfContainedSourceIsUnaffected:
    """⚠️ Read this first if any of the above changes.

    Every source that exists today owns its entities, declares nothing, and must
    keep the meaning it had. ``Phage_Source_DB`` and ``Host_Source_DB`` default
    to the row's own ``Source_DB``, so this is a statement about defaults.
    """

    def test_it_validates_with_no_source_yaml(self, tmp_path):
        source = write_source(tmp_path / "sources", "lab", PANEL_ROWS)
        result = validate_private_source(source)

        assert result.errors == [], result.errors

    def test_phage_fasta_is_still_required_when_nothing_is_declared(self, tmp_path):
        source = write_referencing_source(tmp_path / "sources", "lab", PANEL_ROWS)
        result = validate_private_source(source)

        assert any("phage.fasta" in message for message in result.errors), result.errors

    def test_hosts_are_still_required_unless_every_host_is_unknown(self, tmp_path):
        source = write_referencing_source(
            tmp_path / "sources", "lab", PANEL_ROWS, own_phages=["P1", "P2"]
        )
        result = validate_private_source(source)

        assert any("host" in message.lower() for message in result.errors), result.errors

    def test_the_pair_still_ingests_exactly_as_before(self, tmp_path):
        conn = fresh_db(tmp_path)
        source = write_source(tmp_path / "sources", "lab", PANEL_ROWS)
        result = ingest_private_sources_into_db(conn, [str(source)])

        assert result["skipped"] == [], result["skipped"]
        assert frame(conn, "private_interactions")["Phage_Source_DB"].tolist() == ["lab", "lab"]
