# Snakemake pipeline (`workflow/`)

Entry: `workflow/Snakefile` (full) / `workflow/Snakefile.ci` (loads `config/config.ci.yaml`
and replaces top-level config keys → 2 sources: RefSeq + PhagesDB).
Config: `workflow/config/config.yaml` (+ `genome_download_config.yaml`).
Rules iterate over config URL maps (`phage_fasta_urls`, `protein_fasta_urls`,
`phage_metadata_urls`, `phage_GFF3_urls`) — adding a source = adding config entries.

`FEATURES` list in the Snakefile = metadata tables merged and reported
(phage_metadata, annotated_proteins, transcription_terminator, trna_tmrna, anti_crispr,
virulent_factor, transmembrane_protein, antimicrobial_resistance_gene, crispr_array).

## Rules → scripts

| Rule file | Rules | Scripts (`workflow/scripts/…`) |
|-----------|-------|------------------------------|
| `phagescope.smk` | download_tsv, build_public_data_provenance_manifest, merge_*_metadata_tsvs (one per feature), generate_report, download/extract/merge protein & phage FASTA by source, cleanup_extracted_* | `preprocessing/download_public_file.py`, `preprocessing/build_public_data_provenance_manifest.py`, `preprocessing/mergers/merge_metadata.py`, `merge_phage_metadata.py`, `merge_*_fasta_by_source.py`, `utils/generate_reports.py` |
| `gff3.smk` | download_gff3, build_gff3_index | `gff3/download_gff3.py`, `gff3/build_gff3_index.py` |
| `hosts.smk` | download_host_genomes, create_host_mapping, index_individual_host_sequences, create_host_status_report | `sequences/download_host_genomes_robust.py` (+ `assembly_resolver.py`, `fasta_qc.py`), `create_host_mapping.py`, `index_individual_hosts.py`, `create_host_status_report.py` |
| `sequences.smk` | prepare_private_sequences, merge_phage_fasta, merge_protein_fasta, index_phage/protein_sequences | `sequences/prepare_private_sequences.py`, `preprocessing/mergers/merge_phage_fasta.py`, `merge_protein_fasta.py`, `sequences/index_sequences.py` |
| `database.smk` | create_duckdb, prepare_private_sources, optimize_database, validate_database | `database/create_duckdb.py`, `prepare_private_sources.py`, `optimize_db.py`, `validate_db.py` |
| `blast.smk` | makeblastdb_{phages,proteins,hosts,private,combined}, check_private_duplicates | `blast/build_*_blast_db.py`, `blast/check_duplicates.py` |

Shared helpers: `scripts/common/logging_utils.py`, `preprocessing/mergers/schema_contracts.py`
(applies `workflow/schemas/*.yaml`), `preprocessing/mergers/utils.py`.

Conda envs per rule: `workflow/envs/*.yaml` (`base_env`, `blast`, `sequences`, `reporting`, …).

## Ordering notes
- `download_host_genomes` reads the **merged phage CSV**, not DuckDB (DB is built after hosts).
- `create_duckdb` depends on host CSVs, private manifest, provenance CSVs, and *optionally*
  the private BLAST DB done marker (only if it already exists).
- Private-data changes require deleting `/private-data/private_manifest.json` to re-scan.

## Running
```bash
docker compose run --rm pipeline                                   # full (~12–18 h)
docker compose run --rm pipeline snakemake --cores 2 --use-conda -p <rule>   # one rule
docker compose run --rm pipeline snakemake --cores 2 --use-conda --snakefile workflow/Snakefile.ci
```
Debug: `pipeline_logs/logs/*.log`, `pipeline_logs/reports/*.html`, `pipeline_logs/csv/*`.
