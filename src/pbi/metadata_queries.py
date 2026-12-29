"""
metadata_queries.py
===================

DuckDB metadata query methods for SequenceRetriever.

This module provides a mixin class with all metadata query methods.
SequenceRetriever inherits from this mixin to maintain backward compatibility.
"""

from __future__ import annotations

import logging
from typing import Dict, Optional, Sequence

import pandas as pd

from .query_utils import (
    add_host_evidence_filter,
    association_evidence_columns,
    association_phage_join,
    column_exists,
    compose_result_clause,
    parse_where_clause,
    table_exists,
    ATTRIBUTE_ROW_ORDER,
    COMPOUND_ROW_ORDER,
    CONDITION_ROW_ORDER,
    HOST_ROW_ORDER,
    INTERACTION_ROW_ORDER,
    MEASUREMENT_ROW_ORDER,
    PAIR_ROW_ORDER,
    PHAGE_ROW_ORDER,
    PROTEIN_ROW_ORDER,
)


class MetadataQueriesMixin:
    """Mixin providing metadata query methods for SequenceRetriever.

    Requires the following attributes on the host class:
    - conn: DuckDB connection
    - _has_host_data: bool
    - _use_host_mapping: bool
    - _host_count: Optional[int]
    - phage_fasta, protein_fasta, host_fasta: Fasta properties
    - _phage_count, _protein_count: Optional[int]
    - protein_index_state(): "open" | "loading" | "closed"
    """

    def get_stats(self, load_protein_index: bool = False) -> Dict:
        """
        Get database and FASTA statistics.

        Counts the phage index, opening it if it is not open yet: about 1.4 GB
        and a minute on a full build.

        The protein index is **not** counted by default. Doing so used to open
        it, so a one-line overview call allocated about 43 GB and blocked for
        about 17 minutes; ``fasta['proteins']`` is instead ``None`` unless the
        index happens to be open already, and ``fasta['protein_index']`` reports
        ``open`` / ``loading`` / ``closed``. Pass ``load_protein_index=True`` to
        get the count and accept the cost. The database protein count, which is
        the figure most callers actually want, is always present under
        ``database['proteins']``.
        """
        # No blanket wait for the background loader. It used to wait up to 300 s
        # for *all* background loading to finish, including indexes these counts
        # never touch, which inside an async handler meant holding the event loop
        # for five minutes. Each index has its own lock, so asking for one waits
        # for exactly that one and no more.
        _ = self.phage_fasta
        if load_protein_index:
            _ = self.protein_fasta

        protein_index_state = self.protein_index_state()
        if protein_index_state == "open":
            protein_fasta_count = (
                self._protein_count
                if self._protein_count
                else len(self._protein_fasta.keys())
            )
        else:
            protein_fasta_count = None

        stats = {
            'database': {
                'phages': self.conn.execute("SELECT COUNT(*) FROM fact_phages").fetchone()[0],
                'proteins': self.conn.execute("SELECT COUNT(*) FROM dim_proteins").fetchone()[0],
            },
            'fasta': {
                'phages': self._phage_count if self._phage_count else len(self.phage_fasta.keys()),
                'proteins': protein_fasta_count,
                'protein_index': protein_index_state,
            }
        }

        if self._has_host_data:
            try:
                stats['database']['hosts'] = self.conn.execute("SELECT COUNT(*) FROM dim_hosts").fetchone()[0]
                stats['database']['phage_host_associations'] = self.conn.execute(
                    "SELECT COUNT(*) FROM phage_host_associations"
                ).fetchone()[0]

                if self._use_host_mapping:
                    stats['fasta']['hosts'] = self._host_count
                else:
                    _ = self.host_fasta
                    stats['fasta']['hosts'] = self._host_count if self._host_count else len(self.host_fasta.keys())
            except Exception as e:
                logging.warning(f"Host data configured but tables not found. Run host genome workflow first. Error: {e}")
                self._has_host_data = False

        try:
            source_breakdown = self.conn.execute(
                """
                SELECT source_type, Source_DB, COUNT(*) AS count
                FROM fact_phages
                GROUP BY source_type, Source_DB
                ORDER BY source_type, count DESC
                """
            ).fetchdf()
            stats['database']['source_breakdown'] = source_breakdown.to_dict(orient='records')
        except Exception as e:
            logging.debug(f"Could not compute source breakdown stats: {e}")

        logging.info(f"📊 Database Stats:")
        logging.info(f"   Phages: {stats['database']['phages']:,}")
        logging.info(f"   Proteins: {stats['database']['proteins']:,}")
        if 'hosts' in stats['database']:
            logging.info(f"   Hosts: {stats['database']['hosts']:,}")
            if 'phage_host_associations' in stats['database']:
                logging.info(f"   Phage-Host Associations: {stats['database']['phage_host_associations']:,}")

        logging.info(f"📊 FASTA Stats:")
        logging.info(f"   Phages: {stats['fasta']['phages']:,}")
        if stats['fasta']['proteins'] is None:
            logging.info(
                f"   Proteins: not counted (index {stats['fasta']['protein_index']}; "
                "get_stats(load_protein_index=True) counts it, at ~17 min and ~43 GB)"
            )
        else:
            logging.info(f"   Proteins: {stats['fasta']['proteins']:,}")
        if 'hosts' in stats['fasta']:
            logging.info(f"   Hosts: {stats['fasta']['hosts']:,}")

        return stats

    def get_phages(
        self,
        source_type: Optional[str] = None,
        source_db: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return phage metadata with optional provenance filters."""
        filters = []
        params = []
        if source_type:
            filters.append("source_type = ?")
            params.append(source_type)
        if source_db:
            filters.append("Source_DB = ?")
            params.append(source_db)

        query = "SELECT * FROM fact_phages"
        if filters:
            query += " WHERE " + " AND ".join(filters)
        query += " ORDER BY Phage_ID"
        if limit:
            query += f" LIMIT {int(limit)}"

        return self.conn.execute(query, params).fetchdf()

    def get_interactions(
        self,
        source_type: Optional[str] = None,
        source_db: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return phage-host interactions with optional provenance filters."""
        if not self._has_host_data:
            raise ValueError("Host data not available - run host genome download workflow first")

        filters = []
        params = []
        if source_type:
            filters.append("p.source_type = ?")
            params.append(source_type)
        if source_db:
            filters.append("p.Source_DB = ?")
            params.append(source_db)

        query = f"""
        SELECT DISTINCT
            pha.Phage_ID,
            pha.Host_ID,
            p.Source_DB,
            CASE
                WHEN LOWER(TRIM(COALESCE(p.source_type, ''))) = 'private' THEN 'private'
                ELSE 'public'
            END as source_type
        FROM phage_host_associations pha
        JOIN fact_phages p ON {association_phage_join(self.conn)}
        """
        if filters:
            query += " WHERE " + " AND ".join(filters)
        query += " ORDER BY pha.Phage_ID, pha.Host_ID"
        if limit:
            query += f" LIMIT {int(limit)}"

        return self.conn.execute(query, params).fetchdf()

    def get_private_interactions(
        self,
        source_db: Optional[str] = None,
        interaction: Optional[str] = None,
        asserts_interaction: Optional[bool] = None,
        has_condition: Optional[bool] = None,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return private interaction rows with their own labels.

        ``phage_host_associations`` holds asserted interactions only, so a pair
        a user labelled as a tested non-infection is not there. This is where
        those rows live: one per recorded observation, identified by
        ``Interaction_ID``, with the free-form ``interaction`` label and
        ``asserts_interaction`` (False for the labels in
        ``pbi.private_data.NON_INTERACTION_LABELS``). It is the accessor to use
        for training sets that need laboratory-tested negatives rather than
        sampled ones.

        One pair can have several rows here: the same phage and host assayed two
        ways, in two model systems or at two timepoints are two observations.
        ``Interaction_ID`` is what tells them apart, and it is NULL on a
        database written before 0.10.0.

        Args:
            source_db: Keep one private source only.
            interaction: Keep one label only (compared case-insensitively).
            asserts_interaction: True for asserted interactions, False for
                tested non-interactions, None for both.
            has_condition: True for observations made under a perturbation
                (an antibiotic, an inducer), False for plain phage-host tests,
                None for both. A conditioned observation is deliberately absent
                from ``phage_host_associations``, so this is the only way to
                reach one. Always False on a database written before 0.10.0.
            limit: Maximum rows.

        Returns:
            DataFrame with ``Interaction_ID``, ``Phage_ID``, ``Host_ID``,
            ``Host_name``, ``Source_DB``, ``interaction``,
            ``asserts_interaction`` and ``has_condition``. Empty with those
            columns when the database holds no private data.
        """
        columns = [
            "Interaction_ID",
            "Phage_ID",
            "Host_ID",
            "Host_name",
            "Source_DB",
            "interaction",
            "asserts_interaction",
            "has_condition",
        ]
        if not table_exists(self.conn, "private_interactions"):
            return pd.DataFrame(columns=columns)

        # ``DISTINCT`` guards against a join matching more than one row.
        # Selecting the identity alongside it is what keeps two observations of
        # one pair apart: without it they differ in no selected column and
        # ``DISTINCT`` collapses them into one row the caller cannot tell was
        # two. NULL on a database that predates the column, so the frame keeps
        # its shape either way.
        identity = (
            "i.Interaction_ID"
            if column_exists(self.conn, "private_interactions", "Interaction_ID")
            else "NULL AS Interaction_ID"
        )

        # ⚠️ Read from ``private_interactions``, never by joining to
        # ``private_phage_host_associations``.
        #
        # The flag used to live only on the association table, so this method
        # joined to it. Since conditions exist that table holds **condition-free
        # interactions only**, so a conditioned row matches nothing and the old
        # ``COALESCE(a.asserts_interaction, TRUE)`` reported it as asserting an
        # interaction. A laboratory-tested non-infection under an antibiotic
        # would therefore have been served as a positive - exactly the defect
        # the association filter exists to prevent, reintroduced through the
        # reader. The flag is now stored per interaction, so there is no join.
        if column_exists(self.conn, "private_interactions", "asserts_interaction"):
            asserts_sql = "COALESCE(i.asserts_interaction, TRUE) AS asserts_interaction"
        elif table_exists(self.conn, "private_phage_host_associations") and column_exists(
            self.conn, "private_phage_host_associations", "asserts_interaction"
        ):
            # A database written between the flag arriving on the association
            # table and its promotion to the interaction. No conditions can
            # exist on such a build, so the join is still exact there.
            asserts_sql = """(
                SELECT COALESCE(BOOL_OR(a.asserts_interaction), TRUE)
                FROM private_phage_host_associations a
                WHERE a.Phage_ID = i.Phage_ID AND a.Host_ID = i.Host_ID
                  AND a.Source_DB = i.Source_DB
                  AND a.interaction IS NOT DISTINCT FROM i.interaction
            ) AS asserts_interaction"""
        else:
            # Older still: no flag was stored, so every row was an assertion.
            asserts_sql = "TRUE AS asserts_interaction"

        conditioned_sql = (
            "COALESCE(i.has_condition, FALSE) AS has_condition"
            if column_exists(self.conn, "private_interactions", "has_condition")
            else "FALSE AS has_condition"
        )

        query = f"""
        SELECT DISTINCT {identity}, i.Phage_ID, i.Host_ID, i.Host_name, i.Source_DB,
               i.interaction,
               {asserts_sql},
               {conditioned_sql}
        FROM private_interactions i
        """

        filters, params = [], []
        if source_db:
            filters.append("i.Source_DB = ?")
            params.append(source_db)
        if interaction is not None:
            filters.append("LOWER(TRIM(COALESCE(i.interaction, ''))) = LOWER(TRIM(?))")
            params.append(interaction)
        if filters:
            query += " WHERE " + " AND ".join(filters)
        # Interaction_ID last, so two observations of one pair come back in a
        # stable order rather than whichever DuckDB happens to return first.
        # Projected column names, not ``i.``-qualified ones: ``SELECT DISTINCT``
        # may only be ordered by its own select list.
        query += f" ORDER BY {INTERACTION_ROW_ORDER}"

        df = self.conn.execute(query, params).fetchdf()
        if asserts_interaction is not None and not df.empty:
            df = df[df["asserts_interaction"].astype(bool) == asserts_interaction]
        if has_condition is not None and not df.empty:
            df = df[df["has_condition"].astype(bool) == has_condition]
        if limit:
            df = df.head(int(limit))
        return df.reset_index(drop=True)

    # ------------------------------------------------------------------
    # Conditions, measurements and compounds (0.10.0)
    #
    # Three accessors over the tables that record *what was done to the
    # bacterium* and *what was measured*. Each one:
    #
    #   * returns an empty frame with the full column list when the table is
    #     absent, so a caller written against 0.10.0 keeps working on an older
    #     build without a try/except;
    #   * passes ``default_order=`` so that ``limit=N`` is the same N rows twice
    #     running (DuckDB varies row order between connections);
    #   * LEFT-joins anything optional, because an inner join on a partially
    #     populated side looks exactly like a filter working.
    #
    # ``where_clause`` is interpolated, not parameterised, as it is everywhere
    # else in this module: the named arguments are the parameterised path. A
    # ``?`` written into a ``where_clause`` would bind one of their values.
    # ------------------------------------------------------------------

    #: Columns of ``private_interaction_conditions``, in the order returned.
    CONDITION_RESULT_COLUMNS = [
        "Interaction_ID",
        "Condition_Type",
        "Agent",
        "Compound_Key",
        "Compound_Name",
        "InChIKey",
        "Molecular_Weight",
        "Target",
        "Dose_Value",
        "Dose_Unit",
        "Dose_mg_L",
        "Dose_Qualifier",
        "Role",
        "Source_DB",
    ]

    #: Columns of ``private_interaction_measurements``, in the order returned.
    MEASUREMENT_RESULT_COLUMNS = [
        "Interaction_ID",
        "Metric",
        "Metric_Definition",
        "Value",
        "Value_Text",
        "Unit",
        "Dispersion",
        "Dispersion_Type",
        "N",
        "Observation_Index",
        "Applies_To",
        "Call",
        "Threshold_Synergy",
        "Threshold_Antagonism",
        "Readout",
        "Source_DB",
    ]

    def get_interaction_conditions(
        self,
        interaction_id: Optional[str] = None,
        source_db: Optional[str] = None,
        agent: Optional[str] = None,
        compound: Optional[str] = None,
        condition_type: Optional[str] = None,
        where_clause: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return what was applied to the bacterium, per interaction.

        A condition is not necessarily a compound: ``Condition_Type`` is
        ``compound``, ``genetic``, ``physical`` or ``none``, because a host
        induced to filament against an ``mreB`` construct is perturbed too.

        The compound's name, InChIKey and molecular weight are joined in from
        ``dim_compound`` so that a caller reading a dose does not need a second
        query to find out what the agent was. The join is a LEFT join: an agent
        that resolves to no molecule still returns its row.

        Args:
            interaction_id: One interaction only.
            source_db: One private source only.
            agent: Match the agent as written, case-insensitively.
            compound: A ``Compound_Key`` (an InChIKey, or ``name:<slug>``).
                Matches the *resolved* molecule, so it finds rows whatever
                spelling of the name they used - which is the point of
                resolving at all.
            condition_type: ``compound``, ``genetic``, ``physical`` or ``none``.
            where_clause: Extra SQL conditions, optionally with ``ORDER BY`` /
                ``LIMIT``; an explicit order wins over the default.
            limit: Maximum rows.

        Returns:
            DataFrame with :data:`CONDITION_RESULT_COLUMNS`. Empty with those
            columns on a database that has no conditions table.
        """
        if not table_exists(self.conn, "private_interaction_conditions"):
            return pd.DataFrame(columns=self.CONDITION_RESULT_COLUMNS)

        has_compounds = table_exists(self.conn, "dim_compound")
        if has_compounds:
            compound_columns = """
                   d.Name AS Compound_Name,
                   d.InChIKey,
                   d.Molecular_Weight,"""
            compound_join = """
            LEFT JOIN dim_compound d ON d.Compound_Key = c.Compound_Key"""
        else:
            compound_columns = """
                   NULL AS Compound_Name,
                   NULL AS InChIKey,
                   NULL AS Molecular_Weight,"""
            compound_join = ""

        query = f"""
        SELECT c.Interaction_ID,
               c.Condition_Type,
               c.Agent,
               c.Compound_Key,{compound_columns}
               c.Target,
               c.Dose_Value,
               c.Dose_Unit,
               c.Dose_mg_L,
               c.Dose_Qualifier,
               c.Role,
               c.Source_DB
        FROM private_interaction_conditions c{compound_join}
        """

        conditions, trailing = parse_where_clause(where_clause)
        filters = [conditions] if conditions else []
        params: list = []
        if interaction_id:
            filters.append("c.Interaction_ID = ?")
            params.append(interaction_id)
        if source_db:
            filters.append("c.Source_DB = ?")
            params.append(source_db)
        if agent is not None:
            filters.append("LOWER(TRIM(COALESCE(c.Agent, ''))) = LOWER(TRIM(?))")
            params.append(agent)
        if compound:
            filters.append("c.Compound_Key = ?")
            params.append(compound)
        if condition_type is not None:
            filters.append(
                "LOWER(TRIM(COALESCE(c.Condition_Type, ''))) = LOWER(TRIM(?))"
            )
            params.append(condition_type)
        if filters:
            query += " WHERE " + " AND ".join(f"({f})" for f in filters)

        query += compose_result_clause(
            trailing, limit=limit, default_order=CONDITION_ROW_ORDER
        )
        return self.conn.execute(query, params).fetchdf()

    def get_interaction_measurements(
        self,
        interaction_id: Optional[str] = None,
        source_db: Optional[str] = None,
        metric: Optional[str] = None,
        call: Optional[str] = None,
        summary_only: bool = False,
        where_clause: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return what was measured, per interaction.

        The table is long rather than wide, so one interaction can have several
        rows: a plaque radius and a cell length from the same assay are two
        measurements of one observation, not two observations.

        It also holds two kinds of row at once. A **summary** row carries
        ``N``, ``Dispersion`` and ``Dispersion_Type`` and no
        ``Observation_Index``; a **raw** row carries an ``Observation_Index``
        and one value. ``summary_only=True`` keeps the first kind, which is
        what a reader usually wants when a dataset ships both.

        Args:
            interaction_id: One interaction only.
            source_db: One private source only.
            metric: ``plaque_radius_mm``, ``MIC``, ``FICI``, ... The vocabulary
                is open, so this matches as written, case-insensitively.
            call: ``synergy``, ``additive``, ``indifferent``, ``antagonistic``.
                ⚠️ A call is only meaningful beside the threshold that produced
                it - published work does not agree on the cutoffs - so the
                thresholds are returned with it.
            summary_only: Drop rows that carry an ``Observation_Index``.
            where_clause: Extra SQL conditions, optionally with ``ORDER BY`` /
                ``LIMIT``.
            limit: Maximum rows.

        Returns:
            DataFrame with :data:`MEASUREMENT_RESULT_COLUMNS`. Empty with those
            columns on a database that has no measurements table.
        """
        if not table_exists(self.conn, "private_interaction_measurements"):
            return pd.DataFrame(columns=self.MEASUREMENT_RESULT_COLUMNS)

        query = """
        SELECT m.Interaction_ID,
               m.Metric,
               m.Metric_Definition,
               m.Value,
               m.Value_Text,
               m.Unit,
               m.Dispersion,
               m.Dispersion_Type,
               m.N,
               m.Observation_Index,
               m.Applies_To,
               m.Call,
               m.Threshold_Synergy,
               m.Threshold_Antagonism,
               m.Readout,
               m.Source_DB
        FROM private_interaction_measurements m
        """

        conditions, trailing = parse_where_clause(where_clause)
        filters = [conditions] if conditions else []
        params: list = []
        if interaction_id:
            filters.append("m.Interaction_ID = ?")
            params.append(interaction_id)
        if source_db:
            filters.append("m.Source_DB = ?")
            params.append(source_db)
        if metric is not None:
            filters.append("LOWER(TRIM(COALESCE(m.Metric, ''))) = LOWER(TRIM(?))")
            params.append(metric)
        if call is not None:
            filters.append("LOWER(TRIM(COALESCE(m.Call, ''))) = LOWER(TRIM(?))")
            params.append(call)
        if summary_only:
            filters.append("m.Observation_Index IS NULL")
        if filters:
            query += " WHERE " + " AND ".join(f"({f})" for f in filters)

        query += compose_result_clause(
            trailing, limit=limit, default_order=MEASUREMENT_ROW_ORDER
        )
        return self.conn.execute(query, params).fetchdf()

    def get_compounds(
        self,
        compound: Optional[str] = None,
        name: Optional[str] = None,
        key_type: Optional[str] = None,
        used_only: bool = False,
        where_clause: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return the compound dimension.

        A compound is shared rather than private - ciprofloxacin is
        ciprofloxacin, and only a measurement made with it is confidential - so
        this table carries no ``source_type`` and can be handed to a colleague.

        ``Key_Type`` is the column to look at before trusting a join:
        ``inchikey`` means the row is keyed on structure and joins across
        laboratories, ``name`` means it joins only with rows that spelled the
        name the same way.

        Args:
            compound: One ``Compound_Key``.
            name: Match the name, case-insensitively.
            key_type: ``inchikey`` or ``name``. Passing ``name`` is the quickest
                way to see what a build failed to resolve.
            used_only: Keep only compounds some condition actually refers to.
                The shipped seed is loaded whether or not a dataset uses it, so
                without this the answer is mostly the seed.
            where_clause: Extra SQL conditions, optionally with ``ORDER BY`` /
                ``LIMIT``.
            limit: Maximum rows.

        Returns:
            DataFrame of ``dim_compound`` rows. Empty with no columns when the
            database has no compound table, which is the one case a caller must
            handle by checking ``.empty`` rather than a column.
        """
        if not table_exists(self.conn, "dim_compound"):
            return pd.DataFrame()

        query = "SELECT d.* FROM dim_compound d"
        conditions, trailing = parse_where_clause(where_clause)
        filters = [conditions] if conditions else []
        params: list = []
        if compound:
            filters.append("d.Compound_Key = ?")
            params.append(compound)
        if name is not None:
            filters.append("LOWER(TRIM(COALESCE(d.Name, ''))) = LOWER(TRIM(?))")
            params.append(name)
        if key_type is not None:
            filters.append("LOWER(TRIM(COALESCE(d.Key_Type, ''))) = LOWER(TRIM(?))")
            params.append(key_type)
        if used_only:
            if not table_exists(self.conn, "private_interaction_conditions"):
                return pd.DataFrame(columns=[
                    row[1] for row in self.conn.execute(
                        "PRAGMA table_info(dim_compound)"
                    ).fetchall()
                ])
            filters.append(
                "EXISTS (SELECT 1 FROM private_interaction_conditions c "
                "WHERE c.Compound_Key = d.Compound_Key)"
            )
        if filters:
            query += " WHERE " + " AND ".join(f"({f})" for f in filters)

        query += compose_result_clause(
            trailing, limit=limit, default_order=COMPOUND_ROW_ORDER
        )
        return self.conn.execute(query, params).fetchdf()

    #: Columns of ``private_entity_attributes``, in the order returned.
    ATTRIBUTE_RESULT_COLUMNS = [
        "entity_type",
        "entity_id",
        "attribute_key",
        "attribute_value",
        "attribute_value_num",
        "value_type",
        "Source_DB",
    ]

    def get_interaction_attributes(
        self,
        interaction_id: Optional[str] = None,
        source_db: Optional[str] = None,
        attribute_key: Optional[str] = None,
        numeric_only: bool = False,
        where_clause: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return the columns a dataset carried that have no column of their own.

        Every column of a private ``metadata.csv`` that is not one of the
        recognised ones is stored here rather than discarded, one row per
        (interaction, column). It is the escape hatch for a measurement the
        schema does not model, and **this is the first accessor that reads it**:
        before 0.10.0 the table was written and never read back, so a value put
        there was effectively lost.

        Two caveats a caller has to know:

        * ``attribute_value`` is always the text as written. ``value_type`` says
          whether it also parsed as a number, and ``attribute_value_num`` holds
          that number when it did, so an MIC can be compared and ordered. Before
          0.10.0 ``value_type`` was hard-coded ``'string'``.
        * rows are keyed on ``Interaction_ID``. On a database written before
          0.10.0 ``entity_id`` is ``Phage_ID|Host_ID`` instead, which cannot tell
          two observations of one pair apart; such rows are returned as stored,
          so check ``entity_id`` against an identity before joining on it.

        Args:
            interaction_id: One interaction only, matched against ``entity_id``.
            source_db: One private source only.
            attribute_key: One column name only, case-insensitively.
            numeric_only: Keep only rows whose value parsed as a number.
            where_clause: Extra SQL conditions, optionally with ``ORDER BY`` /
                ``LIMIT``.
            limit: Maximum rows.

        Returns:
            DataFrame with :data:`ATTRIBUTE_RESULT_COLUMNS`. Empty with those
            columns when the database has no attributes table.
        """
        if not table_exists(self.conn, "private_entity_attributes"):
            return pd.DataFrame(columns=self.ATTRIBUTE_RESULT_COLUMNS)

        # ``attribute_value_num`` and ``value_type`` both arrived with the
        # typing fix, so name them defensively: an older database has the table
        # without them and would otherwise raise instead of returning its rows.
        numeric_sql = (
            "a.attribute_value_num"
            if column_exists(self.conn, "private_entity_attributes", "attribute_value_num")
            else "NULL AS attribute_value_num"
        )
        type_sql = (
            "a.value_type"
            if column_exists(self.conn, "private_entity_attributes", "value_type")
            else "NULL AS value_type"
        )

        query = f"""
        SELECT a.entity_type,
               a.entity_id,
               a.attribute_key,
               a.attribute_value,
               {numeric_sql},
               {type_sql},
               a.Source_DB
        FROM private_entity_attributes a
        """

        conditions, trailing = parse_where_clause(where_clause)
        filters = [conditions] if conditions else []
        params: list = []
        # The table is generic - ``entity_type`` exists so that phage-level and
        # host-level attributes can be stored in it later - so an accessor named
        # for interactions has to say so. A no-op on every database that exists
        # today, where every row is an interaction; without it, the first commit
        # to store a phage attribute makes this method answer with it, as an
        # interaction attribute, with nothing raising.
        filters.append("a.entity_type = 'interaction'")
        if interaction_id:
            filters.append("a.entity_id = ?")
            params.append(interaction_id)
        if source_db:
            filters.append("a.Source_DB = ?")
            params.append(source_db)
        if attribute_key is not None:
            filters.append(
                "LOWER(TRIM(COALESCE(a.attribute_key, ''))) = LOWER(TRIM(?))"
            )
            params.append(attribute_key)
        if numeric_only:
            # On the value, not on ``value_type``: the column may be absent, and
            # a non-null number is the property the caller actually wants.
            if column_exists(
                self.conn, "private_entity_attributes", "attribute_value_num"
            ):
                filters.append("a.attribute_value_num IS NOT NULL")
            else:
                filters.append("FALSE")
        if filters:
            query += " WHERE " + " AND ".join(f"({f})" for f in filters)

        query += compose_result_clause(
            trailing, limit=limit, default_order=ATTRIBUTE_ROW_ORDER
        )
        return self.conn.execute(query, params).fetchdf()

    def get_pair_ids_only(
        self,
        shuffle: bool = False,
        seed: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return distinct (Phage_ID, Host_ID) pairs without loading sequences."""
        query = "SELECT DISTINCT Phage_ID, Host_ID FROM phage_host_associations"
        if shuffle:
            query += " ORDER BY MD5(Phage_ID || Host_ID)"
        if limit:
            query += f" LIMIT {int(limit)}"
        return self.conn.execute(query).fetchdf()

    def get_phage_metadata(self, where_clause: str = None, limit: Optional[int] = None) -> pd.DataFrame:
        """Get phage metadata from the database."""
        query = """
        SELECT
            Phage_ID,
            Source_DB,
            Length,
            GC_content,
            Taxonomy,
            Completeness,
            Host,
            Lifestyle,
            Cluster,
            Subcluster
        FROM fact_phages
        """

        where_conditions, limit_offset = parse_where_clause(where_clause)

        if where_conditions:
            query += f" WHERE {where_conditions}"

        query += compose_result_clause(limit_offset, limit, default_order=PHAGE_ROW_ORDER)

        logging.info(f"🔍 Querying phage metadata...")
        result = self.conn.execute(query).fetchdf()
        logging.info(f"✅ Retrieved metadata for {len(result):,} phages")
        return result

    def get_host_metadata(self, where_clause: str = None, limit: Optional[int] = None) -> pd.DataFrame:
        """Get host metadata from the database."""
        if not self._has_host_data:
            raise ValueError("Host data not available - run host genome download workflow first")

        query = """
        SELECT
            Host_ID,
            Species_Name,
            Strain_Name,
            Assembly_Accession,
            Assembly_Name,
            Assembly_Level,
            Genome_Length,
            GC_Content,
            RefSeq_Category,
            Download_Date,
            Source
        FROM dim_hosts
        """

        where_conditions, limit_offset = parse_where_clause(where_clause)

        if where_conditions:
            query += f" WHERE {where_conditions}"

        query += compose_result_clause(limit_offset, limit, default_order=HOST_ROW_ORDER)

        logging.info(f"🔍 Querying host metadata...")
        result = self.conn.execute(query).fetchdf()
        logging.info(f"✅ Retrieved metadata for {len(result):,} hosts")
        return result

    def get_phage_host_metadata(
        self,
        where_clause: str = None,
        limit: Optional[int] = None,
        host_evidence: Optional[Sequence[str]] = None,
    ) -> pd.DataFrame:
        """Get combined phage-host metadata for interaction pairs.

        Args:
            where_clause: SQL WHERE fragment (aliases ``pha``, ``p``, ``h``).
            limit: Maximum rows to return.
            host_evidence: Keep only pairs whose upstream host evidence is in
                this list (see :data:`pbi.query_utils.HOST_EVIDENCE_VALUES`),
                e.g. ``["source_provided_unspecified", "private_user_supplied"]``
                to exclude BLAST/DeepHost predictions. ``None`` keeps every pair.
                Requires a database built with host provenance.
        """
        if not self._has_host_data:
            raise ValueError("Host data not available - run host genome download workflow first")

        query = f"""
        SELECT DISTINCT
            pha.Phage_ID,
            pha.Host_ID,
            p.Source_DB as Phage_Source,
            CASE
                WHEN LOWER(TRIM(COALESCE(p.source_type, ''))) = 'private' THEN 'private'
                ELSE 'public'
            END as Phage_Source_Type,
            p.Length as Phage_Length,
            p.GC_content as Phage_GC,
            p.Taxonomy as Phage_Taxonomy,
            p.Completeness as Phage_Completeness,
            p.Lifestyle as Phage_Lifestyle,
            p.Cluster as Phage_Cluster,
            p.Subcluster as Phage_Subcluster,
            h.Species_Name as Host_Species,
            h.Strain_Name as Host_Strain,
            h.Assembly_Accession as Host_Assembly,
            h.Assembly_Level as Host_Assembly_Level,
            h.Genome_Length as Host_Length,
            h.GC_Content as Host_GC,
            h.RefSeq_Category as Host_RefSeq_Category,
            h.Source as Host_Source,
            {association_evidence_columns(self.conn)}
        FROM phage_host_associations pha
        JOIN fact_phages p ON {association_phage_join(self.conn)}
        JOIN dim_hosts h ON pha.Host_ID = h.Host_ID
        """

        where_conditions, limit_offset = parse_where_clause(where_clause)
        where_conditions = add_host_evidence_filter(self.conn, where_conditions, host_evidence)

        if where_conditions:
            query += f" WHERE {where_conditions}"

        query += compose_result_clause(limit_offset, limit, default_order=PAIR_ROW_ORDER)

        logging.info(f"🔍 Querying phage-host metadata...")
        result = self.conn.execute(query).fetchdf()
        logging.info(f"✅ Retrieved metadata for {len(result):,} phage-host pairs")
        return result

    def get_protein_metadata(self, where_clause: str = None, limit: Optional[int] = None) -> pd.DataFrame:
        """Get protein metadata from dim_proteins."""
        query = """
        SELECT
            Protein_ID,
            Phage_ID,
            Source_DB,
            Protein_source,
            Function_prediction_source,
            Start,
            Stop,
            Strand,
            Product,
            Protein_classification
        FROM dim_proteins
        """

        where_conditions, limit_offset = parse_where_clause(where_clause)

        if where_conditions:
            query += f" WHERE {where_conditions}"

        query += compose_result_clause(limit_offset, limit, default_order=PROTEIN_ROW_ORDER)

        logging.info(f"🔍 Querying protein metadata...")
        result = self.conn.execute(query).fetchdf()
        logging.info(f"✅ Retrieved metadata for {len(result):,} proteins")
        return result
