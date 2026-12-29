# Machine-learning datasets

PBI-Scope does not train models. It hands you **phage–host pairs, negatives and sequences** in a
form a model can consume, and it records enough about each pair for you to choose them carefully.
This page covers the three decisions that matter more than the model, then how to feed the result
to PyTorch without loading it all into memory.

!!! tip "Worked example"
    Notebook [`03_ml_streaming.ipynb`](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/03_ml_streaming.ipynb)
    runs every step below on the real database and **measures** the traps described here rather
    than asserting them. Read it alongside this page.

```python
from pbi import quick_connect, NegativeExampleGenerator

retriever = quick_connect()
```

## 1. Choose positives by evidence

Every row of `phage_host_associations` is a *recorded* host, but most were **predicted upstream**
by PhageScope (BLAST or DeepHost) rather than reported by the source database. Each pair says
which, in two columns:

| `Host_Evidence` | Meaning | Share of associations |
|---|---|---|
| `source_provided_unspecified` | host given by the source database; how it was established is not recorded | ~36% |
| `predicted` | assigned by BLAST or DeepHost (`Host_Method` says which) | ~64% |
| `private_user_supplied` | from your own private data | — |
| `missing` | no usable host string upstream | — |

Shares are from the current build; notebook 03 section 2 prints the exact figures.

Pass `host_evidence=` to keep only the kinds you want. It is accepted by
`get_phage_host_pairs`, `get_phage_host_pairs_iterator`, `get_phage_host_metadata`, both dataset
classes, the matching `APIClient` methods and the `/phage-host-pairs` and `/phage-host-metadata`
endpoints (repeat the query parameter for several values).

```python
positives = retriever.get_phage_host_metadata(
    where_clause="p.Completeness IN ('Complete', 'High-quality')",
    host_evidence=["source_provided_unspecified", "private_user_supplied"],
    limit=5000,
)
# get_phage_host_metadata names the species column Host_Species; the negative generators and
# get_phage_host_pairs call it Species_Name. Align them before concatenating.
positives = positives.rename(columns={"Host_Species": "Species_Name"})
positives["Label"] = 1
positives[["Phage_ID", "Phage_Source", "Host_ID", "Species_Name", "Host_Evidence", "Host_Method"]].head()
```

The default, `None`, keeps every pair.

!!! warning "Three things to know before filtering"
    - **`source_provided_unspecified` is not "experimental".** The upstream snapshot records no
      per-association experimental evidence, so there is no `experimental` value — passing one
      raises.
    - **Evidence is not `Confidence`**, and the two are close to anti-correlated: every predicted
      host resolves at confidence 0.70, while the low-confidence fallback path is almost entirely
      source-provided. Filtering on confidence alone keeps every prediction.
    - **A database built without host provenance raises** rather than returning an empty result.

    If you train on unfiltered pairs, say so: the model is partly learning BLAST's and DeepHost's
    decision boundaries. Background in [Host Resolution](../database/host-resolution.md#host-evidence-provenance).

**Identify a phage by `(Phage_ID, Source_DB)`**, never `Phage_ID` alone: IMG/VR and MetaVR share
22,720 `IMGVR_UViG_*` identifiers, often with different hosts and evidence. The `pbi` methods
already join this way; your own SQL must too.

**Lifestyle** takes the values `virulent` and `temperate`, plus `-` (no call) and `filtered` for
some MetaVR records. Filter on `Lifestyle IN ('virulent', 'temperate')` when you need a binary
label.

## 2. Generate negatives — and know what they teach

No *public* database records which phages do not infect a host, so negatives are sampled.
`NegativeExampleGenerator` checks every candidate against **all** recorded associations, not only
the positives you pass, so a real interaction you filtered out of the positives can never come back
as a negative.

!!! tip "Laboratory-tested negatives beat sampled ones — use them if you have them"
    A private dataset can state that a phage was tried on a strain and failed. Label those pairs
    `no_infection` (or another label from the denial list in
    [Private Data Ingestion](private-data-ingestion.md#labels-that-deny-an-interaction)) and read
    them back with `get_private_interactions(asserts_interaction=False)`. They are not sampled, so
    none of the caveats below apply to them: no risk of an untested true interaction among them, and
    no sampling rule for a model to rediscover. Prefer them, and fall back to sampling for whatever
    they do not cover.

!!! note "A pair that interacts only under an antibiotic is neither a positive nor a negative"
    Since 0.10.0 a private source can record what was applied to the bacterium
    (see [Private Data Ingestion](private-data-ingestion.md#optional-columns-for-an-antibiotic-a-dose-and-a-readout)).
    Such an interaction stays out of `phage_host_associations`, so it never becomes a positive
    label: the phage was not shown to clear that host on its own. It *is* excluded from sampled
    negatives, because a pair known to interact when the host is perturbed is a poor negative.

    So the set that labels your positives and the set the generators avoid are not the same set,
    on purpose. If you want the conditioned observations, read them with
    `get_private_interactions(has_condition=True)` and treat them as their own class; what was
    applied and what was measured come from `get_interaction_conditions()` and
    `get_interaction_measurements()` on the same `Interaction_ID`.

| Strategy | Method | How a negative is drawn | What to watch |
|---|---|---|---|
| Random | `generate_random_negatives` | any phage × any host not recorded together | some may be untested true interactions |
| GC-based | `generate_gc_based_negatives(min_gc_difference=20.0)` | host GC differs from the phage's by ≥ the threshold | **easy by construction** — see below |
| Taxonomy | `generate_taxonomy_based_negatives` | host species differs from the phage's known hosts | inherits any bias in the recorded hosts |
| Mixed | `generate_balanced_dataset(strategy='mixed')` | a third of each | mixes the caveats too |

**Seed it.** Pass `seed=` to the generator (or per call) and the same inputs give the same
negatives; `generate_balanced_dataset` defaults to `seed=42`. Without a seed every run differs.

**Always pass `positive_pairs`.** Called without them, `generate_balanced_dataset` fetches *every*
association with full phage and host sequences — over a million pairs.

```python
gen = NegativeExampleGenerator(retriever, seed=42)
negatives = gen.generate_random_negatives(positives, ratio=1.0)   # Label = 0

# or positives and negatives in one call, shuffled and labelled
dataset = gen.generate_balanced_dataset(positive_pairs=positives, strategy="random")
```

!!! danger "GC-based negatives + GC features = a model that learns the sampling rule"
    Recorded phage–host pairs have similar GC content; GC-based negatives, by construction, do not.
    Any feature carrying GC difference then separates the classes almost perfectly. In notebook 03,
    the same model on GC-based negatives scores ROC-AUC **≈ 1.00 with GC features and ≈ 0.71
    without** — the first number measures the sampling rule, not biology. Either use another
    strategy, or leave GC features out and report it.

## 3. Split so the test set is genuinely unseen

A random train/test split puts pairs of the same host species on both sides, and the model is
rewarded for recognising the host rather than the interaction. Split by group instead — host
species is the simplest:

```python
from sklearn.model_selection import GroupShuffleSplit

split = GroupShuffleSplit(n_splits=1, test_size=0.2, random_state=42)
train_idx, test_idx = next(split.split(dataset, dataset["Label"], groups=dataset["Species_Name"]))
```

In notebook 03 the same features score 0.04–0.06 ROC-AUC higher on a random split than on a
host-disjoint one, for nothing. The notebook also shows the split expressed in SQL
(`hash(h.Species_Name) % 5 = 0`), which works for datasets too large for a DataFrame.

Splitting on phage similarity matters too. `Cluster` / `Subcluster` are available but coarse;
species-level phage groupings (vOTUs) are not ingested yet — see [Future Steps](../future-steps.md).

## 4. Feed sequences to a model

Metadata queries are cheap. Sequences are not — a pair carries a full host genome of several
megabases — so for anything beyond a few thousand pairs, stream.

| You want | Use |
|---|---|
| a DataFrame of pairs with sequences, small | `get_phage_host_pairs(where_clause, limit=…, host_evidence=…)` |
| fixed-size DataFrame batches | `get_phage_host_pairs_iterator(batch_size=…)` |
| a PyTorch `IterableDataset` (one pass, constant memory) | `retriever.create_streaming_dataset(...)` |
| a PyTorch `Dataset` (random access, shuffling, metadata cached) | `retriever.create_indexed_dataset(...)` |

```python
from torch.utils.data import DataLoader

test_ds = retriever.create_indexed_dataset(
    where_clause="hash(h.Species_Name) % 5 = 0",
    host_evidence=["source_provided_unspecified"],
    transform=kmer_profile,                 # optional: sample dict -> features
    missing_hosts_csv="skipped_pairs.csv",  # records every pair that could not be served
)
loader = DataLoader(test_ds, batch_size=32, shuffle=True)
```

- **Transforms** turn each sample into model input as it is produced, so whole genomes never
  accumulate. Notebook 03 section 6 has a 3-mer profile transform you can copy.
- **Missing sequences are skipped with a warning, not an error.** Pass `missing_hosts_csv` and read
  it after an epoch rather than trusting the sample count.
- **Host genomes come back whole on every path, including these datasets.**
  `PhageHostStreamingDataset`, `PhageHostIndexedDataset`, `get_phage_host_pairs`,
  `get_phage_host_pairs_iterator`, `query_phage_host_pairs`, `get_host_sequences`,
  `get_host_sequence` and the `/phage-host-pairs` endpoint all default to the whole assembly. Pass
  `host_contig_mode="first"` to get only the longest contig; nothing gives you less by default.

    !!! warning "If you trained a model before 0.9.0, your host sequences have changed"

        Until 0.9.0 the two dataset classes returned **the first contig in file order** — not the
        longest, and not the assembly — with no parameter to change it and no warning. That is the
        whole genome for a complete assembly, which most public host genomes are, but on a draft
        assembly it was a fraction of one: over the 200 draft assemblies of an external laboratory
        dataset the longest contig was a median 10.6% of the genome, and the first contig can be
        smaller still.

        **A run that included Scaffold or Contig hosts (106,742 of the 1,252,358 links) or private
        draft assemblies was trained on partial genomes.** Re-run it, or pin the old shape with
        `host_contig_mode="first"` — though note even that is not identical, because it now returns
        the *longest* contig rather than whichever happened to be first in the file.

Columns returned with each pair: `Phage_ID`, `Host_ID`, `Phage_Source`, `Phage_Source_Type`,
`Phage_Length`, `Phage_GC`, `Phage_Taxonomy`, `Phage_Completeness`, `Phage_Lifestyle`,
`Phage_Cluster`, `Phage_Subcluster`, `Species_Name`, `Host_Assembly_Level`, `Host_Length`,
`Host_GC`, `Host_RefSeq_Category`, `Host_Evidence`, `Host_Method`, plus `Phage_Sequence` and
`Host_Sequence`.

!!! note "Private data"
    Private phages and host strains are measured at ingestion, so they carry `Length` and GC like
    public rows and the negative generators can draw them. The generators still sample over the
    *whole* database, so a draw of a few hundred negatives from 1.35 M phages will rarely land on
    your own records: restrict the pool yourself if you want negatives inside your dataset — or,
    better, supply laboratory-tested ones. See
    [Private Data Ingestion](private-data-ingestion.md).

## Measure what your negatives are worth

If you have a dataset of laboratory-tested pairs with **both** outcomes, ingested through the
private-data path, `scripts/compare_negative_strategies.py` holds the positives, features, model and
splitting rule fixed and varies only the negatives — laboratory-verified, GC-sampled, random:

```bash
python scripts/compare_negative_strategies.py --source-db MyLab
```

On a published panel of 105 *Klebsiella* phages against 200 clinical strains (10,006 tested pairs,
333 interactions), with the GC and length columns as features and host-disjoint 5-fold grouping:

| Negatives | Random forest ROC-AUC | Logistic regression |
|---|---|---|
| Laboratory-verified non-interactions | **0.693 ± 0.057** | 0.650 ± 0.055 |
| GC-sampled (≥ 10 points apart) | 0.902 ± 0.014 | 0.835 ± 0.019 |
| Random | 0.676 ± 0.056 | 0.616 ± 0.054 |

Two things to take from it. GC-based sampling added **0.21 ROC-AUC** over real negatives — the model
was largely recovering the sampling rule. Random sampling landed within noise of the real negatives,
which is why it is the safer default. And the generator's own default threshold of 20 points
produced **no candidate pair at all** here: within one host genus the largest phage–host GC
difference available was 18.2 points. A heuristic that only fires across distant GC regimes cannot
make negatives for the within-genus problem host-range prediction usually is.

## Checklist before reporting a result

- [ ] Which `host_evidence` values were kept, and why
- [ ] Negative strategy, its parameters and the seed
- [ ] GC features excluded if negatives were GC-based
- [ ] Split grouped by host (and ideally by phage similarity), not random
- [ ] Phages identified by `(Phage_ID, Source_DB)`
- [ ] The build used — `pbi_version`, `git_commit` and snapshot date, see
      [notebook 06](https://github.com/ThibaultSchowing/PBI-Scope/blob/main/notebooks/06_reproducibility.ipynb)

## See also

- [`pbi` package guide](pbi-package.md) — every retrieval method
- [Database overview](../database/overview.md) — tables, keys and views
- [Notebooks](../notebooks.md) — what each notebook shows and checks
