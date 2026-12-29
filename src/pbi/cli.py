from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .private_data import validate_private_roots

# Default private data root relative to the current working directory.
_DEFAULT_PRIVATE_ROOT = "private_data"

# Default GFF3 paths (container mode)
_DEFAULT_GFF3_DIR = "/data/processed/gff3"
_DEFAULT_GFF3_INDEX = "/data/processed/gff3/gff3_index.json"


def _cmd_validate_private(args: argparse.Namespace) -> int:
    roots = list(args.path) if args.path else []

    if not roots:
        default = Path(_DEFAULT_PRIVATE_ROOT)
        if default.is_dir():
            roots = [str(default)]
            print(f"No --path given; using default: {default.resolve()}")
        else:
            print(
                f"No --path given and default directory '{_DEFAULT_PRIVATE_ROOT}' not found. "
                "Please run this command from the repository root or pass --path explicitly.",
                file=sys.stderr,
            )
            return 2

    summary = validate_private_roots(roots)

    print("Private dataset validation summary")
    print(f"  Roots: {summary['roots']}")
    print(f"  Sources found: {summary['sources_found']}")
    print(f"  Sources valid: {summary['sources_valid']}")
    print(f"  Sources invalid: {summary['sources_invalid']}")
    print("")

    for source in summary["sources"]:
        status = "VALID" if source.is_valid else "INVALID"
        print(f"[{status}] {source.source_db} ({source.source_dir})")
        if source.warnings:
            for warning in source.warnings:
                print(f"  - warning: {warning}")
        if source.errors:
            for error in source.errors:
                print(f"  - error: {error}")
        else:
            print(
                f"  - rows={source.stats['rows']}, unique_phages={source.stats['unique_phages']}, "
                f"unique_hosts={source.stats['unique_hosts']}"
            )
        print("")

    if summary["sources_found"] == 0:
        print("No private sources found. Add subdirectories under the private data root.")

    return 0 if summary["sources_invalid"] == 0 else 1


# Default BLAST database path (container mode)
_DEFAULT_BLAST_DB_DIR = "/data/processed/blast_db"


def _cmd_blast_search(args: argparse.Namespace) -> int:
    """Search a sequence against BLAST databases."""
    from .blast_search import BlastSearcher

    blast_db_dir = args.blast_db_dir or _DEFAULT_BLAST_DB_DIR

    if not Path(blast_db_dir).exists():
        print(f"BLAST database directory not found: {blast_db_dir}", file=sys.stderr)
        print("Run the pipeline to build BLAST databases first.", file=sys.stderr)
        return 1

    try:
        searcher = BlastSearcher(blast_db_dir)

        # Check databases
        if args.list_databases:
            dbs = searcher.list_databases()
            print("Available BLAST databases:")
            for name, info in dbs.items():
                status = "READY" if info["exists"] else "NOT BUILT"
                size_gb = info.get("total_size_gb", 0)
                print(f"  [{status}] {name} ({info['type']}) - {size_gb:.2f} GB")
            return 0

        # Validate inputs
        if not args.sequence and not args.input:
            print("Error: provide --sequence or --input", file=sys.stderr)
            return 1

        program = args.program
        db = args.db
        max_hits = args.max_hits
        evalue = args.evalue
        timeout = args.timeout
        num_threads = args.num_threads

        if args.input:
            results = searcher.search_fasta(
                args.input, program=program, db=db,
                max_hits=max_hits, evalue=evalue,
                timeout=timeout, num_threads=num_threads,
            )
        else:
            results = searcher.search_sequence(
                args.sequence, program=program, db=db,
                max_hits=max_hits, evalue=evalue,
                timeout=timeout, num_threads=num_threads,
            )

        if results.empty:
            print("No hits found.")
            return 0

        # Output
        if args.output:
            results.to_csv(args.output, index=False)
            print(f"Results written to {args.output} ({len(results)} hits)")
        else:
            print(results.to_string(index=False))

        return 0

    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error running BLAST search: {e}", file=sys.stderr)
        return 1


def _cmd_blast_diagnose(args: argparse.Namespace) -> int:
    """Diagnose BLAST database health and test searches."""
    import time
    from .blast_search import BlastSearcher

    blast_db_dir = args.blast_db_dir or _DEFAULT_BLAST_DB_DIR

    if not Path(blast_db_dir).exists():
        print(f"BLAST database directory not found: {blast_db_dir}", file=sys.stderr)
        print("Run the pipeline to build BLAST databases first.", file=sys.stderr)
        return 1

    try:
        searcher = BlastSearcher(blast_db_dir)

        print("BLAST Diagnostic Tool")
        print("=" * 60)
        print(f"BLAST binary: {searcher.blast_bin_dir}")
        print(f"Database dir: {searcher.blast_db_dir}")

        # List all databases with sizes
        print(f"\nAll Databases:")
        print("-" * 60)
        dbs = searcher.list_databases()
        for name, info in dbs.items():
            status = "READY" if info["exists"] else "NOT BUILT"
            size_mb = info.get("total_size_mb", 0)
            size_gb = info.get("total_size_gb", 0)
            if size_gb >= 1:
                size_str = f"{size_gb:.2f} GB"
            else:
                size_str = f"{size_mb:.1f} MB"
            print(f"  [{status}] {name} ({info['type']}) - {size_str}")

        # Diagnose specific database(s)
        if args.db:
            dbs_to_check = [args.db]
        else:
            dbs_to_check = [name for name, info in dbs.items() if info["exists"]]

        for db_name in dbs_to_check:
            if db_name not in dbs:
                print(f"\nError: Database '{db_name}' not found", file=sys.stderr)
                continue

            print(f"\n{'='*60}")
            print(f"Database: {db_name}")
            print(f"{'='*60}")

            db_info = dbs[db_name]
            print(f"Type: {db_info['type']}")
            print(f"Path: {db_info['path']}")
            size_gb = db_info.get("total_size_gb", 0)
            print(f"Total Size: {size_gb:.2f} GB")

            # Test search if requested
            if args.test_search:
                print(f"\nTesting BLAST search...")
                test_query = "GTTCTTGTCGAAAAACGTCAACATTTTATAAAAAAGGGTTGCA"
                print(f"Query: {test_query}")
                print(f"Query length: {len(test_query)} bp")

                start_time = time.time()
                try:
                    results = searcher.search_sequence(
                        test_query,
                        program="blastn",
                        db=db_name,
                        max_hits=5,
                        evalue=1e-5,
                        timeout=args.timeout,
                        num_threads=args.num_threads,
                    )
                    elapsed = time.time() - start_time
                    print(f"SUCCESS: Search completed in {elapsed:.2f} seconds")
                    print(f"Found {len(results)} hits")
                    if not results.empty:
                        print(f"Top hit: {results.iloc[0]['sseqid']} ({results.iloc[0]['pident']}%)")
                except Exception as e:
                    elapsed = time.time() - start_time
                    print(f"FAILED: Search failed after {elapsed:.2f} seconds")
                    print(f"Error: {e}")

        print(f"\n{'='*60}")
        print("Diagnostic complete")
        print(f"{'='*60}")

        return 0

    except Exception as e:
        print(f"Error during diagnosis: {e}", file=sys.stderr)
        return 1


def _cmd_get_gff3(args: argparse.Namespace) -> int:
    """Retrieve GFF3 content for a phage."""
    from .gff3_retrieval import GFF3Retriever

    gff3_dir = args.gff3_dir or _DEFAULT_GFF3_DIR
    index_path = args.index or _DEFAULT_GFF3_INDEX

    if not Path(index_path).exists():
        print(f"GFF3 index not found: {index_path}", file=sys.stderr)
        print("Run the pipeline first to generate the GFF3 index.", file=sys.stderr)
        return 1

    try:
        retriever = GFF3Retriever(gff3_dir, index_path)

        if args.stats:
            stats = retriever.stats()
            print(f"GFF3 Index Statistics:")
            print(f"  Total phages: {stats['total_phages']}")
            print(f"  Sources:")
            for source, count in sorted(stats["sources"].items()):
                print(f"    {source}: {count}")
            return 0

        if args.list_sources:
            stats = retriever.stats()
            for source in sorted(stats["sources"].keys()):
                print(source)
            return 0

        if args.list_phages:
            source_filter = args.list_phages if args.list_phages != "all" else None
            phages = retriever.list_phages(source_db=source_filter)
            for phage_id in sorted(phages):
                print(phage_id)
            return 0

        # Default: retrieve GFF3 content for a phage
        if not args.phage_id:
            print("Error: phage_id is required (or use --stats, --list-sources, --list-phages)", file=sys.stderr)
            return 1

        content = retriever.get_gff3(args.phage_id)
        if content:
            print(content, end="")
            return 0
        else:
            print(f"No GFF3 found for '{args.phage_id}'", file=sys.stderr)
            return 1

    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error retrieving GFF3: {e}", file=sys.stderr)
        return 1


def _cmd_datasets_list(args: argparse.Namespace) -> int:
    from . import datasets as ds

    rows = [ds.get(name) for name in ds.names()]
    if not rows:
        print("No datasets are registered.")
        return 0
    width = max(len(d.name) for d in rows)
    print(f"{'name'.ljust(width)}  {'licence':<12} {'size':>8}  description")
    for dataset in rows:
        gate = " [--accept-licence]" if dataset.requires_licence_acceptance else ""
        print(
            f"{dataset.name.ljust(width)}  {dataset.licence:<12} "
            f"{dataset.total_bytes / 1e6:7.1f}M  {dataset.description}{gate}"
        )
    print(f"\n{ds.NEVER_VENDORED}.")
    print("Fetch one with:  pbi datasets fetch <name>")
    return 0


def _cmd_datasets_show(args: argparse.Namespace) -> int:
    from . import datasets as ds

    try:
        dataset = ds.get(args.name)
    except KeyError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"{dataset.name}  -  {dataset.title}")
    print(f"\n  {dataset.description}\n")
    print(f"  licence     {dataset.licence}"
          f"{'  (needs --accept-licence)' if dataset.requires_licence_acceptance else ''}")
    print(f"  data        https://doi.org/{dataset.data_doi}")
    print(f"  paper       https://doi.org/{dataset.paper_doi}")
    print(f"  cite        {dataset.citation}")
    if dataset.needs:
        print(f"  needs       {', '.join(dataset.needs)}")
    print("\n  files")
    for name, spec in dataset.files.items():
        print(f"    {name}  {spec.size / 1e6:.1f} MB  md5 {spec.md5}")
    if dataset.sequences:
        print("\n  reference genomes fetched from NCBI (the deposit ships none)")
        for key, spec in dataset.sequences.items():
            print(
                f"    {key:<12} {spec.accession:<12} {spec.organism}  "
                f"{spec.length:,} bp ({spec.role})"
            )
    print("\n  a correct conversion produces")
    for key, value in dataset.expected.items():
        print(f"    {key:<22} {value:,}")
    if dataset.omits:
        print("\n  deliberately not ingested")
        for what, why in dataset.omits:
            print(f"    {what}: {why}")
    for note in dataset.notes:
        print(f"\n  note: {note}")
    return 0


def _cmd_datasets_fetch(args: argparse.Namespace) -> int:
    from . import datasets as ds
    from .private_data import validate_private_sources

    try:
        dataset = ds.get(args.name)
    except KeyError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    code, _counts = ds.fetch(
        dataset,
        into=args.into,
        cache=args.cache,
        accept_licence=args.accept_licence,
        check_only=args.check_only,
    )
    if code or args.check_only:
        return code

    out = ds.default_destination(dataset, args.into)
    print(f"\nwrote {out}/")
    # Validating the whole root, not this one directory: a source that
    # references another can only be judged beside the sources it resolves
    # against, and validate_private_source says so rather than guessing.
    results = validate_private_sources(sorted(p for p in out.parent.iterdir() if p.is_dir()))
    mine = [result for result in results if result.source_db == dataset.name]
    if not mine:
        print("validation did not reach the new source", file=sys.stderr)
        return 1
    result = mine[0]
    for warning in result.warnings:
        print(f"  warning: {warning}")
    for error in result.errors:
        print(f"  ERROR: {error}", file=sys.stderr)
    print(f"  validation: {'OK' if result.is_valid else 'FAILED'}")
    return 0 if result.is_valid else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pbi", description="PBI command line utilities")
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_private = subparsers.add_parser(
        "validate-private",
        help="Validate private datasets without running the full pipeline",
    )
    validate_private.add_argument(
        "--path",
        action="append",
        required=False,
        default=None,
        help=(
            "Private data root directory containing one subdirectory per source. "
            "Can be provided multiple times. "
            f"Defaults to ./{_DEFAULT_PRIVATE_ROOT}/ when run from the repository root."
        ),
    )
    validate_private.set_defaults(func=_cmd_validate_private)

    get_gff3 = subparsers.add_parser(
        "get-gff3",
        help="Retrieve GFF3 annotations for a phage or inspect the GFF3 index",
    )
    get_gff3.add_argument(
        "phage_id",
        nargs="?",
        default=None,
        help="Phage ID to retrieve (e.g., 'Mycobacterium_phage_NuevoMundo')",
    )
    get_gff3.add_argument(
        "--gff3-dir",
        default=None,
        help=f"GFF3 directory path (default: {_DEFAULT_GFF3_DIR})",
    )
    get_gff3.add_argument(
        "--index",
        default=None,
        help=f"GFF3 index path (default: {_DEFAULT_GFF3_INDEX})",
    )
    get_gff3.add_argument(
        "--stats",
        action="store_true",
        help="Show GFF3 index statistics",
    )
    get_gff3.add_argument(
        "--list-sources",
        action="store_true",
        help="List all source databases in the index",
    )
    get_gff3.add_argument(
        "--list-phages",
        nargs="?",
        const="all",
        default=None,
        help="List all phage IDs (optionally filter by source DB)",
    )
    get_gff3.set_defaults(func=_cmd_get_gff3)

    blast_search = subparsers.add_parser(
        "blast-search",
        help="Search a sequence against BLAST databases",
    )
    blast_search.add_argument(
        "sequence",
        nargs="?",
        default=None,
        help="Query sequence (DNA or protein)",
    )
    blast_search.add_argument(
        "--input", "-i",
        default=None,
        help="Path to query FASTA file",
    )
    blast_search.add_argument(
        "--program", "-p",
        default="blastn",
        choices=["blastn", "blastp", "blastx", "tblastn", "tblastx"],
        help="BLAST program (default: blastn)",
    )
    blast_search.add_argument(
        "--db", "-d",
        default=None,
        choices=["phages", "proteins", "hosts"],
        help="Database to search (auto-selected if not given)",
    )
    blast_search.add_argument(
        "--max-hits", "-m",
        type=int,
        default=10,
        help="Maximum number of hits (default: 10)",
    )
    blast_search.add_argument(
        "--evalue", "-e",
        type=float,
        default=1e-5,
        help="E-value threshold (default: 1e-5)",
    )
    blast_search.add_argument(
        "--output", "-o",
        default=None,
        help="Output CSV file (prints to stdout if not given)",
    )
    blast_search.add_argument(
        "--blast-db-dir",
        default=None,
        help="Path to BLAST database directory",
    )
    blast_search.add_argument(
        "--list-databases",
        action="store_true",
        help="List available BLAST databases and their status",
    )
    blast_search.add_argument(
        "--timeout", "-t",
        type=int,
        default=1800,
        help="Timeout in seconds (default: 1800 = 30 minutes)",
    )
    blast_search.add_argument(
        "--num-threads",
        type=int,
        default=1,
        help="Number of threads for BLAST (default: 1)",
    )
    blast_search.set_defaults(func=_cmd_blast_search)

    blast_diagnose = subparsers.add_parser(
        "blast-diagnose",
        help="Diagnose BLAST database health and test searches",
    )
    blast_diagnose.add_argument(
        "--db", "-d",
        default=None,
        choices=["phages", "proteins", "hosts", "private", "combined"],
        help="Specific database to diagnose (default: all)",
    )
    blast_diagnose.add_argument(
        "--test-search",
        action="store_true",
        help="Test BLAST search with a sample query",
    )
    blast_diagnose.add_argument(
        "--timeout", "-t",
        type=int,
        default=600,
        help="Timeout for test search in seconds (default: 600 = 10 minutes)",
    )
    blast_diagnose.add_argument(
        "--num-threads",
        type=int,
        default=1,
        help="Number of threads for test search (default: 1)",
    )
    blast_diagnose.add_argument(
        "--blast-db-dir",
        default=None,
        help="Path to BLAST database directory",
    )
    blast_diagnose.set_defaults(func=_cmd_blast_diagnose)

    datasets = subparsers.add_parser(
        "datasets",
        help="Public interaction datasets this project can convert into a private source",
    )
    dataset_actions = datasets.add_subparsers(dest="action", required=True)

    dataset_actions.add_parser(
        "list", help="List the known datasets with their licence and size"
    ).set_defaults(func=_cmd_datasets_list)

    show = dataset_actions.add_parser(
        "show", help="Print one dataset's declaration, citation and licence"
    )
    show.add_argument("name")
    show.set_defaults(func=_cmd_datasets_show)

    fetch = dataset_actions.add_parser(
        "fetch", help="Download, verify and convert one dataset into a private source"
    )
    fetch.add_argument("name")
    fetch.add_argument(
        "--into",
        type=Path,
        default=None,
        help="Private data root to write into (default: $PBI_PRIVATE_DATA_DIR, else ./private_data)",
    )
    fetch.add_argument(
        "--cache",
        type=Path,
        default=None,
        help="Where downloads are kept (default: <root>/.dataset-cache)",
    )
    fetch.add_argument(
        "--accept-licence",
        action="store_true",
        help="Confirm you have read a licence that carries terms beyond attribution",
    )
    fetch.add_argument(
        "--check-only",
        action="store_true",
        help="Download, verify and report the counts; write nothing",
    )
    fetch.set_defaults(func=_cmd_datasets_fetch)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
