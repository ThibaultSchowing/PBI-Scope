# PhageScope host provenance — 2 December 2026

This package provides a dated, record-level mapping of host annotations to the provenance recorded by PhageScope. It is available from the PhageScope Download page as a companion to the phage metadata exports. The provenance snapshot is dated 2 December 2026; this public package was published on 3 December 2026.

## What the evidence labels mean

| host_evidence | Records | Interpretation |
|---|---:|---|
| predicted | 820,551 | Computational host inference: 401,499 BLAST and 419,052 DeepHost annotations. |
| source_provided_unspecified | 512,327 | A nonmissing host provided by the source database. The exported provenance does not establish whether it is experimentally validated or computationally inferred. |
| missing | 17,758 | Host is absent or a whole-field placeholder. |
| **Total** | **1,350,636** | Database annotation rows, not unique biological phage–host-species pairs. |

**Do not relabel `Given annotation` as `experimental` or `curated`.** These records lack a per-association experimental method/reference in the exported provenance fields. `experimental_evidence_status=not_recorded` means that information is not recorded here; it does not mean the association has never been experimentally validated. An experiment-only count cannot be determined from this package. Some source-provided records may themselves be predictions.

BLAST assigns a host using a similar reference phage and is computational inference for the query phage. DeepHost is model prediction. Recorded method labels do not specify per-record software versions, prediction scores or execution dates.

Different evidence categories occur within the same source database. For example, RefSeq and GPD both contain source-provided, BLAST and DeepHost annotations. **Do not infer evidence type from `source_database` alone.**

## Files and format

- `phagescope_host_provenance_2026-12-02.tsv.gz`: complete mapping, gzip-compressed UTF-8 TSV with a header. Read all identifiers as strings. Standard CSV quoting is used for tabs, quotes and line breaks inside fields.
- `data_dictionary.tsv`: column meanings and allowed categories.
- `summary_by_source.tsv`: raw host-source/evidence counts.
- `summary_by_database.tsv`: source-database/host-source/evidence counts.
- `example_rows.tsv`: first 25 records in record-ID order; a format example, not a representative sample.
- `manifest.json`: snapshot timestamps, scope, row counts and validation results.
- `source_database_aliases.tsv`: the explicitly identified PBI-Scope source-name alias.
- `reconcile_host_provenance.py`: optional standard-library Python script for matching your metadata.
- `SHA256SUMS`: checksums for the files in this package, excluding the checksum file itself.

Verify the extracted files using `sha256sum -c SHA256SUMS` (Linux) or `shasum -a 256 -c SHA256SUMS` (macOS).

## Scope and snapshot

This is the current PhageScope host-source table as read on **2026-12-02**, joined to its corresponding accession and source-database records in one PostgreSQL REPEATABLE READ, READ ONLY transaction. It is a dated provenance snapshot, not a newly named PhageScope release and not a reconstruction of the July 2026 snapshot shown in PBI-Scope's report.

There are 1,350,636 distinct PhageScope record IDs and 1,327,916 distinct accessions. Accession alone is not unique. The exact `(phage_accession, source_database)` pairs are unique in this snapshot. The broader `phages` table contains 2,576,926 rows, including 1,226,289 mapped rows and 1,350,637 nonmapped rows. This export covers the **host-source table only**; it must not be treated as evidence coverage for every row in that broader table, or extended to other records by accession alone.

Whole-field missing-value screening trims whitespace and ignores case for these tokens: empty string, `-`, `na`, `n/a`, `unknown`, `none`, `nan`, `null`, `unidentified`. `host_raw` preserves the original text; SQL NULL is serialized as an empty field. `host` is empty for those missing values and otherwise retains the original text. Taxonomy is not revalidated or converted to species-level associations. Composite host values are not split. A nonmissing value is not automatically a validated host name.

## Reconcile with a PBI-Scope snapshot

Match **accession + source database**, then verify that the host annotation agrees. The script trims surrounding whitespace from accession/host; host spelling and case must otherwise match exactly. It normalizes source-database case/outer whitespace and maps `IMGVR` to `IMG_VR`. It performs no fuzzy matching or taxonomy-based substitution.

```bash
python3 reconcile_host_provenance.py \
  --mapping phagescope_host_provenance_2026-12-02.tsv.gz \
  --input pbi_metadata.tsv \
  --output pbi_metadata_with_provenance.tsv.gz \
  --work-dir /path/to/scratch
```

Python 3.8+ and its standard library are sufficient. Input may be `.tsv`, `.csv`, or gzip-compressed versions. Defaults expect `Phage_ID`, `Source_DB` and `Host`; use `--accession-column`, `--source-column`, `--host-column` to override. For an export whose source column is `Phage_source`, pass `--source-column Phage_source`. Output is TSV and preserves original field values with appended provenance columns. The script uses a temporary disk-backed SQLite index; allow approximately 1 GB of scratch space plus room for the output. Scratch files are removed on normal completion.

`provenance_match_status`:

- `matched`: unique normalized key, unchanged host. Provenance columns are populated.
- `host_mismatch`: key exists but host differs. No provenance is transferred.
- `not_found`: key is absent from this mapping.
- `ambiguous_key`: multiple mapping records share a normalized key. No arbitrary record is selected.
- `missing_key`: accession or source database is empty.

Unmatched rows keep blank provenance fields. They must not be counted as experimental, nonexperimental or missing hosts by default. A matching blank/placeholder host may receive `host_evidence=missing`. Matching `NA` to an empty field is deliberately not automatic; inspect such discrepancies explicitly.

The adjacent `.summary.json` counts input rows and evidence among matched rows only. Repeated rows in the input remain repeated. Matching an unchanged accession/source/host allows linkage to **this** snapshot's provenance; it does not prove that the provenance label was identical in a historical snapshot. Report the snapshot date, match coverage and unresolved records when using the results.

## Suggested description for downstream documentation

“We reconciled PhageScope host annotations against the host-provenance snapshot dated 2 December 2026 using accession, source database and host annotation. PhageScope distinguishes BLAST/DeepHost predictions from source-provided annotations. Source-provided annotations do not carry sufficient per-association evidence in this snapshot to distinguish experimentally validated from computationally inferred hosts; they were therefore retained as evidence unspecified.”

Adjust this statement to the actual reconciliation results. Do not apply the package's overall counts directly to a filtered or historical PBI-Scope dataset. PBI-Scope's host-name/NCBI-assembly matching confidence is separate from evidence for phage infection of that host.

Reference context: https://phagescope.deepomics.org/ ; https://thibaultschowing.github.io/PBI-Scope/database/host-resolution/
