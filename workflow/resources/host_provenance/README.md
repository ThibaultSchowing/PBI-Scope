# PhageScope host-provenance snapshot (vendored)

Record-level evidence for how each PhageScope host annotation was obtained:
**predicted** (BLAST or DeepHost), **source-provided** with no recorded method,
or **missing**. PBI-Scope attaches it to every phage–host association as
`Host_Evidence` and `Host_Method`, so predicted hosts can be filtered out of
training data. See the
[Host Resolution](../../../docs/database/host-resolution.md#host-evidence-provenance)
documentation.

**Licence: Apache-2.0, © the PhageScope authors** — not the MIT licence of the
rest of this repository. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
Redistributed in this reduced form with the permission of the PhageScope team.

## Contents

| File | What it is |
|---|---|
| `phagescope_host_provenance_2026-12-02.parquet` | 1,350,636 records, four columns (6.6 MB) |
| `phagescope_host_provenance_2026-12-02.parquet.json` | derivation sidecar: source URL and checksums, counts, and the two columns that are restored rather than stored |
| `upstream/` | the PhageScope package's `README.md`, `manifest.json`, `data_dictionary.tsv` and `SHA256SUMS`, unchanged |
| `LICENSE`, `NOTICE` | Apache-2.0 text, attribution and the statement of changes |

Columns: `Phage_Accession`, `Source_Database`, `Host_Evidence`
(`predicted` / `source_provided_unspecified` / `missing`), `Host_Method`
(`BLAST` / `DeepHost` / `unspecified` / empty).

| `Host_Evidence` | Records | Share |
|---|---:|---:|
| `predicted` | 820,551 | 60.75% |
| `source_provided_unspecified` | 512,327 | 37.93% |
| `missing` | 17,758 | 1.31% |

## Read this before using the labels

- **`source_provided_unspecified` is not "experimentally validated".** The
  snapshot records no per-association experimental evidence, so an
  experiment-only subset cannot be derived from it. Some source-provided hosts
  may themselves be predictions.
- **Match on `(accession, source database)`, never on accession alone.** IMG/VR
  and MetaVR share 22,720 `IMGVR_UViG_*` accessions, and every one of those
  pairs disagrees on evidence.
- **The snapshot is dated 2026-12-02**; the bulk data a given PBI-Scope build
  downloads may be older or newer. A match links a record to *this* snapshot's
  provenance; it does not prove the label was the same at another date.
- `Host_Evidence` is independent of — in practice anti-correlated with — the
  host-resolution `Confidence` PBI-Scope assigns when parsing host names.

## Why only four columns

The PhageScope team agreed to its redistribution in this reduced form, and it is
what the pipeline needs. Two of the dropped columns are recoverable without loss,
and the derivation script verifies this before dropping them:
`snapshot_date` is the same for every record, and `experimental_evidence_status`
is fully determined by `host_evidence` (`not_applicable` for `missing`,
`not_recorded` otherwise). Both mappings are stored in the sidecar.

What *is* lost is the host string, so reconciliation against this file matches
on the key alone. To also verify that each record's host agrees with the
snapshot, set `host_provenance.source: archive` in `workflow/config/config.yaml`;
the pipeline then downloads the full public package, checked against a pinned
SHA-256.

## Regenerating and verifying

```bash
python3 workflow/scripts/preprocessing/fetch_host_provenance.py \
    --url https://phagescope.deepomics.org/public-downloads/host-provenance/phagescope-host-provenance-2026-12-02.tar.gz \
    --sha256 24dfe9afdecff41c4cefe73781adb3f0340ae0fc696ac89f02bfc55ac8614ab0 \
    --archive-dir /tmp/host-provenance \
    --output workflow/resources/host_provenance/phagescope_host_provenance_2026-12-02.parquet \
    --profile vendored
```

This verifies the archive against the pinned checksum and every file against the
package's own `SHA256SUMS`, then checks the derived row and evidence counts
against `upstream/manifest.json`. `upstream/SHA256SUMS` lists files of the
original package that are not shipped here; the four that are can be checked
with `sha256sum -c --ignore-missing SHA256SUMS` inside `upstream/`.

## Citation

Cite the PhageScope papers (Wang *et al.*, *Nucleic Acids Research* 2024,
doi:10.1093/nar/gkad979, and 2026, doi:10.1093/nar/gkag1226) and name this
snapshot by its date and URL.
