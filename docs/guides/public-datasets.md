# Public Datasets

PBI-Scope can turn a published phage–host or phage–antibiotic dataset into a
private source, ready to ingest beside your own. Each one has an **adapter**: a
pinned download, a checksum check, a conversion, and a set of counts the
conversion asserts rather than hopes for.

```bash
pbi datasets list                       # what is available, and under what licence
pbi datasets show bulssico_pas          # the declaration, citation and what it omits
pbi datasets fetch bulssico_pas         # download, verify, convert, validate
```

!!! warning "Nothing is redistributed here"
    No adapter ships data. The command downloads the deposit from its archive,
    which keeps the data with their authors and keeps this repository small — a
    copy would also drift from the archive without anybody noticing.

## What `fetch` does

1. **Checks the optional dependencies** an adapter needs, before downloading
   anything — a missing `openpyxl` should not be discovered after 350 MB.
2. **Checks the licence.** A licence whose only obligation is attribution
   (CC0, CC BY, MIT, …) proceeds. Anything else, *including a licence the tool
   does not recognise*, needs `--accept-licence`. It fails closed on purpose:
   treating a restrictive licence as permissive distributes somebody's data
   against their terms, while the opposite costs you one flag.
3. **Downloads each file and verifies its MD5 before moving it into place**, so
   an interrupted download never becomes a cached copy that later runs trust.
4. **Converts**, asserting the published counts.
5. **Validates** the written source the way `pbi validate-private` does.

Downloads are cached in `<private root>/.dataset-cache`, so a second fetch
re-verifies rather than re-downloads. The destination is
`$PBI_PRIVATE_DATA_DIR` (or `./private_data`), never anything under
`DATA_PATH`: pipeline outputs are immutable.

!!! info "The directory name is the `Source_DB`"
    `validate_private_source` reads a source's name from its directory and
    refuses a `metadata.csv` that disagrees, so the two cannot be chosen
    independently. An adapter's name is both, and `--into` chooses the *root*,
    not the directory.

## Available adapters

| Name | What it is | Licence | Download |
|---|---|---|---|
| `klebsiella_panel` | 105 *Klebsiella* phages × 200 clinical strains, 12,970 pairs tested in the laboratory — including **9,673 tested non-interactions** | CC BY 4.0 | 343 MB |
| `bulssico_pas` | Phage–antibiotic synergy: 1,556 individual lysis plaques and 16,429 individual cells under sublethal cephalexin, ciprofloxacin and ceftazidime | CC0 1.0 | 0.8 MB |

### `klebsiella_panel`

The reason to have it is the second outcome. PhageScope records interactions,
observed or predicted, with no category for a pair that was *tested and did not
interact*, so this panel is the only way to check negative sampling against real
negatives — which is what
[`scripts/compare_negative_strategies.py`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/scripts/compare_negative_strategies.py)
does.

### `bulssico_pas`

The dataset the v0.10 interaction schema was designed against. It exercises
every part of it that a host-range matrix cannot: raw per-observation rows with
their summaries beside them, two metrics measured on the same cell, a relative
dose, and a host with no genome.

## Reading an adapter before you trust it

`pbi datasets show <name>` prints four things worth reading:

**The reference genomes.** Many published datasets give measurements and no
sequences, while a private source requires a `phage.fasta`. Those genomes come
from NCBI, and a wrong accession is a wrong genome that joins confidently — so
each accession is pinned together with the **length and checksum of the sequence
it must contain**, and a mismatch stops the conversion. The digest is taken over
the sequence, not the downloaded bytes, because NCBI's line wrapping, record
description and version suffix are all free to change without the genome
changing.

**What the adapter omits, and why.** A reader comparing the row count against
the paper is owed the reason. For `bulssico_pas` these include two that are
worth knowing in general:

- a figure whose phage is an **engineered reporter strain** with no deposited
  genome. Recording it under its parent's accession would attribute
  measurements to a sequence that is not the one assayed;
- a figure that is an **antibiotic-only dose-response with no phage at all**. An
  interaction is a phage and a host, so there is no row for it — and since that
  was the dataset's only numeric dose, every dose this adapter writes is the
  qualifier `1/2 MIC` with no concentration. That is what a sublethal dose
  usually looks like in the literature.

**Where the organisms came from.** Only four of that deposit's twenty sheets
name a bacterial strain, and only one names a phage; the rest are in the paper's
figure legends. The adapter records, per sheet, whether the organism was read
out of a column or transcribed from a legend — because a mapping taken from
prose is a different kind of fact, and the one correction it produced is
instructive: that dataset's Figure 4 uses phage **T5**, not the HK620 of the
earlier figures.

**The quirks.** Each adapter lists the traps in its own files. Two that recur:
`'Ciprofloxacin '` written with a trailing space on one sheet and without on
every other (keying a dictionary on the raw string silently creates two
compounds), and column headers written with U+00B5 MICRO SIGN, which normalises
to Greek mu rather than to ASCII `u`.

## Adding an adapter

An adapter is one module under `src/pbi/datasets/`, declaring:

| Field | Why it is mandatory |
|---|---|
| `name` | the directory **and** the `Source_DB`, which cannot differ |
| `licence` | SPDX; decides whether `--accept-licence` is needed |
| `citation`, `paper_doi`, `data_doi` | ⚠️ the data DOI must be a **version** DOI. A concept DOI follows later versions, so every count you publish changes silently when the depositors publish a revision |
| `files` | URL, size and MD5 per file, verified before anything is written |
| `expected` | the counts a correct conversion produces, asserted afterwards |
| `convert()` | the only hand-written part |

Optional: `sequences` for reference genomes the deposit does not ship, `needs`
for an optional dependency, `omits` for what is left out and why, and `notes`
for the format's traps.

The shared helpers handle the rest: `download`, `safe_members` (which skips
resource forks and index files and refuses a member whose path escapes the
archive), `fetch_sequence`, `write_fasta`, `write_metadata` and `verdict`.
Register the module's name in `_load_adapters`; the package imports adapters by
explicit name rather than scanning its own directory, since importing whatever
happens to be there is how a stray file becomes an executed one.

Write the conversion against the
[private-data layout](private-data-ingestion.md), and expect to meet its rules
the hard way at least once — the two that catch everybody are the directory
name, above, and a host FASTA whose first header token must be the `Host_ID`.
