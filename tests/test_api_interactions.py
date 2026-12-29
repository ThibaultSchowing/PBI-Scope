"""The REST endpoints for interactions, conditions, measurements and compounds.

The package readers return an empty frame on a database older than 0.10.0, so a
notebook runs without a try/except. **The API deliberately does not**: it answers
400, because a remote client cannot inspect the schema and an empty 200 is
indistinguishable from "nothing was recorded" - which is the opposite of the
truth. :class:`TestAnOlderBuildAnswers400` is what holds that down, and it
follows the ``host_evidence`` precedent already in ``api/app.py``.

The other load-bearing property is the *scope* of that strictness. ``Metric``,
``Call`` and ``Condition_Type`` are **open vocabularies** - ingestion stores them
as given, because the metric vocabulary genuinely is open (FICI, Bliss, HSA,
Loewe, ZIP, and plenty of published work uses none of them) - so the API must not
validate them, or it would be unable to query data the database holds.
``key_type`` is the one closed vocabulary. See
:class:`TestOnlyTheClosedVocabularyIsValidated`.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from pbi.metadata_queries import MetadataQueriesMixin

from test_interaction_conditions import (  # noqa: E402
    CONTROL_AND_TREATED,
    fresh_db,
    ingest,
    write_source,
)


def _client(conn):
    """A TestClient whose app-level retriever is the metadata mixin.

    The endpoints only use retriever methods and ``retriever.conn``, so the
    mixin over a connection is the whole surface they need.
    """
    from fastapi.testclient import TestClient
    import api.app as app_module

    class _Retriever(MetadataQueriesMixin):
        def __init__(self, connection):
            self.conn = connection
            self._has_host_data = True

    client = TestClient(app_module.app)
    app_module.retriever = _Retriever(conn)
    return client


@pytest.fixture
def served(tmp_path):
    """A control row and a ciprofloxacin row for one pair, ingested and served."""
    conn = fresh_db(tmp_path)
    ingest(conn, write_source(tmp_path / "sources", "lab_pas", CONTROL_AND_TREATED))
    return conn, _client(conn)


@pytest.fixture
def bare(tmp_path):
    """A build from before 0.10.0: none of the new tables exist."""
    conn = duckdb.connect(str(tmp_path / "old.duckdb"))
    conn.execute("CREATE TABLE fact_phages (Phage_ID VARCHAR, Source_DB VARCHAR)")
    return _client(conn)


class TestInteractionsEndpoint:
    def test_both_observations_are_served(self, served):
        _, client = served
        body = client.get("/interactions").json()

        assert body["success"] is True
        assert body["rows"] == 2
        assert {row["interaction"] for row in body["data"]} == {"infection"}
        assert sorted(row["has_condition"] for row in body["data"]) == [False, True]

    def test_has_condition_filters(self, served):
        _, client = served

        assert client.get("/interactions?has_condition=true").json()["rows"] == 1
        assert client.get("/interactions?has_condition=false").json()["rows"] == 1

    def test_each_observation_carries_its_identity(self, served):
        _, client = served
        data = client.get("/interactions").json()["data"]

        identities = {row["Interaction_ID"] for row in data}
        assert len(identities) == 2
        assert all(isinstance(i, str) and i for i in identities)

    def test_the_route_is_advertised(self, served):
        """A client discovers the surface from ``/``, so a new endpoint that is
        not listed there is effectively undocumented."""
        _, client = served
        endpoints = client.get("/").json()["endpoints"]

        for key in (
            "interactions",
            "interaction_conditions",
            "interaction_measurements",
            "interaction_attributes",
            "compounds",
        ):
            assert key in endpoints, key


class TestAConditionedDenialIsServedAsADenial:
    """The regression repaired on the reader side, checked end to end over HTTP.

    A conditioned observation is absent from ``phage_host_associations`` by
    design, so this endpoint is the only way to it. If it reported a
    laboratory-tested non-infection under an antibiotic as asserting an
    interaction, a remote consumer would train on it as a positive.
    """

    @pytest.fixture
    def denial(self, tmp_path):
        rows = [
            {
                "Phage_ID": "T7", "Host_ID": "TD2158",
                "Host_name": "Escherichia coli TD2158",
                "interaction": "infection",
                "Condition_Type": "none", "Agent": "",
            },
            {
                "Phage_ID": "T7", "Host_ID": "TD2158",
                "Host_name": "Escherichia coli TD2158",
                "interaction": "no_infection",
                "Condition_Type": "compound", "Agent": "ciprofloxacin",
                "Dose_Value": "15", "Dose_Unit": "ng/mL",
            },
        ]
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))
        return _client(conn)

    def test_the_denial_is_reported_as_not_asserting(self, denial):
        by_label = {
            row["interaction"]: row["asserts_interaction"]
            for row in denial.get("/interactions").json()["data"]
        }
        assert by_label["no_infection"] is False
        assert by_label["infection"] is True

    def test_filtering_for_denials_returns_only_it(self, denial):
        body = denial.get("/interactions?asserts_interaction=false").json()

        assert body["rows"] == 1
        assert body["data"][0]["interaction"] == "no_infection"
        assert body["data"][0]["has_condition"] is True


class TestConditionsEndpoint:
    def test_the_condition_is_served_with_its_molecule(self, served):
        _, client = served
        body = client.get("/interaction-conditions").json()

        assert body["rows"] == 1
        row = body["data"][0]
        assert row["Agent"] == "ciprofloxacin"
        assert row["InChIKey"] == "MYSWGUAQZAJSOK-UHFFFAOYSA-N"
        assert row["Molecular_Weight"] == pytest.approx(331.34, abs=0.01)

    def test_the_dose_is_served_verbatim_and_normalised(self, served):
        _, client = served
        row = client.get("/interaction-conditions").json()["data"][0]

        assert row["Dose_Value"] == 15.0
        assert row["Dose_Unit"] == "ng/mL"
        assert row["Dose_mg_L"] == pytest.approx(0.015)

    def test_filtering_by_the_resolved_compound(self, served):
        _, client = served
        resp = client.get("/interaction-conditions?compound=MYSWGUAQZAJSOK-UHFFFAOYSA-N")

        assert resp.status_code == 200
        assert resp.json()["rows"] == 1

    def test_filtering_by_agent_and_by_interaction(self, served):
        conn, client = served
        identity = conn.execute(
            "SELECT Interaction_ID FROM private_interaction_conditions"
        ).fetchone()[0]

        assert client.get("/interaction-conditions?agent=CIPROFLOXACIN").json()["rows"] == 1
        assert client.get(
            f"/interaction-conditions?interaction_id={identity}"
        ).json()["rows"] == 1
        assert client.get("/interaction-conditions?interaction_id=nope").json()["rows"] == 0


class TestMeasurementsEndpoint:
    def test_both_measurements_are_served(self, served):
        _, client = served
        body = client.get("/interaction-measurements").json()

        assert body["rows"] == 2
        assert sorted(row["Value"] for row in body["data"]) == [0.62, 0.88]

    def test_dispersion_and_n_are_served(self, served):
        _, client = served
        rows = sorted(
            client.get("/interaction-measurements").json()["data"],
            key=lambda r: r["Value"],
        )
        assert rows[0]["Dispersion"] == pytest.approx(0.19)
        assert rows[0]["Dispersion_Type"] == "SD"
        assert rows[0]["N"] == 497

    def test_summary_only_is_accepted(self, served):
        _, client = served
        resp = client.get("/interaction-measurements?summary_only=true")

        assert resp.status_code == 200
        # Both rows here are summaries: neither carries an Observation_Index.
        assert resp.json()["rows"] == 2


class TestCompoundsEndpoint:
    def test_the_seed_is_served(self, served):
        _, client = served
        body = client.get("/compounds?limit=100").json()

        assert body["rows"] >= 40
        assert {row["Key_Type"] for row in body["data"]} == {"inchikey"}

    def test_used_only_narrows_to_what_the_dataset_refers_to(self, served):
        _, client = served
        body = client.get("/compounds?used_only=true").json()

        assert body["rows"] == 1
        assert body["data"][0]["Compound_Key"] == "MYSWGUAQZAJSOK-UHFFFAOYSA-N"


class TestAttributesEndpoint:
    @pytest.fixture
    def with_extras(self, tmp_path):
        rows = [
            {
                "Phage_ID": "T5", "Host_ID": "MG1655", "Host_name": "E. coli MG1655",
                "interaction": "infection",
                "adsorbed_phages_per_cell": "3.4",
                "notes": "cells filamented before lysis",
            }
        ]
        conn = fresh_db(tmp_path)
        ingest(conn, write_source(tmp_path / "sources", "lab_pas", rows))
        return _client(conn)

    def test_unrecognised_columns_are_served(self, with_extras):
        body = with_extras.get("/interaction-attributes").json()

        assert {row["attribute_key"] for row in body["data"]} == {
            "adsorbed_phages_per_cell",
            "notes",
        }

    def test_numeric_only_serves_the_parsed_number(self, with_extras):
        body = with_extras.get("/interaction-attributes?numeric_only=true").json()

        assert body["rows"] == 1
        assert body["data"][0]["attribute_value_num"] == pytest.approx(3.4)
        assert body["data"][0]["value_type"] == "number"


class TestAnOlderBuildAnswers400:
    """Not an empty 200, which would read as "nothing was recorded".

    MUTATION: drop any ``_require_private_table`` call and the matching test
    sees a 200 with zero rows, which is exactly the confusion the
    ``host_evidence`` precedent exists to prevent.
    """

    @pytest.mark.parametrize(
        "path",
        [
            "/interactions",
            "/interaction-conditions",
            "/interaction-measurements",
            "/interaction-attributes",
            "/compounds",
        ],
    )
    def test_each_endpoint_refuses(self, bare, path):
        resp = bare.get(path)

        assert resp.status_code == 400, path
        assert "0.10.0" in resp.json()["detail"]

    def test_the_message_names_the_table_and_the_remedy(self, bare):
        detail = bare.get("/interaction-conditions").json()["detail"]

        assert "private_interaction_conditions" in detail
        assert "Rebuild" in detail


class TestAPublicOnlyBuildAnswers200:
    """A 0.10.0 build with no private data is not an older build.

    ⚠️ This is the distinction the 400 exists to draw, and it did not hold when
    the endpoints were first written. The pipeline only ingested — and so only
    *created* these tables — when it found a valid private source, so a
    public-only 0.10.0 build had none of them and was refused with a message
    blaming its version. ``ensure_private_tables`` is now called
    unconditionally, so "no conditions are recorded" and "conditions cannot be
    recorded" are finally different answers.

    ⚠️ The tests below build that database by calling
    ``ensure_private_tables`` themselves, so none of them would notice if the
    pipeline stopped calling it: they prove the endpoints answer on such a
    build, not that the pipeline produces one.
    ``test_the_pipeline_creates_them_whether_or_not_a_source_exists`` is the
    one that guards the pipeline, and it reads the script rather than running
    it, because running it needs a full set of merged inputs.
    """

    @pytest.fixture
    def public_only(self, tmp_path):
        """What the pipeline now produces when no private source is present."""
        from pbi.private_data import ensure_private_tables

        conn = duckdb.connect(str(tmp_path / "public.duckdb"))
        conn.execute(
            "CREATE TABLE fact_phages (Phage_ID VARCHAR, Source_DB VARCHAR, source_type VARCHAR)"
        )
        conn.execute("INSERT INTO fact_phages VALUES ('NC_001604', 'RefSeq', 'public')")
        ensure_private_tables(conn)
        return _client(conn)

    @pytest.mark.parametrize(
        "path",
        [
            "/interactions",
            "/interaction-conditions",
            "/interaction-measurements",
            "/interaction-attributes",
            "/compounds",
        ],
    )
    def test_each_endpoint_answers_with_no_rows(self, public_only, path):
        resp = public_only.get(path)

        assert resp.status_code == 200, (path, resp.text[:200])
        assert resp.json()["success"] is True

    def test_the_seed_is_loaded_even_with_no_private_data(self, public_only):
        """``ensure_private_tables`` seeds the compound dimension too, so a user
        who later adds a source gets structure keys rather than name keys."""
        body = public_only.get("/compounds?limit=100").json()

        assert body["rows"] >= 40
        assert {row["Key_Type"] for row in body["data"]} == {"inchikey"}

    def test_used_only_is_empty_rather_than_refused(self, public_only):
        """The conditions table exists and holds nothing, which is the truth."""
        body = public_only.get("/compounds?used_only=true").json()

        assert body["rows"] == 0

    def test_the_pipeline_creates_them_whether_or_not_a_source_exists(self):
        """The invariant the 400 message now rests on.

        ``ingest_private_sources_into_db`` runs only ``if valid_source_dirs``,
        so before 0.10.0 a build with no private data had none of these tables
        and was told it predated 0.10.0 - a statement about its version that was
        false. The fix is that ``create_duckdb.py`` calls
        ``ensure_private_tables`` outside every conditional, which is what this
        asserts: the call exists, and no ``if`` guards it.

        MUTATION: move the call inside the ``if valid_source_dirs:`` block, or
        delete it, and this test fails while every other test in this class
        still passes.
        """
        import ast
        import pathlib

        path = (
            pathlib.Path(__file__).parent.parent
            / "workflow"
            / "scripts"
            / "database"
            / "create_duckdb.py"
        )
        tree = ast.parse(path.read_text(), filename=str(path))

        def calls_it(node):
            return [
                sub
                for sub in ast.walk(node)
                if isinstance(sub, ast.Call)
                and getattr(sub.func, "id", getattr(sub.func, "attr", None))
                == "ensure_private_tables"
            ]

        assert calls_it(tree), (
            f"{path.name} never calls ensure_private_tables, so a build with no "
            "private data has no interaction tables and the API's 400 message "
            "blames its version wrongly"
        )
        guarded = [
            branch.lineno
            for branch in ast.walk(tree)
            if isinstance(branch, ast.If)
            for body in (branch.body, branch.orelse)
            for stmt in body
            if calls_it(stmt)
        ]
        assert not guarded, (
            f"ensure_private_tables is called inside a conditional at "
            f"{path.name}:{guarded}; it must run on every build, or a public-only "
            "build is refused by the API as though it predated 0.10.0"
        )

    def test_used_only_refuses_when_only_the_seed_exists(self, tmp_path):
        """A build carrying the compound seed but no conditions table.

        ``/compounds`` itself can answer there, so the refusal has to be about
        the parameter rather than the endpoint - otherwise a client asking which
        compounds are in use is told, wrongly, that none are.
        """
        conn = duckdb.connect(str(tmp_path / "seedonly.duckdb"))
        conn.execute(
            "CREATE TABLE dim_compound (Compound_Key VARCHAR, Name VARCHAR, Key_Type VARCHAR)"
        )
        conn.execute("INSERT INTO dim_compound VALUES ('K', 'ciprofloxacin', 'inchikey')")
        client = _client(conn)

        assert client.get("/compounds").status_code == 200
        refused = client.get("/compounds?used_only=true")
        assert refused.status_code == 400
        assert "private_interaction_conditions" in refused.json()["detail"]


class TestOnlyTheClosedVocabularyIsValidated:
    """The scope of the strictness, which is as load-bearing as the strictness.

    ``Metric``, ``Call`` and ``Condition_Type`` are stored as given by
    ingestion, so rejecting an unrecognised value would make the API unable to
    query data the database legitimately holds. ``key_type`` is the only one
    ``compound_key()`` constrains, so there an unknown value cannot match
    anything and really is a client error.
    """

    def test_an_unknown_key_type_is_a_400(self, served):
        _, client = served
        resp = client.get("/compounds?key_type=smiles")

        assert resp.status_code == 400
        assert "inchikey" in resp.json()["detail"]

    @pytest.mark.parametrize("value", ["inchikey", "name", "INCHIKEY"])
    def test_the_two_real_key_types_are_accepted(self, served, value):
        _, client = served
        assert client.get(f"/compounds?key_type={value}").status_code == 200

    @pytest.mark.parametrize(
        "path",
        [
            "/interaction-measurements?metric=some_new_metric",
            "/interaction-measurements?call=Bliss_independent",
            "/interaction-conditions?condition_type=osmotic",
        ],
    )
    def test_an_unrecognised_open_vocabulary_value_is_200_with_no_rows(self, served, path):
        """MUTATION: validate any of these against a fixed list and this fails.

        A new metric is the normal case, not an error: the vocabulary is open on
        purpose, and plenty of published work reports no synergy metric at all.
        """
        _, client = served
        resp = client.get(path)

        assert resp.status_code == 200, path
        assert resp.json()["rows"] == 0


class TestTheClientReachesThem:
    """``APIClient`` mirrors the retriever, so code moves between a local build
    and a served one by swapping the object."""

    def test_every_reader_exists_on_the_client_with_the_same_name(self):
        from pbi.api_client import APIClient

        for name in (
            "get_private_interactions",
            "get_interaction_conditions",
            "get_interaction_measurements",
            "get_interaction_attributes",
            "get_compounds",
        ):
            assert hasattr(APIClient, name), name
            assert hasattr(MetadataQueriesMixin, name), name

    def test_the_signatures_agree_on_every_filter(self):
        """A filter the retriever offers and the client does not is a silent
        downgrade: the call succeeds and returns unfiltered rows."""
        import inspect
        from pbi.api_client import APIClient

        for name in (
            "get_private_interactions",
            "get_interaction_conditions",
            "get_interaction_measurements",
            "get_interaction_attributes",
            "get_compounds",
        ):
            local = set(inspect.signature(getattr(MetadataQueriesMixin, name)).parameters)
            served = set(inspect.signature(getattr(APIClient, name)).parameters)
            missing = local - served
            assert not missing, f"{name} is missing {sorted(missing)} on APIClient"
