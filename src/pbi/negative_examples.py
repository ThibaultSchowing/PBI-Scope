"""
Negative Example Generator for Machine Learning Training

This module provides utilities to generate negative examples (non-interacting phage-host pairs)
for machine learning training on phage-host interaction prediction.
"""

import pandas as pd
import numpy as np
import logging
from typing import Optional, List
from pbi.query_utils import column_exists, table_exists
from pbi.sequence_retrieval import SequenceRetriever


class NegativeExampleGenerator:
    """
    Generate negative examples (non-interacting phage-host pairs) for ML training.
    
    Strategies:
    1. Random pairing - Random phage + random host (with validation)
    2. Taxonomy-based - Pair phages with phylogenetically distant hosts
    3. GC-content based - Pair phages with hosts having very different GC%
    4. Mixed strategy - Combination of above
    
    Example:
        >>> from pbi import quick_connect
        >>> from pbi.negative_examples import NegativeExampleGenerator
        >>> 
        >>> retriever = quick_connect()
        >>> neg_gen = NegativeExampleGenerator(retriever)
        >>> 
        >>> # Get positive pairs
        >>> positive_pairs = retriever.get_phage_host_pairs(limit=1000)
        >>> 
        >>> # Generate equal number of negatives
        >>> negatives = neg_gen.generate_random_negatives(positive_pairs, ratio=1.0)
    """
    
    def __init__(self,
                 retriever: SequenceRetriever,
                 seed: Optional[int] = None,
                 exclude_known_positives: bool = True):
        """
        Initialize NegativeExampleGenerator

        Args:
            retriever: SequenceRetriever instance with host data
            seed: Seed for the random draws used by every generator. Pass an
                integer for reproducible negative sets; ``None`` (default)
                draws from fresh entropy, so repeated runs differ.
            exclude_known_positives: When True (default), candidate negatives
                are checked against *all* interactions recorded in the
                database, not only the ``positive_pairs`` passed to a
                generator. Set to False to restore the earlier behaviour of
                checking the supplied subset alone.
        """
        if not retriever._has_host_data:
            raise ValueError("SequenceRetriever must have host data - pass host_fasta_path to constructor")

        self.retriever = retriever
        self.conn = retriever.conn
        self.seed = seed
        self._rng = np.random.default_rng(seed)
        self.exclude_known_positives = exclude_known_positives
        self._database_positive_set: Optional[set] = None

        # Cache available phages and hosts
        self._cache_phages_and_hosts()
        
        logging.info(f"✅ NegativeExampleGenerator initialized")
        logging.info(f"   Available phages: {len(self.all_phages):,}")
        logging.info(f"   Available hosts: {len(self.all_hosts):,}")
    
    def _cache_phages_and_hosts(self):
        """
        Cache available phages and hosts from database.

        Both queries are explicitly ordered: seeding the RNG only yields
        reproducible negatives if the frame being sampled is itself in a
        deterministic order, which DuckDB does not guarantee without ORDER BY.
        """
        # Get all phages with metadata - include all columns for consistent dataset
        phage_query = """
        SELECT DISTINCT
            Phage_ID,
            Source_DB as Phage_Source,
            GC_content as Phage_GC,
            Length as Phage_Length,
            Taxonomy as Phage_Taxonomy,
            Completeness as Phage_Completeness,
            Lifestyle as Phage_Lifestyle,
            Cluster as Phage_Cluster,
            Subcluster as Phage_Subcluster
        FROM fact_phages
        WHERE GC_content IS NOT NULL
            AND Length IS NOT NULL
        ORDER BY Phage_ID, Phage_Source
        """
        self.all_phages = self.conn.execute(phage_query).fetchdf()
        
        # Get all hosts with metadata - include all columns for consistent dataset
        host_query = """
        SELECT DISTINCT
            Host_ID,
            Species_Name,
            GC_Content as Host_GC,
            Genome_Length as Host_Length,
            Assembly_Level as Host_Assembly_Level,
            RefSeq_Category as Host_RefSeq_Category
        FROM dim_hosts
        WHERE GC_Content IS NOT NULL
            AND Genome_Length IS NOT NULL
        ORDER BY Host_ID
        """
        self.all_hosts = self.conn.execute(host_query).fetchdf()
        
        logging.info(f"📊 Cached {len(self.all_phages):,} phages and {len(self.all_hosts):,} hosts")
    
    def _resolve_rng(self, seed: Optional[int]) -> np.random.Generator:
        """
        Return the random generator for a call.

        A per-call ``seed`` takes precedence and yields an independent,
        reproducible stream; otherwise the generator-level RNG is reused so
        that successive calls on one instance do not repeat each other.
        """
        if seed is not None:
            return np.random.default_rng(seed)
        return self._rng

    def _get_database_positive_set(self) -> set:
        """
        Every (Phage_ID, Host_ID) interaction recorded in the database.

        Cached after the first call. Returns an empty set (with a warning) if
        the association table is unavailable, so generation degrades to the
        supplied positives rather than failing.

        ⚠️ This is the **exclusion** set, and it is deliberately *wider* than
        the set of pairs a training label would call positive. Two different
        sets, both intentional:

        * the positive set — pairs asserting an interaction with **no
          condition** — is what ``phage_host_associations`` holds and what
          labels a training set;
        * the exclusion set — pairs asserting an interaction under **any**
          condition — is this, because a pair known to interact when the
          bacterium is perturbed is a poor sampled negative even though it has
          not been shown to interact on its own.

        The two differing reads like a bug, which is why it is written down
        here and guarded by a test.
        """
        if self._database_positive_set is None:
            # Deliberately unfiltered: a user training on, e.g., source-provided
            # hosts only must still see predicted associations excluded from
            # the negatives (they are recorded interactions, just weaker
            # evidence). Never add a Host_Evidence filter here.
            try:
                df = self.conn.execute(
                    "SELECT DISTINCT Phage_ID, Host_ID FROM phage_host_associations"
                ).fetchdf()
                self._database_positive_set = set(zip(df['Phage_ID'], df['Host_ID']))
                conditioned = self._get_conditioned_pairs()
                if conditioned:
                    new = conditioned - self._database_positive_set
                    self._database_positive_set |= conditioned
                    logging.info(
                        f"   {len(new):,} further pair(s) interact only under a recorded "
                        f"condition; excluded from negatives, not counted as positives"
                    )
                logging.info(
                    f"   Loaded {len(self._database_positive_set):,} known interactions "
                    f"from the database for negative filtering"
                )
            except Exception as exc:
                logging.warning(
                    f"⚠️  Could not read phage_host_associations ({exc}); "
                    f"falling back to the supplied positive pairs only. "
                    f"Generated negatives may contain true interactions."
                )
                self._database_positive_set = set()
        return self._database_positive_set

    def _get_conditioned_pairs(self) -> set:
        """Pairs asserting an interaction only under a perturbation.

        These are absent from ``phage_host_associations`` by design (see
        :func:`pbi.private_data.ingest_private_sources_into_db`), so without
        this they would be available as sampled negatives — which they are not:
        the phage was observed to clear that host, under conditions.

        Returns an empty set on any database that predates 0.10.0, where the
        table or the ``has_condition`` column does not exist.
        """
        if not table_exists(self.conn, "private_interactions"):
            return set()
        if not column_exists(self.conn, "private_interactions", "has_condition"):
            return set()
        asserts = (
            "AND COALESCE(asserts_interaction, TRUE)"
            if column_exists(self.conn, "private_interactions", "asserts_interaction")
            else ""
        )
        try:
            df = self.conn.execute(
                f"""
                SELECT DISTINCT Phage_ID, Host_ID
                FROM private_interactions
                WHERE COALESCE(has_condition, FALSE)
                  {asserts}
                """
            ).fetchdf()
        except Exception as exc:  # pragma: no cover - catalogue says it exists
            logging.warning(
                f"⚠️  Could not read condition-bearing interactions ({exc}); "
                f"pairs that interact only under a condition may be sampled as negatives."
            )
            return set()
        return set(zip(df["Phage_ID"], df["Host_ID"]))

    def _get_positive_set(self, positive_pairs: pd.DataFrame) -> set:
        """
        Create a set of positive (Phage_ID, Host_ID) tuples for fast lookup.

        Unless ``exclude_known_positives`` was disabled, this is the union of
        the supplied pairs and every interaction in the database. Checking
        only the supplied subset would let genuine interactions that happen to
        be absent from that subset be emitted as negatives.

        Args:
            positive_pairs: DataFrame with Phage_ID and Host_ID columns

        Returns:
            Set of (phage_id, host_id) tuples
        """
        supplied = set(zip(positive_pairs['Phage_ID'], positive_pairs['Host_ID']))
        if not self.exclude_known_positives:
            return supplied
        return supplied | self._get_database_positive_set()
    
    def _build_negative_record(self, phage, host, extra_fields: dict = None) -> dict:
        """
        Build a negative example record with full metadata matching the positive schema.
        
        Args:
            phage: Row from self.all_phages DataFrame
            host: Row from self.all_hosts DataFrame
            extra_fields: Optional dict of additional fields (e.g. GC_Difference)
        
        Returns:
            Dict with all metadata columns and Label=0
        """
        record = {
            'Phage_ID': phage['Phage_ID'],
            'Host_ID': host['Host_ID'],
            'Phage_Source': phage.get('Phage_Source'),
            'Phage_Length': phage.get('Phage_Length'),
            'Phage_GC': phage.get('Phage_GC'),
            'Phage_Taxonomy': phage.get('Phage_Taxonomy'),
            'Phage_Completeness': phage.get('Phage_Completeness'),
            'Phage_Lifestyle': phage.get('Phage_Lifestyle'),
            'Phage_Cluster': phage.get('Phage_Cluster'),
            'Phage_Subcluster': phage.get('Phage_Subcluster'),
            'Species_Name': host.get('Species_Name'),
            'Host_Assembly_Level': host.get('Host_Assembly_Level'),
            'Host_Length': host.get('Host_Length'),
            'Host_GC': host.get('Host_GC'),
            'Host_RefSeq_Category': host.get('Host_RefSeq_Category'),
            'Label': 0,
        }
        if extra_fields:
            record.update(extra_fields)
        return record
    
    def generate_random_negatives(self, 
                                   positive_pairs: pd.DataFrame,
                                   ratio: float = 1.0,
                                   max_attempts: int = 10,
                                   seed: Optional[int] = None) -> pd.DataFrame:
        """
        Generate random negative pairs ensuring they don't exist in positive set.

        Args:
            positive_pairs: DataFrame with Phage_ID and Host_ID columns
            ratio: Ratio of negatives to positives (1.0 = equal numbers)
            max_attempts: Maximum attempts per negative to avoid positives
            seed: Optional per-call seed; overrides the generator-level seed

        Returns:
            DataFrame with negative pairs (Phage_ID, Host_ID, Label=0)
        
        Example:
            >>> positives = retriever.get_phage_host_pairs(limit=100)
            >>> negatives = neg_gen.generate_random_negatives(positives, ratio=1.0)
        """
        logging.info("🎲 Generating random negative examples...")

        rng = self._resolve_rng(seed)
        n_negatives = int(len(positive_pairs) * ratio)
        positive_set = self._get_positive_set(positive_pairs)

        logging.info(f"   Target: {n_negatives:,} negatives from {len(positive_pairs):,} positives")
        logging.info(f"   Positive set size: {len(positive_set):,}")
        
        negatives = []
        attempts = 0
        max_total_attempts = n_negatives * max_attempts
        
        while len(negatives) < n_negatives and attempts < max_total_attempts:
            # Random phage and host
            phage = self.all_phages.sample(n=1, random_state=rng).iloc[0]
            host = self.all_hosts.sample(n=1, random_state=rng).iloc[0]

            pair = (phage['Phage_ID'], host['Host_ID'])

            # Check if this is not a positive pair
            if pair not in positive_set:
                negatives.append(self._build_negative_record(phage, host))
            
            attempts += 1
            
            # Progress update
            if len(negatives) % 100 == 0 and len(negatives) > 0:
                logging.info(f"   Generated {len(negatives):,}/{n_negatives:,} negatives...")
        
        if len(negatives) < n_negatives:
            logging.warning(f"⚠️  Only generated {len(negatives):,}/{n_negatives:,} negatives")
        
        df = pd.DataFrame(negatives)
        logging.info(f"✅ Generated {len(df):,} random negative pairs")
        
        return df
    
    def generate_gc_based_negatives(self,
                                     positive_pairs: pd.DataFrame,
                                     ratio: float = 1.0,
                                     min_gc_difference: float = 20.0,
                                     max_attempts: int = 10,
                                     seed: Optional[int] = None) -> pd.DataFrame:
        """
        Generate negatives by pairing phages with hosts having different GC content.

        This strategy creates biologically plausible negatives by selecting pairs
        where the GC content difference exceeds a threshold, as similar GC content
        is often an indicator of host-phage compatibility.

        .. warning::
            The negative class is *defined* by a GC criterion. Training on
            GC-derived features (``Phage_GC``, ``Host_GC``, ``GC_Difference``,
            ratios thereof) therefore lets a model recover this sampling rule
            instead of biological signal, producing optimistic scores. Either
            withhold GC features here, or use ``generate_random_negatives`` /
            ``generate_taxonomy_based_negatives`` when GC features are wanted.

        Args:
            positive_pairs: DataFrame with Phage_ID and Host_ID columns
            ratio: Ratio of negatives to positives (1.0 = equal numbers)
            min_gc_difference: Minimum GC% difference between phage and host
            max_attempts: Maximum attempts per negative
            seed: Optional per-call seed; overrides the generator-level seed

        Returns:
            DataFrame with negative pairs (Phage_ID, Host_ID, Label=0)
        
        Example:
            >>> # Generate negatives with >20% GC difference
            >>> negatives = neg_gen.generate_gc_based_negatives(
            ...     positives, 
            ...     ratio=1.0, 
            ...     min_gc_difference=20.0
            ... )
        """
        logging.info(f"🧬 Generating GC-based negative examples (min diff: {min_gc_difference}%)...")

        rng = self._resolve_rng(seed)
        n_negatives = int(len(positive_pairs) * ratio)
        positive_set = self._get_positive_set(positive_pairs)

        negatives = []
        attempts = 0
        max_total_attempts = n_negatives * max_attempts
        
        while len(negatives) < n_negatives and attempts < max_total_attempts:
            # Random phage and host
            phage = self.all_phages.sample(n=1, random_state=rng).iloc[0]
            host = self.all_hosts.sample(n=1, random_state=rng).iloc[0]

            pair = (phage['Phage_ID'], host['Host_ID'])

            # Check GC difference
            gc_diff = abs(phage['Phage_GC'] - host['Host_GC'])
            
            # Must not be positive AND have high GC difference
            if pair not in positive_set and gc_diff >= min_gc_difference:
                negatives.append(self._build_negative_record(phage, host, {'GC_Difference': gc_diff}))
            
            attempts += 1
            
            if len(negatives) % 100 == 0 and len(negatives) > 0:
                logging.info(f"   Generated {len(negatives):,}/{n_negatives:,} negatives...")
        
        if len(negatives) < n_negatives:
            logging.warning(f"⚠️  Only generated {len(negatives):,}/{n_negatives:,} GC-based negatives")
        
        df = pd.DataFrame(negatives)
        logging.info(f"✅ Generated {len(df):,} GC-based negative pairs")
        if len(df) > 0:
            logging.info(f"   Mean GC difference: {df['GC_Difference'].mean():.1f}%")
        
        return df
    
    def generate_taxonomy_based_negatives(self,
                                          positive_pairs: pd.DataFrame,
                                          ratio: float = 1.0,
                                          exclude_species: Optional[List[str]] = None,
                                          max_attempts: int = 10,
                                          seed: Optional[int] = None) -> pd.DataFrame:
        """
        Generate negatives by pairing phages with taxonomically distant hosts.
        
        This uses the Species_Name field to avoid pairing phages with hosts
        from the same genus/species as their known hosts.
        
        Args:
            positive_pairs: DataFrame with Phage_ID and Host_ID columns
            ratio: Ratio of negatives to positives
            exclude_species: List of species to exclude (e.g., known hosts)
            max_attempts: Maximum attempts per negative
            seed: Optional per-call seed; overrides the generator-level seed

        Note:
            Exclusions use the ``Species_Name`` field, which upstream is often
            a computational host prediction rather than an observation, so
            this strategy partly inherits the upstream predictor's bias.

        Returns:
            DataFrame with negative pairs (Phage_ID, Host_ID, Label=0)
        
        Example:
            >>> # Generate negatives excluding Escherichia hosts
            >>> negatives = neg_gen.generate_taxonomy_based_negatives(
            ...     positives,
            ...     exclude_species=['Escherichia coli']
            ... )
        """
        logging.info("🌳 Generating taxonomy-based negative examples...")

        rng = self._resolve_rng(seed)
        n_negatives = int(len(positive_pairs) * ratio)
        positive_set = self._get_positive_set(positive_pairs)
        
        # Build exclusion set from positive pairs if not provided
        if exclude_species is None:
            # Get species from positive pairs
            exclude_species = set()
            for _, row in positive_pairs.iterrows():
                # Use parameterized query to prevent SQL injection
                host_info = self.conn.execute(
                    "SELECT Species_Name FROM dim_hosts WHERE Host_ID = ?",
                    [row['Host_ID']]
                ).fetchdf()
                if len(host_info) > 0:
                    exclude_species.add(host_info.iloc[0]['Species_Name'])
        
        logging.info(f"   Excluding {len(exclude_species)} species from negatives")
        
        # Filter hosts not in exclusion list
        available_hosts = self.all_hosts[
            ~self.all_hosts['Species_Name'].isin(exclude_species)
        ]
        
        if len(available_hosts) == 0:
            logging.warning("⚠️  No hosts available after exclusion")
            return pd.DataFrame()
        
        logging.info(f"   Available hosts after exclusion: {len(available_hosts):,}")
        
        negatives = []
        attempts = 0
        max_total_attempts = n_negatives * max_attempts
        
        while len(negatives) < n_negatives and attempts < max_total_attempts:
            phage = self.all_phages.sample(n=1, random_state=rng).iloc[0]
            host = available_hosts.sample(n=1, random_state=rng).iloc[0]
            
            pair = (phage['Phage_ID'], host['Host_ID'])
            
            if pair not in positive_set:
                negatives.append(self._build_negative_record(phage, host))
            
            attempts += 1
            
            if len(negatives) % 100 == 0 and len(negatives) > 0:
                logging.info(f"   Generated {len(negatives):,}/{n_negatives:,} negatives...")
        
        df = pd.DataFrame(negatives)
        logging.info(f"✅ Generated {len(df):,} taxonomy-based negative pairs")
        
        return df
    
    def generate_balanced_dataset(self,
                                  positive_pairs: Optional[pd.DataFrame] = None,
                                  strategy: str = 'mixed',
                                  positive_ratio: float = 0.5,
                                  total_samples: Optional[int] = None,
                                  seed: Optional[int] = 42) -> pd.DataFrame:
        """
        Generate a balanced dataset with positive and negative examples.
        
        Args:
            positive_pairs: DataFrame with positive pairs (if None, queries from database)
            strategy: 'random', 'taxonomy', 'gc', or 'mixed'
            positive_ratio: Ratio of positive examples (0.5 = 50% positive, 50% negative)
            total_samples: Total number of samples (if None, uses all positives)
            seed: Seed for subsampling, negative generation and the final
                shuffle. Defaults to 42 so the whole dataset is reproducible;
                pass None to draw from the generator-level RNG instead.

        Note:
            With ``strategy='gc'`` or ``'mixed'`` part of the negative class is
            defined by a GC-content criterion. See the warning on
            :meth:`generate_gc_based_negatives` before training on GC features.

        Returns:
            DataFrame with Label column (1=positive, 0=negative)
        
        Example:
            >>> # Generate balanced dataset with 50/50 split
            >>> dataset = neg_gen.generate_balanced_dataset(
            ...     strategy='mixed',
            ...     positive_ratio=0.5,
            ...     total_samples=10000
            ... )
        """
        logging.info(f"🔨 Generating balanced dataset (strategy: {strategy}, ratio: {positive_ratio})...")

        # One parent stream for the whole call, then independent child seeds so
        # the sub-generators do not draw identical sequences.
        rng = self._resolve_rng(seed)
        child_seeds = [int(s) for s in rng.integers(0, 2**32 - 1, size=5)]

        # Get positive pairs if not provided
        if positive_pairs is None:
            logging.info("   Fetching positive pairs from database...")
            positive_pairs = self.retriever.get_phage_host_pairs()
        
        # Add label column
        positive_pairs['Label'] = 1
        
        # Determine sample counts
        if total_samples:
            n_positives = int(total_samples * positive_ratio)
            n_negatives = total_samples - n_positives
            
            # Sample positives if we have more than needed
            if len(positive_pairs) > n_positives:
                positive_pairs = positive_pairs.sample(
                    n=n_positives, random_state=np.random.default_rng(child_seeds[0])
                )
        else:
            n_positives = len(positive_pairs)
            n_negatives = int(n_positives * (1 - positive_ratio) / positive_ratio)
        
        logging.info(f"   Target: {n_positives:,} positives, {n_negatives:,} negatives")
        
        # Generate negatives based on strategy
        neg_ratio = n_negatives / len(positive_pairs)
        
        if strategy == 'random':
            negatives = self.generate_random_negatives(
                positive_pairs, ratio=neg_ratio, seed=child_seeds[1])

        elif strategy == 'gc':
            negatives = self.generate_gc_based_negatives(
                positive_pairs, ratio=neg_ratio, seed=child_seeds[2])

        elif strategy == 'taxonomy':
            negatives = self.generate_taxonomy_based_negatives(
                positive_pairs, ratio=neg_ratio, seed=child_seeds[3])

        elif strategy == 'mixed':
            # Mix of all strategies (1/3 each)
            third = neg_ratio / 3.0

            neg_random = self.generate_random_negatives(
                positive_pairs, ratio=third, seed=child_seeds[1])
            neg_gc = self.generate_gc_based_negatives(
                positive_pairs, ratio=third, seed=child_seeds[2])
            neg_tax = self.generate_taxonomy_based_negatives(
                positive_pairs, ratio=third, seed=child_seeds[3])

            negatives = pd.concat([neg_random, neg_gc, neg_tax], ignore_index=True)
        
        else:
            raise ValueError(f"Unknown strategy: {strategy}. Use 'random', 'gc', 'taxonomy', or 'mixed'")
        
        # Combine positives and negatives
        dataset = pd.concat([positive_pairs, negatives], ignore_index=True)
        
        # Shuffle
        dataset = dataset.sample(
            frac=1, random_state=np.random.default_rng(child_seeds[4])
        ).reset_index(drop=True)
        
        # Summary statistics
        pos_count = (dataset['Label'] == 1).sum()
        neg_count = (dataset['Label'] == 0).sum()
        
        logging.info(f"✅ Generated balanced dataset:")
        logging.info(f"   Total samples: {len(dataset):,}")
        logging.info(f"   Positives: {pos_count:,} ({pos_count/len(dataset)*100:.1f}%)")
        logging.info(f"   Negatives: {neg_count:,} ({neg_count/len(dataset)*100:.1f}%)")
        
        return dataset


