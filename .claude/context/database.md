# DuckDB database

File: `/data/processed/databases/phage_database_optimized.duckdb`
(built by `workflow/scripts/database/create_duckdb.py`, then `optimize_db.py` adds indexes/views,
`validate_db.py` writes `pipeline_logs/reports/database_validation.html`).

CSVs are read with `all_varchar=true, ignore_errors=true` and columns are `TRY_CAST` —
**bad rows/values silently become NULL or are dropped.** `'-'` is treated as NULL.

## Tables
- `fact_phages` — one row per (Phage_ID, Source_DB). Columns: Length, GC_content, Taxonomy,
  Completeness, Host, Lifestyle, Cluster, Subcluster, optional contract columns,
  `source_type` ('public'/private), duplicate flags (`is_duplicate_of_public`,
  `duplicate_public_id`, `duplicate_pident`, `duplicate_qcovs`).
- `dim_proteins` — Phage_ID, Protein_ID, Start/Stop/Strand, Product, physico-chemical props, Source_DB.
- Feature dims: `dim_terminators`, `dim_anti_crispr`, `dim_virulent_factors`,
  `dim_transmembrane_proteins`, `dim_trna_tmrna`, `dim_antimicrobial_resistance_genes`,
  `dim_crispr_arrays`.
- Host side: `dim_hosts`, `dim_assembly_metadata`, `dim_phage_host_links` (Phage_ID,
  **Source_DB**, Host_Species, Host_Full_Name, Assembly_Accession, Assembly_Level,
  RefSeq_Category, Link_Quality).
- Provenance: `dataset_provenance`, `pipeline_run_provenance` (last full run), `database_build_provenance`
  (one row: the build that wrote this DB file — differs after a partial rebuild), `dim_host_provenance`
  (optional — (Phage_ID, Source_DB) -> Host_Evidence, Host_Method,
  Experimental_Evidence_Status, Provenance_Match_Status, Provenance_Snapshot_Date; only
  present unless `host_provenance.source: off`; the default `vendored` uses the Apache-2.0 snapshot in
  `workflow/resources/host_provenance/`).
- Private (from `src/pbi/private_data.py::ingest_private_sources_into_db`):
  `private_entity_attributes`, `private_interactions`, `private_phage_host_associations`
  (and private rows merged into `dim_hosts`).

## Views
`phage_host_associations` — **(Phage_ID, Source_DB, Host_ID, Host_Evidence, Host_Method,
Provenance_Match_Status)**, the key view used by `pbi`
(12+ call sites in `src/pbi/`); built by
`create_duckdb.py::_create_phage_host_associations_view`, whose definition degrades according to
which link tables exist and falls back to an empty view with the full column list. `phage_summary`, `phage_size_distribution`, `phage_complete_profile`,
`amr_gene_summary`, `crispr_array_summary`, `crispr_evidence_distribution`,
`phage_defense_profile`, `host_amr_profile`, `host_crispr_profile`, `phage_host_genomes`,
`host_genome_summary`.

## Keys & gotchas
- `Phage_ID` is not unique: use `(Phage_ID, Source_DB)` (IMGVR/MetaVR share `IMGVR_UViG_*`
  — 22,720 such accessions in the current release). `phage_host_associations` and
  `dim_phage_host_links` carry `Source_DB` for exactly this reason; before it was threaded
  through, the view collapsed those pairs into one row.
- Host IDs are NCBI assembly accessions (GCF_/GCA_) for public data; arbitrary IDs for private.
- Test fixture schema (minimal) lives in `tests/conftest.py::_create_test_db`.

## Host evidence (optional, `dim_host_provenance`)
- Categories: `predicted` (Host_Method = BLAST|DeepHost), `source_provided_unspecified`,
  `missing`, and `private_user_supplied` for private pairs.
- **No `experimental` category exists.** Every nonmissing row is
  `Experimental_Evidence_Status = not_recorded`, which means "this snapshot does not record it",
  not "never validated". Never relabel source-provided as experimental or curated.
- **Evidence is independent of `Confidence`** and in practice anti-correlated: all `predicted`
  records resolve at 0.70, and the 0.30 fallback path is almost entirely source-provided. So
  `Confidence >= 0.70` keeps every prediction. Filter on both axes.
- Only `Provenance_Match_Status = 'matched'` rows carry evidence; unmatched rows must not be
  counted as predicted, source-provided or missing.
- Source alias map lives in `reconcile_host_provenance.py::SOURCE_ALIASES`
  (`IMGVR`→`IMG_VR`, `TYMEFLIES`→`TYMEFLIES_Viral`); both come from our own
  `_normalize_source_db()`, not upstream. An unmappable label fails the rule by design.
