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
    HOST_ROW_ORDER,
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
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return private interaction rows with their own labels.

        ``phage_host_associations`` holds asserted interactions only, so a pair
        a user labelled as a tested non-infection is not there. This is where
        those rows live: one per ``(Phage_ID, Host_ID, Source_DB)`` as supplied,
        with the free-form ``interaction`` label and ``asserts_interaction``
        (False for the labels in ``pbi.private_data.NON_INTERACTION_LABELS``).
        It is the accessor to use for training sets that need laboratory-tested
        negatives rather than sampled ones.

        Args:
            source_db: Keep one private source only.
            interaction: Keep one label only (compared case-insensitively).
            asserts_interaction: True for asserted interactions, False for
                tested non-interactions, None for both.
            limit: Maximum rows.

        Returns:
            DataFrame with ``Phage_ID``, ``Host_ID``, ``Host_name``,
            ``Source_DB``, ``interaction`` and ``asserts_interaction``. Empty
            with those columns when the database holds no private data.
        """
        columns = ["Phage_ID", "Host_ID", "Host_name", "Source_DB", "interaction", "asserts_interaction"]
        if not table_exists(self.conn, "private_interactions"):
            return pd.DataFrame(columns=columns)

        has_flag = table_exists(self.conn, "private_phage_host_associations") and column_exists(
            self.conn, "private_phage_host_associations", "asserts_interaction"
        )
        if has_flag:
            query = """
            SELECT DISTINCT i.Phage_ID, i.Host_ID, i.Host_name, i.Source_DB, i.interaction,
                   COALESCE(a.asserts_interaction, TRUE) AS asserts_interaction
            FROM private_interactions i
            LEFT JOIN private_phage_host_associations a
                   ON a.Phage_ID = i.Phage_ID AND a.Host_ID = i.Host_ID
                  AND a.Source_DB = i.Source_DB
                  AND a.interaction IS NOT DISTINCT FROM i.interaction
            """
        else:
            # Older database: no flag was stored, so every row was an assertion.
            query = """
            SELECT DISTINCT Phage_ID, Host_ID, Host_name, Source_DB, interaction,
                   TRUE AS asserts_interaction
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
        query += " ORDER BY i.Phage_ID, i.Host_ID"

        df = self.conn.execute(query, params).fetchdf()
        if asserts_interaction is not None and not df.empty:
            df = df[df["asserts_interaction"].astype(bool) == asserts_interaction]
        if limit:
            df = df.head(int(limit))
        return df.reset_index(drop=True)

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
