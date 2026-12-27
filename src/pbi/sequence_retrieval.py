"""
sequence_retrieval.py
=====================

SequenceRetriever facade — orchestrates metadata queries, sequence retrieval,
and FASTA loading.

This module is the main entry point for the pbi package. It composes:
- MetadataQueriesMixin (metadata_queries.py) — DuckDB metadata queries
- SequenceOpsMixin (sequence_ops.py) — low-level sequence fetch
- fasta_index.py — FASTA loading and caching
- query_utils.py — SQL query parsing
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Union

import duckdb
import pandas as pd
from pyfaidx import Fasta

from .fasta_index import (
    HostFastaCache,
    PrivatePhageFastaCache,
    _fasta_key_function,
    load_protein_fasta,
)
from .fasta_utils import assemble_genome, get_genome_stats
from .metadata_queries import MetadataQueriesMixin
from .query_utils import (
    add_host_evidence_filter,
    apply_query_limit,
    association_evidence_columns,
    association_phage_join,
    compose_result_clause,
    parse_where_clause,
    PAIR_ROW_ORDER,
)
from .sequence_ops import SequenceOpsMixin

def _normalize_source_type(source_type: Optional[str]) -> str:
    """Normalize source type to canonical public/private labels."""
    normalized = str(source_type).strip().lower() if source_type is not None else ""
    return "private" if normalized == "private" else "public"


def _normalize_source_db(source_db: Optional[object]) -> Optional[str]:
    """Normalize source DB labels and discard empty/NaN-like values."""
    if source_db is None:
        return None
    normalized = str(source_db).strip()
    if not normalized or normalized.lower() == "nan":
        return None
    return normalized


class SequenceRetriever(MetadataQueriesMixin, SequenceOpsMixin):
    """
    Retrieve sequences from indexed FASTA files based on DuckDB queries.

    Features:
    - Lazy loading with background thread support
    - Query-based sequence retrieval from DuckDB
    - Direct ID-based retrieval
    - Batch processing support
    - Memory-efficient streaming

    This is a facade that composes MetadataQueriesMixin and SequenceOpsMixin.
    """

    def __init__(self, db_path: str, phage_fasta_path: str, protein_fasta_path: str,
                 host_fasta_path: Optional[str] = None, host_mapping_path: Optional[str] = None,
                 private_phage_mapping_path: Optional[str] = None,
                 preload: bool = True,
                 preload_proteins: bool = False):
        """
        Initialize SequenceRetriever with lazy FASTA loading.

        Args:
            db_path: Path to DuckDB database
            phage_fasta_path: Path to indexed phage FASTA file (public sequences only)
            protein_fasta_path: Path to indexed protein FASTA file
            host_fasta_path: Path to indexed host FASTA file (DEPRECATED - use host_mapping_path)
            host_mapping_path: Path to JSON mapping file for individual host FASTA files
            private_phage_mapping_path: Path to JSON mapping ``source_db → phage.fasta`` for
                private datasets.
            preload: If True, load the phage (and host) index in a background
                thread (default: True). The protein index is **not** included.
            preload_proteins: If True, the background thread also opens the
                protein index. Off by default: on a full build that index holds
                about 43 GB of RAM and takes about 17 minutes, which no caller
                should pay for unless it asks for a protein sequence. Turn it on
                for a long batch job that will certainly need it, so the cost is
                paid up front instead of inside the first request.
        """
        if not Path(db_path).exists():
            raise FileNotFoundError(f"Database not found: {db_path}")
        if not Path(phage_fasta_path).exists():
            raise FileNotFoundError(f"Phage FASTA not found: {phage_fasta_path}")
        if not Path(protein_fasta_path).exists():
            raise FileNotFoundError(f"Protein FASTA not found: {protein_fasta_path}")

        phage_index = Path(str(phage_fasta_path) + '.fai')
        protein_index = Path(str(protein_fasta_path) + '.fai')

        logging.info(f"📂 Checking FASTA index files:")
        logging.info(f"   Phage index: {phage_index.exists()} ({phage_index.stat().st_size / 1024:.1f} KB)")
        logging.info(f"   Protein index: {protein_index.exists()} ({protein_index.stat().st_size / 1024:.1f} KB)")

        if not phage_index.exists():
            raise FileNotFoundError(f"Phage FASTA index not found: {phage_index}")
        if not protein_index.exists():
            raise FileNotFoundError(f"Protein FASTA index not found: {protein_index}")

        # Initialize private phage mapping
        self._private_phage_mapping: Optional[Dict[str, str]] = None
        self._private_phage_source_lookup: Dict[str, str] = {}
        self._private_phage_fasta_cache = PrivatePhageFastaCache()

        if private_phage_mapping_path:
            _ppm = Path(private_phage_mapping_path)
            if _ppm.exists():
                with _ppm.open("r") as _f:
                    self._private_phage_mapping = json.load(_f)
                for _source_key in self._private_phage_mapping.keys():
                    _normalized_source = _normalize_source_db(_source_key)
                    if _normalized_source:
                        _norm_key = _normalized_source.lower()
                        _existing = self._private_phage_source_lookup.get(_norm_key)
                        if _existing is not None and _existing != _source_key:
                            logging.warning(
                                "⚠️ Duplicate normalized private source key '%s' for '%s' and '%s'; using '%s'",
                                _norm_key, _existing, _source_key, _existing,
                            )
                        else:
                            self._private_phage_source_lookup[_norm_key] = _source_key
                logging.info(
                    f"📂 Loaded private phage mapping for "
                    f"{len(self._private_phage_mapping)} sources: {list(self._private_phage_mapping.keys())}"
                )
            else:
                logging.debug(f"Private phage mapping not found: {private_phage_mapping_path}")

        # Initialize host data handling
        self._host_fasta_path = host_fasta_path
        self._host_mapping_path = host_mapping_path
        self._host_mapping = None
        self._host_fasta_cache = HostFastaCache()
        self._host_fasta = None
        self._host_lock = threading.Lock()
        self._host_count = None
        self._has_host_data = False
        self._use_host_mapping = False
        # Hosts already warned about contig_mode="first" truncation.
        self._truncation_warned: set = set()

        if host_mapping_path:
            if Path(host_mapping_path).exists():
                logging.info(f"📂 Using host mapping file: {host_mapping_path}")
                self._has_host_data = True
                self._use_host_mapping = True
                with open(host_mapping_path, 'r') as f:
                    self._host_mapping = json.load(f)
                self._host_count = len(self._host_mapping)
                logging.info(f"   Loaded mapping for {self._host_count} hosts")
            else:
                logging.warning(f"⚠️  Host mapping file not found: {host_mapping_path}")
        elif host_fasta_path:
            if Path(host_fasta_path).exists():
                host_index = Path(str(host_fasta_path) + '.fai')
                if host_index.exists():
                    logging.info(f"   Host index: {host_index.exists()} ({host_index.stat().st_size / 1024:.1f} KB)")
                    self._has_host_data = True
                else:
                    logging.warning(f"⚠️  Host FASTA index not found: {host_index}")
            else:
                logging.warning(f"⚠️  Host FASTA not found: {host_fasta_path}")

        # Initialize database connection
        logging.info(f"📂 Connecting to database: {db_path}")
        self.conn = duckdb.connect(db_path, read_only=True)

        # Store paths for lazy loading
        self._phage_fasta_path = phage_fasta_path
        self._protein_fasta_path = protein_fasta_path

        # Lazy-loaded FASTA objects
        self._phage_fasta = None
        self._protein_fasta = None

        # Thread synchronization
        self._phage_lock = threading.Lock()
        self._protein_lock = threading.Lock()
        self._loading_complete = threading.Event()
        # Guards request_protein_index(): one background loader at a time.
        self._protein_request_lock = threading.Lock()
        self._protein_load_thread: Optional[threading.Thread] = None

        # Stats
        self._phage_count = None
        self._protein_count = None

        self._preload_proteins = preload_proteins

        if preload:
            what = "phage + protein" if preload_proteins else "phage"
            logging.info(f"🔄 Starting background FASTA loading ({what})...")
            self._load_thread = threading.Thread(target=self._preload_fasta, daemon=True)
            self._load_thread.start()
            logging.info("✅ Initialization complete (FASTA loading in background)")
        else:
            logging.info("✅ Initialization complete (FASTA files will load on first use)")

        if not preload_proteins:
            logging.info(
                "   ℹ️  The protein index is not being loaded. It opens on the first "
                "protein sequence request, which costs about 17 minutes and 43 GB of "
                "RAM on a full build. Protein *metadata* queries do not touch it."
            )

    def _preload_fasta(self):
        """Background task to load FASTA files."""
        start_total = time.time()

        try:
            logging.info(f"🔄 [Background] Loading phage FASTA: {self._phage_fasta_path}")
            start = time.time()

            with self._phage_lock:
                self._phage_fasta = Fasta(
                    self._phage_fasta_path,
                    rebuild=False,
                    key_function=_fasta_key_function
                )
                self._phage_count = len(self._phage_fasta.keys())

            elapsed = time.time() - start
            logging.info(f"   ✅ Phage FASTA loaded in {elapsed:.2f}s ({self._phage_count:,} sequences)")

            if self._preload_proteins:
                self._load_protein_index(reason="requested at construction")
            else:
                logging.info(
                    "   ⏭️  Skipping the protein FASTA; it opens on first protein "
                    "sequence request (preload_proteins=True loads it here instead)"
                )

            if self._has_host_data and self._host_fasta_path and not self._use_host_mapping:
                logging.info(f"🔄 [Background] Loading host FASTA: {self._host_fasta_path}")
                start = time.time()

                with self._host_lock:
                    self._host_fasta = Fasta(
                        self._host_fasta_path,
                        rebuild=False,
                        key_function=_fasta_key_function
                    )
                    self._host_count = len(self._host_fasta.keys())

                elapsed = time.time() - start
                logging.info(f"   ✅ Host FASTA loaded in {elapsed:.2f}s ({self._host_count:,} sequences)")
            elif self._use_host_mapping:
                logging.info(f"   ℹ️  Using on-demand loading for {self._host_count:,} individual host files")

            total_elapsed = time.time() - start_total
            what = "All FASTA files" if self._preload_proteins else "Background FASTA loading"
            logging.info(f"🎉 {what} finished in {total_elapsed:.2f}s")

        except Exception as e:
            logging.exception("❌ Error loading FASTA files")

        finally:
            self._loading_complete.set()

    @property
    def phage_fasta(self):
        """Get phage FASTA, loading if necessary."""
        if self._phage_fasta is None:
            with self._phage_lock:
                if self._phage_fasta is None:
                    logging.info(f"📂 Loading phage FASTA on-demand: {self._phage_fasta_path}")
                    start = time.time()
                    self._phage_fasta = Fasta(
                        self._phage_fasta_path,
                        rebuild=False,
                        key_function=_fasta_key_function
                    )
                    elapsed = time.time() - start
                    logging.info(f"   ✅ Loaded in {elapsed:.2f}s")
        return self._phage_fasta

    def _warn_protein_index_cost(self) -> None:
        """Say what the protein index costs, at the moment it is about to be paid.

        Documenting the figure is not enough: a notebook cell that looks like
        every other retrieval call silently allocates about 43 GB and sits for
        about a quarter of an hour. Anyone who did not mean to ask for that
        should be able to interrupt before it happens, so this is logged at
        WARNING, which reaches stderr even when no handler is configured.
        """
        index_note = ""
        try:
            index_size = Path(str(self._protein_fasta_path) + ".fai").stat().st_size
            index_note = f"\n    Index file: {self._protein_fasta_path}.fai ({index_size / 1e9:.1f} GB)"
        except OSError:
            pass
        logging.warning(
            "⚠️  Opening the protein sequence index — the expensive one.\n"
            "    On a full 26-source build this takes about 17 minutes and holds "
            "about 43 GB of RAM (70.5 million entries), and it stays resident for "
            "the life of this retriever. The phage index, for comparison, is about "
            "1.4 GB and one minute."
            f"{index_note}\n"
            "    If you did not mean to load it, interrupt now. Protein *metadata* "
            "(get_protein_metadata, dim_proteins) needs no index, and the REST API "
            "keeps one copy in one process for everyone."
        )

    def _load_protein_index(self, reason: str = "") -> None:
        """Open the protein index, warning first. Caller must not hold the lock."""
        with self._protein_lock:
            if self._protein_fasta is not None:
                return
            self._warn_protein_index_cost()
            suffix = f" ({reason})" if reason else ""
            logging.info(f"📂 Loading protein FASTA: {self._protein_fasta_path}{suffix}")
            start = time.time()
            fasta = load_protein_fasta(self._protein_fasta_path)
            count = len(fasta.keys())
            self._protein_fasta = fasta
            self._protein_count = count
            elapsed = time.time() - start
            logging.info(
                f"   ✅ Protein FASTA loaded in {elapsed:.2f}s ({count:,} sequences)"
            )

    @property
    def protein_fasta(self):
        """Get protein FASTA, loading it on first use.

        Loading blocks for about 17 minutes on a full build and the warning
        explaining that is emitted before the load starts, not after. A server
        that cannot block should call :meth:`request_protein_index` instead.
        """
        if self._protein_fasta is None:
            self._load_protein_index(reason="first protein sequence request")
        return self._protein_fasta

    def protein_index_state(self) -> str:
        """``"open"``, ``"loading"`` or ``"closed"`` — never triggers a load.

        Reports ``"closed"`` while another thread is inside a *blocking*
        :attr:`protein_fasta` call, because a lock cannot be asked whether it is
        held without taking it. The only consequence is that
        :meth:`request_protein_index` may start a second loader, which blocks on
        the same lock and returns as soon as it sees the index already open.
        """
        if self._protein_fasta is not None:
            return "open"
        thread = self._protein_load_thread
        if thread is not None and thread.is_alive():
            return "loading"
        if (
            self._preload_proteins
            and hasattr(self, "_load_thread")
            and self._load_thread.is_alive()
        ):
            return "loading"
        return "closed"

    def request_protein_index(self) -> bool:
        """Make sure the protein index is open or opening, without blocking.

        Returns True only if it is already open. Otherwise a background load is
        started (at most one at a time) and False is returned straight away, so
        an async server can answer 503 with ``Retry-After`` rather than holding
        its event loop for the ~17 minutes the load takes on a full build.
        """
        if self._protein_fasta is not None:
            return True
        with self._protein_request_lock:
            if self._protein_fasta is not None:
                return True
            if self.protein_index_state() == "loading":
                return False
            self._protein_load_thread = threading.Thread(
                target=self._load_protein_index,
                kwargs={"reason": "background load requested"},
                daemon=True,
            )
            self._protein_load_thread.start()
        return False

    @property
    def host_fasta(self):
        """
        Get host FASTA, loading if necessary.

        DEPRECATED: Use get_host_sequence() instead for individual host access.
        """
        if not self._has_host_data:
            raise ValueError("Host FASTA not configured - pass host_fasta_path or host_mapping_path to __init__")

        if self._use_host_mapping:
            raise ValueError(
                "Direct access to host_fasta is not available when using host_mapping_path. "
                "Use get_host_sequence(host_id) method instead to load individual host files on-demand."
            )

        if self._host_fasta is None:
            with self._host_lock:
                if self._host_fasta is None:
                    logging.info(f"📂 Loading host FASTA on-demand: {self._host_fasta_path}")
                    start = time.time()
                    self._host_fasta = Fasta(
                        self._host_fasta_path,
                        rebuild=False,
                        key_function=_fasta_key_function
                    )
                    elapsed = time.time() - start
                    logging.info(f"   ✅ Loaded in {elapsed:.2f}s")
        return self._host_fasta

    def _get_host_fasta_for_id(self, host_id: str) -> Fasta:
        """Get Fasta object for a specific host ID (used in mapping mode)."""
        if not self._use_host_mapping:
            raise RuntimeError("This method is only for host mapping mode")

        if host_id not in self._host_mapping:
            raise KeyError(f"Host ID '{host_id}' not found in mapping")

        fasta_path = self._host_mapping[host_id]
        return self._host_fasta_cache.get(host_id, fasta_path, path_resolver=self._resolve_host_fasta_path)

    def _resolve_host_fasta_path(self, host_id: str, mapped_path: str) -> str:
        """Resolve host FASTA path from mapping, with fallback search for stale paths."""
        path = Path(mapped_path)
        if path.exists():
            return str(path)

        if not path.is_absolute():
            cwd_candidate = Path.cwd() / path
            if cwd_candidate.exists():
                return str(cwd_candidate)

        candidate_roots = []
        env_private_root = os.getenv("PBI_PRIVATE_DATA_DIR")
        if env_private_root:
            candidate_roots.append(Path(env_private_root))
        candidate_roots.extend([
            Path("/private-data"),
            Path(__file__).resolve().parents[2] / "private_data",
            Path.cwd() / "private_data",
        ])

        expected_source = None
        if len(path.parts) >= 3 and path.parent.name == "hosts":
            expected_source = path.parent.parent.name or None

        seen = set()
        for root in candidate_roots:
            root_str = str(root.expanduser().resolve(strict=False))
            if root_str in seen:
                continue
            seen.add(root_str)
            if not root.exists():
                continue
            if root.is_file():
                continue

            matches = []
            if expected_source:
                preferred = root / expected_source / "hosts" / path.name
                if preferred.exists():
                    matches.append(preferred)

            if not matches:
                for source_dir in sorted(
                    (p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")),
                    key=lambda p: p.name,
                ):
                    candidate = source_dir / "hosts" / path.name
                    if candidate.exists():
                        matches.append(candidate)

            if not matches:
                matches = sorted(root.glob(f"*/hosts/{path.name}"))

            if matches:
                resolved = matches[0]
                logging.warning(
                    "⚠️ Resolved missing host mapping path for %s: %s -> %s",
                    host_id, mapped_path, resolved,
                )
                self._host_mapping[host_id] = str(resolved)
                return str(resolved)

        return mapped_path

    def _resolve_private_phage_fasta_path(self, source_db: str, mapped_path: str) -> str:
        """Resolve private phage FASTA path from mapping, with fallback for stale mounts."""
        path = Path(mapped_path)
        if path.exists():
            return str(path)

        if not path.is_absolute():
            cwd_candidate = Path.cwd() / path
            if cwd_candidate.exists():
                return str(cwd_candidate)

        candidate_roots = []
        env_private_root = os.getenv("PBI_PRIVATE_DATA_DIR")
        if env_private_root:
            candidate_roots.append(Path(env_private_root))
        candidate_roots.extend([
            Path("/private-data"),
            Path(__file__).resolve().parents[2] / "private_data",
            Path.cwd() / "private_data",
        ])

        seen = set()
        for root in candidate_roots:
            root_str = str(root.expanduser().absolute())
            if root_str in seen:
                continue
            seen.add(root_str)
            if not root.exists() or not root.is_dir():
                continue

            matches = []
            mapped_norm = path.as_posix()
            private_data_prefix = "/private-data/"
            if private_data_prefix in mapped_norm:
                remapped_suffix = mapped_norm.split(private_data_prefix, 1)[1]
                remapped = root / Path(remapped_suffix)
                if remapped.exists():
                    matches.append(remapped)

            preferred = root / source_db / "phage.fasta"
            if preferred.exists():
                matches.append(preferred)

            intermediate = root / "private_phage_genomes_intermediate" / source_db / "phage.fasta"
            if intermediate.exists():
                matches.append(intermediate)

            if not matches:
                for candidate in sorted(root.glob(f"*/{source_db}/phage.fasta")):
                    try:
                        relative_parts = candidate.relative_to(root).parts
                    except ValueError:
                        continue
                    if any(part.startswith(".") for part in relative_parts):
                        continue
                    matches.append(candidate)
                    break

            if matches:
                resolved = matches[0]
                logging.warning(
                    "⚠️ Resolved missing private phage mapping path for source %s: %s -> %s",
                    source_db, mapped_path, resolved,
                )
                self._private_phage_mapping[source_db] = str(resolved)
                return str(resolved)

        return mapped_path

    def _resolve_private_source_db(self, source_db: Optional[object]) -> Optional[str]:
        """Resolve a DB-provided source label to a canonical private mapping key."""
        normalized_source = _normalize_source_db(source_db)
        if normalized_source is None or not self._private_phage_mapping:
            return None
        if normalized_source in self._private_phage_mapping:
            return normalized_source
        return self._private_phage_source_lookup.get(normalized_source.lower())

    def _get_private_phage_fasta(self, source_db: str) -> Fasta:
        """
        Load (and LRU-cache) the phage FASTA for a private source.

        Private phage FASTAs live in per-source directories under
        ``private_phage_genomes_intermediate/<source_db>/phage.fasta``.
        """
        resolved_source_db = self._resolve_private_source_db(source_db)
        if (
            self._private_phage_mapping is None
            or resolved_source_db is None
            or resolved_source_db not in self._private_phage_mapping
        ):
            raise KeyError(f"Private phage source '{source_db}' not found in private_phage_mapping")

        fasta_path = self._private_phage_mapping[resolved_source_db]
        return self._private_phage_fasta_cache.get(
            resolved_source_db, fasta_path,
            path_resolver=self._resolve_private_phage_fasta_path,
        )

    def _warn_if_truncated(self, host_id: str, fasta_obj) -> None:
        """Say so when ``contig_mode="first"`` returns a fraction of a genome.

        ``"first"`` yields the longest contig, which is the whole genome for a
        complete assembly — most public host genomes — and so was silent. On a
        draft assembly it is not: over the 200 draft assemblies of an external
        laboratory dataset the longest contig is a median 10.6% of the genome.
        Warned once per host per process, because the streaming dataset asks
        for the same host thousands of times.
        """
        try:
            keys = list(fasta_obj.keys())
            if len(keys) < 2:
                return
            if host_id in self._truncation_warned:
                return
            self._truncation_warned.add(host_id)
            longest = max(len(fasta_obj[key]) for key in keys)
            total = sum(len(fasta_obj[key]) for key in keys)
            logging.warning(
                "⚠️  Host %s is a %s-contig assembly; contig_mode='first' returns its "
                "longest contig only (%s of %s bp, %.1f%%). Use contig_mode='concat' "
                "for the whole assembly.",
                host_id, f"{len(keys):,}", f"{longest:,}", f"{total:,}",
                100.0 * longest / total if total else 0.0,
            )
        except Exception:  # pragma: no cover - a warning must never break retrieval
            pass

    def get_host_sequence(self, host_id: str, contig_mode: str = "concat") -> str:
        """Get sequence for a specific host ID.

        ``contig_mode="concat"`` (the default) returns the whole assembly, as
        every other path in the package now does. ``"first"`` returns only the
        longest contig and warns when that is a fraction of the genome.

        .. versionchanged:: 0.9.0
           The default was ``"first"``. A multi-contig host therefore came back
           truncated unless the caller knew to ask otherwise, and this method is
           what the pair and bulk methods delegate to.
        """
        if not self._has_host_data:
            raise ValueError("Host FASTA not configured")

        if contig_mode not in ("first", "concat"):
            raise ValueError(f"contig_mode must be 'first' or 'concat', got '{contig_mode}'.")

        if self._use_host_mapping:
            fasta_obj = self._get_host_fasta_for_id(host_id)
            if not fasta_obj.keys():
                raise KeyError(f"No sequences found in host file for {host_id}")
            if contig_mode == "first":
                self._warn_if_truncated(host_id, fasta_obj)
            return assemble_genome(fasta_obj, mode=contig_mode)
        else:
            return str(self.host_fasta[host_id][:].seq)

    def get_host_genome(
        self,
        host_id: str,
        mode: str = "concat",
        gap: int = 0,
        order: str = "length_desc",
    ) -> Union[str, List[str], Dict[str, str]]:
        """Retrieve the full genome for a host, handling multi-contig FASTA files."""
        if not self._has_host_data:
            raise ValueError("Host FASTA not configured")

        if self._use_host_mapping:
            fasta_obj = self._get_host_fasta_for_id(host_id)
            if not fasta_obj.keys():
                raise KeyError(f"No sequences found in host file for {host_id}")
            return assemble_genome(fasta_obj, mode=mode, gap=gap, order=order)
        else:
            seq = str(self.host_fasta[host_id][:].seq)
            if mode == "list":
                return [seq]
            if mode == "dict":
                return {host_id: seq}
            return seq

    def get_host_genome_stats(
        self,
        host_id: str,
        order: str = "length_desc",
    ) -> Dict[str, object]:
        """Return contig statistics for a host genome FASTA."""
        if not self._has_host_data:
            raise ValueError("Host FASTA not configured")

        if self._use_host_mapping:
            fasta_obj = self._get_host_fasta_for_id(host_id)
            return get_genome_stats(fasta_obj, order=order)
        else:
            seq = str(self.host_fasta[host_id][:].seq)
            length = len(seq)
            return {"contig_count": 1, "lengths": [length], "total_length": length}

    def get_phage_genome(
        self,
        phage_id: str,
        mode: str = "concat",
        gap: int = 0,
        order: str = "length_desc",
    ) -> Union[str, List[str], Dict[str, str]]:
        """Retrieve the full genome for a phage, handling multi-contig cases."""
        source_db: Optional[str] = None
        source_type_val: Optional[str] = None
        if self._private_phage_mapping:
            try:
                row = self.conn.execute(
                    "SELECT Source_DB, source_type FROM fact_phages WHERE Phage_ID = ? "
                    "ORDER BY Source_DB LIMIT 1",
                    [phage_id],
                ).fetchone()
                if row:
                    source_db, source_type_val = row
            except Exception as e:
                logging.warning("⚠️  Could not resolve source for phage %s: %s", phage_id, e)

        seq = self._get_phage_sequence(phage_id, source_db=source_db, source_type=source_type_val)
        if seq is None:
            raise KeyError(f"Phage ID '{phage_id}' not found in phage FASTA.")

        if mode == "list":
            return [seq]
        if mode == "dict":
            return {phage_id: seq}
        return seq

    def wait_until_ready(self, timeout: Optional[float] = None):
        """Wait for background loading to complete."""
        if not hasattr(self, '_load_thread'):
            return True

        logging.info("⏳ Waiting for FASTA loading to complete...")
        result = self._loading_complete.wait(timeout=timeout)

        if result:
            logging.info("✅ FASTA loading complete")
        else:
            logging.warning(f"⚠️ Timeout after {timeout}s - FASTA may still be loading")

        return result

    def is_ready(self) -> bool:
        """True once no background FASTA loading is pending.

        Without ``preload`` there is no background load — indexes open on first
        use — so the retriever counts as ready straight away, matching
        :meth:`wait_until_ready`.
        """
        if not hasattr(self, "_load_thread"):
            return True
        return self._loading_complete.is_set()

    def index_status(self) -> Dict[str, bool]:
        """Which sequence indexes are open, without triggering a load.

        ``{"phage": True, "protein": False}`` is the normal state: the protein
        index is not preloaded, because it costs about 43 GB and 17 minutes on a
        full build, and opens only when a protein sequence is actually asked
        for. Accessing :attr:`protein_fasta` blocks for that whole load, so a
        server should check here first and ask the client to retry — see
        :meth:`request_protein_index` and :meth:`protein_index_state`.
        """
        return {
            "phage": self._phage_fasta is not None,
            "protein": self._protein_fasta is not None,
        }

    def get_phage_sequences(self, query: str, limit: Optional[int] = None) -> pd.DataFrame:
        """Get phage sequences based on SQL query."""
        _ = self.phage_fasta

        logging.info(f"🔍 Executing query: {query[:100]}...")

        query = apply_query_limit(query, limit)

        result = self.conn.execute(query).fetchdf()

        if 'Phage_ID' not in result.columns:
            raise ValueError("Query must return 'Phage_ID' column")

        phage_ids = result['Phage_ID'].tolist()
        logging.info(f"📊 Retrieved {len(phage_ids):,} Phage IDs from query")

        return self._fetch_phage_sequences(phage_ids)

    def get_protein_sequences(self, query: str, limit: Optional[int] = None) -> pd.DataFrame:
        """Get protein sequences based on SQL query."""
        _ = self.protein_fasta

        logging.info(f"🔍 Executing query: {query[:100]}...")

        query = apply_query_limit(query, limit)

        result = self.conn.execute(query).fetchdf()

        if 'Protein_ID' not in result.columns:
            raise ValueError("Query must return 'Protein_ID' column")

        protein_ids = result['Protein_ID'].tolist()
        logging.info(f"📊 Retrieved {len(protein_ids):,} Protein IDs from query")

        return self._fetch_protein_sequences(protein_ids)

    def get_host_sequences(
        self,
        query: str,
        limit: Optional[int] = None,
        contig_mode: str = "concat",
    ) -> pd.DataFrame:
        """Get host sequences based on SQL query.

        ``contig_mode="concat"`` (the default) returns the whole assembly, as the
        phage-host pair methods and the REST API do. Pass ``"first"`` for the
        longest contig only.
        """
        if not self._has_host_data:
            raise ValueError(
                "Host data not available. Please run the host genome download workflow first:\n"
                "  snakemake --use-conda --cores 1 all_hosts\n"
                "Or check that host_fasta_path or host_mapping_path was provided when creating SequenceRetriever."
            )

        if not self._use_host_mapping:
            _ = self.host_fasta

        logging.info(f"🔍 Executing query: {query[:100]}...")

        query = apply_query_limit(query, limit)

        result = self.conn.execute(query).fetchdf()

        if 'Host_ID' not in result.columns:
            raise ValueError("Query must return 'Host_ID' column")

        host_ids = result['Host_ID'].tolist()
        logging.info(f"📊 Retrieved {len(host_ids):,} Host IDs from query")

        return self._fetch_host_sequences(host_ids, contig_mode=contig_mode)

    def get_host_by_phage(self, phage_id: str) -> pd.DataFrame:
        """Get host genome(s) for a given phage."""
        if not self._has_host_data:
            raise ValueError("Host data not available - run host genome download workflow first")

        query = f"""
        SELECT h.Host_ID
        FROM phage_host_associations pha
        JOIN dim_hosts h ON pha.Host_ID = h.Host_ID
        WHERE pha.Phage_ID = '{phage_id}'
        """

        return self.get_host_sequences(query)

    def get_phage_host_pairs(
        self,
        where_clause: str = None,
        limit: Optional[int] = None,
        host_contig_mode: str = "concat",
        phage_contig_mode: str = "concat",
        host_evidence: Optional[Sequence[str]] = None,
    ) -> pd.DataFrame:
        """Get phage-host interaction pairs with sequences and metadata.

        ``host_evidence`` keeps only pairs whose upstream host evidence is in
        the list (e.g. ``["source_provided_unspecified"]`` to exclude BLAST and
        DeepHost predictions); ``None`` keeps every pair. Requires a database
        built with host provenance.
        """
        if not self._has_host_data:
            raise ValueError("Host data not available - run host genome download workflow first")

        for mode_name, mode_val in (
            ("host_contig_mode", host_contig_mode),
            ("phage_contig_mode", phage_contig_mode),
        ):
            if mode_val not in ("first", "concat"):
                raise ValueError(f"{mode_name} must be 'first' or 'concat', got '{mode_val}'.")

        _ = self.phage_fasta
        if not self._use_host_mapping:
            _ = self.host_fasta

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
            h.Species_Name,
            h.Assembly_Level as Host_Assembly_Level,
            h.Genome_Length as Host_Length,
            h.GC_Content as Host_GC,
            h.RefSeq_Category as Host_RefSeq_Category,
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

        logging.info(f"🔍 Querying phage-host pairs...")
        result = self.conn.execute(query).fetchdf()

        logging.info(f"📊 Found {len(result):,} phage-host pairs")

        phage_ids = result['Phage_ID'].tolist()
        host_ids = result['Host_ID'].tolist()

        logging.info(
            f"📥 Fetching sequences for {len(phage_ids):,} phages and "
            f"{len(set(host_ids)):,} unique hosts"
        )

        phage_seqs = {}
        host_seqs = {}

        # Key on (Phage_ID, Phage_Source): an IMG/VR and a MetaVR record can
        # share a Phage_ID, and each must be fetched under its own source.
        phage_keys = list(zip(result['Phage_ID'], result['Phage_Source']))
        phage_source_type = dict(zip(phage_keys, result['Phage_Source_Type']))

        for phage_id, source_db in dict.fromkeys(phage_keys):
            phage_seqs[(phage_id, source_db)] = self._get_phage_sequence(
                phage_id,
                source_db=source_db,
                source_type=phage_source_type.get((phage_id, source_db)),
            )

        for host_id in set(host_ids):
            try:
                seq = self.get_host_sequence(host_id, contig_mode=host_contig_mode)
                host_seqs[host_id] = seq
            except KeyError:
                host_seqs[host_id] = None

        result['Phage_Sequence'] = [phage_seqs.get(k) for k in phage_keys]
        result['Host_Sequence'] = result['Host_ID'].map(host_seqs)

        missing_phage_ids = sorted(
            result.loc[result['Phage_Sequence'].isna(), 'Phage_ID'].drop_duplicates().tolist()
        )
        missing_host_ids = sorted(
            result.loc[result['Host_Sequence'].isna(), 'Host_ID'].drop_duplicates().tolist()
        )

        before_count = len(result)
        result = result.dropna(subset=['Phage_Sequence', 'Host_Sequence'])
        after_count = len(result)

        if before_count > after_count:
            logging.warning(
                "⚠️  Removed %d pairs with missing sequences "
                "(%d phages missing, %d hosts missing)",
                before_count - after_count,
                len(missing_phage_ids),
                len(missing_host_ids),
            )
            if missing_phage_ids:
                logging.warning("   Missing phage IDs (sample): %s", ", ".join(missing_phage_ids[:5]))
            if missing_host_ids:
                logging.warning("   Missing host IDs (sample): %s", ", ".join(missing_host_ids[:5]))

        logging.info(f"✅ Retrieved {len(result):,} complete phage-host pairs with sequences")

        # How many pairs the query selected before incomplete ones were dropped.
        # A caller paging with LIMIT/OFFSET must stop on this count, not on
        # len(result): a page can come back short only because pairs were skipped.
        result.attrs["requested_pairs"] = before_count
        result.attrs["skipped_pairs"] = before_count - after_count

        return result

    def query_phage_host_pairs(
        self,
        phage_filters: Optional[Dict[str, str]] = None,
        host_filters: Optional[Dict[str, str]] = None,
        limit: Optional[int] = None,
        host_contig_mode: str = "concat",
        phage_contig_mode: str = "concat",
        host_evidence: Optional[Sequence[str]] = None,
    ) -> pd.DataFrame:
        """Query phage-host pairs using structured filter dictionaries.

        ``host_evidence`` is passed through to :meth:`get_phage_host_pairs`,
        so this convenience wrapper can select positives by upstream host
        evidence exactly as the SQL path does.
        """
        _ALLOWED_PHAGE_COLS: frozenset = frozenset({
            "Phage_ID", "Source_DB", "Length", "GC_content", "Taxonomy",
            "Completeness", "Host", "Lifestyle", "Cluster", "Subcluster",
            "source_type",
        })
        _ALLOWED_HOST_COLS: frozenset = frozenset({
            "Host_ID", "Species_Name", "Strain_Name", "Assembly_Accession",
            "Assembly_Name", "Assembly_Level", "Genome_Length", "GC_Content",
            "RefSeq_Category", "Download_Date", "Source",
        })
        HOST_COLUMN_ALIASES: Dict[str, str] = {
            "Organism_Name": "Species_Name",
        }

        conditions: List[str] = []

        for col, val in (phage_filters or {}).items():
            if col not in _ALLOWED_PHAGE_COLS:
                raise ValueError(
                    f"Unknown phage filter column '{col}'. "
                    f"Allowed columns: {sorted(_ALLOWED_PHAGE_COLS)}"
                )
            col_expr = f"p.{col}"
            val_str = str(val).replace("'", "''")
            if "%" in val_str:
                conditions.append(f"{col_expr} LIKE '{val_str}'")
            else:
                conditions.append(f"LOWER({col_expr}) = LOWER('{val_str}')")

        for col, val in (host_filters or {}).items():
            real_col = HOST_COLUMN_ALIASES.get(col, col)
            if real_col not in _ALLOWED_HOST_COLS:
                raise ValueError(
                    f"Unknown host filter column '{col}'. "
                    f"Allowed columns: {sorted(_ALLOWED_HOST_COLS | set(HOST_COLUMN_ALIASES))}"
                )
            col_expr = f"h.{real_col}"
            val_str = str(val).replace("'", "''")
            if "%" in val_str:
                conditions.append(f"{col_expr} LIKE '{val_str}'")
            else:
                conditions.append(f"LOWER({col_expr}) = LOWER('{val_str}')")

        where_clause = " AND ".join(conditions) if conditions else None

        return self.get_phage_host_pairs(
            where_clause=where_clause,
            limit=limit,
            host_contig_mode=host_contig_mode,
            phage_contig_mode=phage_contig_mode,
            host_evidence=host_evidence,
        )

    def get_phage_sequence(self, phage_id: str) -> Optional[str]:
        """Get the DNA sequence for a single phage."""
        return self._get_phage_sequence(phage_id)

    def help(self):
        """Print help information."""
        help_text = """
        SequenceRetriever Help:

        Core sequence retrieval methods:
            - get_phage_sequences(query: str, limit: Optional[int] = None) -> pd.DataFrame
            - get_protein_sequences(query: str, limit: Optional[int] = None) -> pd.DataFrame
            - get_host_sequences(query: str, limit: Optional[int] = None) -> pd.DataFrame
            - get_host_sequence(host_id: str, contig_mode: str = "concat") -> str
                  contig_mode="concat"  : the whole assembly, all contigs joined (default)
                  contig_mode="first"   : only the longest contig, and warns when
                                          that is a fraction of the genome

        Full-genome retrieval (multi-contig support):
            - get_host_genome(host_id, mode="concat", gap=0, order="length_desc")
                  Retrieve complete host genome even when split across scaffolds.
                  mode="concat"  : all contigs joined into one string (default)
                  mode="first"   : only the first/largest contig
                  mode="list"    : list of per-contig strings
                  mode="dict"    : {header: sequence} mapping
                  gap=N          : insert N "N" characters between contigs
                  order="length_desc" : sort by length desc (default, deterministic)
                  order="file"        : preserve FASTA file order
            - get_host_genome_stats(host_id, order="length_desc") -> dict
                  Returns {"contig_count", "lengths", "total_length"}
            - get_phage_genome(phage_id, mode="concat", gap=0, order="length_desc")
                  Same interface as get_host_genome; for phages (usually single-contig).

        Pair retrieval methods:
            - get_phage_host_pairs(where_clause=None, limit=None,
                                   host_contig_mode="concat", phage_contig_mode="concat")
                   -> pd.DataFrame  with Phage_Sequence, Host_Sequence columns
                   Default host mode returns full fragmented host genomes.
            - get_phage_host_pairs_iterator(where_clause=None, batch_size=1000,
                                            host_contig_mode="concat", phage_contig_mode="concat")
                  -> iterator of DataFrame batches (memory-efficient)
                  Every path defaults to the whole host assembly. phage_contig_mode
                  has no effect: a phage is one FASTA record, so there is nothing
                  to assemble.

        Metadata methods:
            - get_phage_metadata(where_clause=None, limit=None) -> pd.DataFrame
            - get_host_metadata(where_clause=None, limit=None) -> pd.DataFrame
            - get_phage_host_metadata(where_clause=None, limit=None) -> pd.DataFrame
            - get_protein_metadata(where_clause=None, limit=None) -> pd.DataFrame
            - get_phages(source_type=None, source_db=None, limit=None) -> pd.DataFrame
            - get_interactions(source_type=None, source_db=None, limit=None) -> pd.DataFrame
            - get_pair_ids_only(shuffle=False, seed=None, limit=None) -> pd.DataFrame
            - get_stats() -> Dict
            - close()

        Usage Examples:
            # Connect
            retriever = SequenceRetriever(db_path, phage_fasta_path, protein_fasta_path,
                                          host_mapping_path=host_mapping_path)

            # Standard sequence retrieval (unchanged)
            phage_df = retriever.get_phage_sequences(
                "SELECT Phage_ID FROM fact_phages WHERE Length > 50000", limit=100)

            # Get full host genome (multi-contig safe)
            full_genome = retriever.get_host_genome("GCF_000005845")
            print(len(full_genome), "bp total")

            # Inspect contig fragmentation
            stats = retriever.get_host_genome_stats("GCF_000005845")
            print(stats["contig_count"], "contigs,", stats["total_length"], "bp total")

            # Phage-host pairs with concatenated host genomes
            pairs = retriever.get_phage_host_pairs(
                "p.Lifestyle = 'Lytic'", limit=100, host_contig_mode="concat")

            # Batch iterator with full host genomes
            for batch_df in retriever.get_phage_host_pairs_iterator(
                    host_contig_mode="concat", batch_size=500):
                print(f"Batch: {len(batch_df)} pairs, "
                      f"host genome sizes: {batch_df['Host_Sequence'].str.len().describe()}")

            # Stats, close
            retriever.get_stats()
            retriever.close()
        """
        print(help_text)

    def create_streaming_dataset(
        self,
        where_clause: Optional[str] = None,
        batch_size: int = 1000,
        transform: Optional[object] = None,
        missing_hosts_csv: Optional[str] = None,
        host_evidence: Optional[Sequence[str]] = None,
        host_contig_mode: str = "concat",
    ):
        """Create a PhageHostStreamingDataset for memory-efficient iteration.

        ``host_evidence`` keeps only pairs whose upstream host evidence is in the
        list (e.g. ``["source_provided_unspecified"]``); ``None`` keeps all.

        ``host_contig_mode`` is passed straight through: ``"concat"`` (the
        default) yields whole host assemblies, ``"first"`` only the longest
        contig of each.
        """
        from .streaming_dataset import PhageHostStreamingDataset

        db_path = str(self.conn.execute("PRAGMA database_list").fetchone()[2])

        return PhageHostStreamingDataset(
            db_path=db_path,
            phage_fasta_path=self._phage_fasta_path,
            host_fasta_path=self._host_fasta_path,
            host_mapping_path=self._host_mapping_path,
            where_clause=where_clause,
            batch_size=batch_size,
            transform=transform,
            missing_hosts_csv=missing_hosts_csv,
            host_evidence=host_evidence,
            host_contig_mode=host_contig_mode,
        )

    def create_indexed_dataset(
        self,
        where_clause: Optional[str] = None,
        transform: Optional[object] = None,
        missing_hosts_csv: Optional[str] = None,
        host_evidence: Optional[Sequence[str]] = None,
        host_contig_mode: str = "concat",
    ):
        """Create a PhageHostIndexedDataset for random access with caching.

        ``host_evidence`` and ``host_contig_mode`` behave as in
        :meth:`create_streaming_dataset`.
        """
        from .streaming_dataset import PhageHostIndexedDataset

        db_path = str(self.conn.execute("PRAGMA database_list").fetchone()[2])

        return PhageHostIndexedDataset(
            db_path=db_path,
            phage_fasta_path=self._phage_fasta_path,
            host_fasta_path=self._host_fasta_path,
            host_mapping_path=self._host_mapping_path,
            where_clause=where_clause,
            transform=transform,
            missing_hosts_csv=missing_hosts_csv,
            host_evidence=host_evidence,
            host_contig_mode=host_contig_mode,
        )

    def get_phage_host_pairs_iterator(
        self,
        where_clause: Optional[str] = None,
        batch_size: int = 1000,
        host_contig_mode: str = "concat",
        phage_contig_mode: str = "concat",
        host_evidence: Optional[Sequence[str]] = None,
    ):
        """Get an iterator that yields batches of phage-host pairs as DataFrames.

        ``host_evidence`` filters as in :meth:`get_phage_host_pairs`.
        """
        if not self._has_host_data:
            raise ValueError("Host data not available - run host genome download workflow first")

        for mode_name, mode_val in (
            ("host_contig_mode", host_contig_mode),
            ("phage_contig_mode", phage_contig_mode),
        ):
            if mode_val not in ("first", "concat"):
                raise ValueError(f"{mode_name} must be 'first' or 'concat', got '{mode_val}'.")

        _ = self.phage_fasta
        if not self._use_host_mapping:
            _ = self.host_fasta

        query = f"""
        SELECT DISTINCT
            pha.Phage_ID,
            pha.Host_ID,
            p.Source_DB as Phage_Source,
            COALESCE(NULLIF(NULLIF(LOWER(TRIM(p.source_type)), 'nan'), ''), 'public') as Phage_Source_Type,
            p.Length as Phage_Length,
            p.GC_content as Phage_GC,
            p.Taxonomy as Phage_Taxonomy,
            p.Completeness as Phage_Completeness,
            p.Lifestyle as Phage_Lifestyle,
            p.Cluster as Phage_Cluster,
            p.Subcluster as Phage_Subcluster,
            h.Species_Name,
            h.Assembly_Level as Host_Assembly_Level,
            h.Genome_Length as Host_Length,
            h.GC_Content as Host_GC,
            h.RefSeq_Category as Host_RefSeq_Category,
            {association_evidence_columns(self.conn)}
        FROM phage_host_associations pha
        JOIN fact_phages p ON {association_phage_join(self.conn)}
        JOIN dim_hosts h ON pha.Host_ID = h.Host_ID
        """

        where_conditions, limit_offset = parse_where_clause(where_clause)
        where_conditions = add_host_evidence_filter(self.conn, where_conditions, host_evidence)

        if where_conditions:
            query += f" WHERE {where_conditions}"

        query += compose_result_clause(limit_offset, default_order=PAIR_ROW_ORDER)

        logging.info(f"🔍 Starting batch iteration with batch_size={batch_size}")

        cursor = self.conn.execute(query)
        batch_num = 0
        columns = [description[0] for description in cursor.description]

        while True:
            # fetchmany(n) is n *rows*. DuckDB's fetch_df_chunk(n) takes n
            # *vectors* of 2048 rows, so it used to return batches 2048 times
            # the requested size — 2 million pairs for the default batch_size
            # of 1000, which defeats the point of iterating.
            rows = cursor.fetchmany(batch_size)
            if not rows:
                break
            batch_df = pd.DataFrame(rows, columns=columns)

            batch_num += 1
            logging.info(f"📦 Processing batch {batch_num} ({len(batch_df)} pairs)")

            phage_seqs = {}
            host_seqs = {}

            # Key on (Phage_ID, Phage_Source); see get_phage_host_pairs.
            phage_keys = list(zip(batch_df['Phage_ID'], batch_df['Phage_Source']))
            phage_source_type = dict(zip(phage_keys, batch_df['Phage_Source_Type']))

            for phage_id, source_db in dict.fromkeys(phage_keys):
                phage_seqs[(phage_id, source_db)] = self._get_phage_sequence(
                    phage_id,
                    source_db=source_db,
                    source_type=phage_source_type.get((phage_id, source_db)),
                )

            for host_id in batch_df['Host_ID'].unique():
                host_seqs[host_id] = self._get_sequence_safe(
                    host_id, 'host', host_contig_mode=host_contig_mode
                )

            batch_df['Phage_Sequence'] = [phage_seqs.get(k) for k in phage_keys]
            batch_df['Host_Sequence'] = batch_df['Host_ID'].map(host_seqs)

            missing_phage_ids = sorted(
                batch_df.loc[batch_df['Phage_Sequence'].isna(), 'Phage_ID'].drop_duplicates().tolist()
            )
            missing_host_ids = sorted(
                batch_df.loc[batch_df['Host_Sequence'].isna(), 'Host_ID'].drop_duplicates().tolist()
            )

            before_count = len(batch_df)
            batch_df = batch_df.dropna(subset=['Phage_Sequence', 'Host_Sequence'])
            after_count = len(batch_df)

            if before_count > after_count:
                logging.warning(
                    "⚠️  Removed %d pairs with missing sequences from batch "
                    "(%d phages missing, %d hosts missing)",
                    before_count - after_count,
                    len(missing_phage_ids),
                    len(missing_host_ids),
                )
                if missing_phage_ids:
                    logging.warning("   Missing phage IDs (sample): %s", ", ".join(missing_phage_ids[:5]))
                if missing_host_ids:
                    logging.warning("   Missing host IDs (sample): %s", ", ".join(missing_host_ids[:5]))

            if len(batch_df) > 0:
                yield batch_df

        logging.info(f"✅ Completed iteration over {batch_num} batches")

    def close(self):
        """Close database connection, FASTA handles, caches, and join loader thread."""
        self._loading_complete.wait(timeout=5)
        if hasattr(self, "_load_thread") and self._load_thread.is_alive():
            self._load_thread.join(timeout=5)
        # A protein load started by request_protein_index() can still be running.
        # It is a daemon thread, so do not wait out a 17-minute read: closing the
        # handles below is safe once the lock is free, and an abandoned load drops
        # its own Fasta object when the interpreter exits.
        protein_thread = self._protein_load_thread
        if protein_thread is not None and protein_thread.is_alive():
            logging.info("⏳ A protein index load is still running; not waiting for it")
        try:
            self._host_fasta_cache.close_all()
        except Exception:
            pass
        try:
            self._private_phage_fasta_cache.close_all()
        except Exception:
            pass
        for fasta in (self._phage_fasta, self._protein_fasta, self._host_fasta):
            if fasta is not None and hasattr(fasta, "close"):
                try:
                    fasta.close()
                except Exception:
                    pass
        try:
            self.conn.close()
        except Exception:
            pass
        logging.info("🔒 Database connection closed")
