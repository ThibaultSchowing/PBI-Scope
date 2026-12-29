# Future Development Steps

This page outlines planned improvements and future development directions for the PBI project.

## Docker Security Improvements

### User Management

Compose already runs the pipeline and analysis services as the host user
(`user: "${UID:-1000}:${GID:-1000}"`), which is what keeps the data volumes owned correctly. Still
wanted:

- A `USER` directive in the images themselves, so they are non-root by default even when run
  directly with `docker run` rather than through compose
- Configure read-only file systems where appropriate (the `api` service already mounts its data
  read-only)

### Container Security
- Integrate Docker Scout for vulnerability scanning
- Implement automated security scanning in CI/CD pipeline
- Regular security audits of container images

### Image Versioning
- Move from `latest` tags to specific version tags
- Implement semantic versioning for container images
- Maintain version compatibility matrix
- Create versioned documentation for each release

### Additional Security Measures
- Implement secrets management for sensitive configuration
- Add network security policies
- Enable container resource limits by default
- Implement health checks for all services

## CI/CD Pipeline Preparation

### Continuous Integration

Already in place: the unit suite, the CI pipeline subset, the pipeline and API image builds and the
`mkdocs --strict` build all run on every pull request to `main` (`.github/workflows/ci.yml` and
`deploy-mkdocs.yml`). Still wanted:

- Code quality checks and linting (ruff / black, currently run by hand)
- Documentation link validation

### Continuous Deployment
- Automated deployment to staging environment
- Container registry integration
- Automated version tagging and releases
- Documentation deployment automation

### Quality Assurance

The API endpoints and the database contract are both covered — `tests/test_api.py`,
`scripts/ci_api_smoke.py` and the data-contract tests run against a real CI build, and
`validate_db.py` reports on every build. Still wanted:

- Performance regression testing — the benchmark harness measures a run but nothing compares runs
- Documentation link validation

## Specialized Container Development

### Machine Learning / AI Applications

**ML Training Container**
- Pre-configured environment for phage-host interaction prediction
- GPU support for deep learning models
- Pre-installed ML frameworks (TensorFlow, PyTorch, scikit-learn)
- Example notebooks and training pipelines
- Model versioning and experiment tracking

**ML Inference Container**
- Lightweight container for model deployment
- REST API for model predictions
- Batch prediction capabilities
- Model serving with TensorFlow Serving or similar

### Specialized Analysis Containers

**Genomic Analysis Container**
- Pre-installed bioinformatics tools (BLAST, HMMER, etc.)
- Phylogenetic analysis capabilities
- Comparative genomics tools
- Sequence alignment and annotation tools

**Visualization Container**
- Interactive visualization tools
- Dashboard for data exploration
- Network analysis and visualization
- Report generation tools

### Workflow-Specific Containers

**Data Update Container**
- Automated data refresh from source databases
- Incremental update capabilities
- Data validation and quality checks
- Automated notification on completion

**Export Container**
- Specialized data export formats
- Batch export capabilities
- Integration with external databases
- Data transformation tools

## Additional Features

### API Enhancements

API-key authentication exists (`PBI_API_KEY`, enforced on every non-exempt route) and long BLAST
searches already run as asynchronous jobs. Still wanted:

Private sequences are served since 0.8.1: the `api` service mounts `./private_data:/private-data:ro`
and the app passes the private phage mapping to the retriever, so a private phage answers on its
sequence endpoint instead of returning `404` while sitting in the database. Removing those two lines
withholds them again, since this widens what the shared surface exposes.

Still wanted:

- Richer authentication and authorization (JWT, OAuth) for multi-user deployments
- Rate limiting and quota management
- Advanced query builder interface
- GraphQL endpoint
- WebSocket support for real-time updates
- API versioning

### Database Improvements
- Incremental data updates
- Data versioning and history tracking
- Advanced indexing strategies
- Query optimization
- Materialized views for common queries

### Ingesting vOTUs for Leakage-Free Train/Test Splits

PhageScope 2.0 publishes viral operational taxonomic units (vOTUs) — the MIUViG species-level
grouping, at least 95% average nucleotide identity over at least 85% of the shorter genome,
computed with vclust — and recommends them as the species-level grouping. The annotated genomes
form 607,395 vOTUs, and the mapping is distributed as a downloadable table. **PBI-Scope does not
ingest it.**

It matters most for machine learning. A model trained on phage–host pairs and evaluated on a random
split will usually have near-identical genomes on both sides of it, and will score far better than
it deserves. The grouping PBI-Scope exposes today, `Cluster` / `Subcluster`, is a weaker instrument
for this: measured against the vOTU partition on a 50,923-genome benchmark, the MMseqs2 subclusters
reach an adjusted Rand index of 0.17, and in a test on 1,000 circularly permuted RefSeq genomes
vclust placed every copy with its original where the subclusters placed 174
([PhageScope 2.0](https://doi.org/10.1093/nar/gkag1226)). Those cluster identifiers are also
recomputed for each release, so a split made against one release cannot be reproduced against the
next.

What it needs: a download step for the vOTU table, pinned by checksum the way every other source
is; a dimension table keyed on `(Phage_ID, Source_DB)` carrying the vOTU and its representative
flag; exposure through the `pbi` package and the REST API both as a filter and as a group key for
splitting; and a notebook showing a vOTU-disjoint split beside the host-species split used today.
Only the annotated records carry a vOTU — mapped records are linked to a representative instead —
which is a further reason to state in the documentation which collection a build covers.

### Build Configuration

The three items below are all about the same thing: a build currently costs 82 GiB of RAM and
413 GiB of disk at peak because it always does everything. Most users want a subset, and each
switch below removes a large, well-understood chunk of that cost.

- **Replace the per-source data-profiling reports with a marker file.** `reports/<feature>_report.html`
  is the heaviest stage of the whole build at 52 GiB of RAM per task — the profiling of ~50,000
  sampled phages is what drives the peak — and the reports were only ever a convenient intermediate
  check. They cannot simply be dropped, because they are listed in `rule all` where they also
  *trigger* the download and merge of the metadata tables. The fix is to invert that: have `rule all`
  request the `<feature>_merged_output` files directly and let the profiling stage write a cheap
  `.done` marker (or a small summary, JSON or a few lines of text) instead of a full HTML profile.
  A `reports.enabled: true|false` key in `workflow/config/config.yaml` would then make the HTML
  opt-in rather than mandatory. This alone takes the build's memory requirement from 64 GB to 48 GB.
  See [Requirements](guides/installation.md#requirements).

- **A switch for building the BLAST databases.** The BLAST databases are **132.2 GiB of the 278 GiB
  retained product** — by far the largest single item, and useless to anyone who only wants
  metadata, sequences or machine-learning datasets. A `blast.enabled` key (default `true`, so
  current behaviour is unchanged), with per-database granularity if it is cheap —
  `blast.phages` / `blast.proteins` / `blast.hosts` — would let a build finish at 146 GiB. The local
  host-range screening features must then fail with a clear message naming the switch, rather than
  a missing-file error.

- **A switch for the protein sequences, so a build can be DNA-only.** The protein side is the other
  large cost: 70.5 million records, a 26.8 GiB BLAST database, and a protein lookup table that needs
  **42.8 GiB of RAM and 17 minutes** to build when it is first used. A user studying genomes does not
  need any of it. A `proteins.enabled` key (default `true`) should skip the protein downloads, the
  protein merge, the protein index and the protein BLAST database, and the `pbi` package should
  avoid materialising the protein lookup table unless a protein method is actually called —
  reporting a clear "this build has no protein data" error otherwise. Worth measuring separately:
  how much of the 82 GiB peak is protein handling, so the DNA-only requirement can be stated rather
  than estimated.

### Curating Interactions Inherited from Upstream

PhageScope records that a phage–host interaction exists, but for most records it does not record
**how** that was established: the evidence type is `predicted` or `source_provided_unspecified`, and
no record in the current snapshot is marked as experimentally verified. A user who knows from their
own bench work that a particular inherited interaction is laboratory-confirmed has no way to say so,
and no way to correct one they know to be wrong.

**Proposed:** let a user annotate an inherited association without editing upstream data.

- A `modified_by_user` field on the association, recording who changed what and when, so a curated
  value is never mistaken for an upstream one. Evidence filtering must treat it as its own category
  rather than folding it into `source_provided`.
- A **reset** that drops local curation and returns the association to the ingested value, so a
  build can always be shown to match upstream.
- Curation must survive a rebuild, which means it cannot live in a table the pipeline recreates;
  it belongs with the private-data layer, which is already the mechanism for user-supplied facts.

### Serving a Build and Accepting New Interactions

Today a build is produced on one machine and private data arrive as files placed in a mounted
directory before the pipeline runs. For a wet-lab group, the natural shape is the opposite: a
PBI-Scope instance running on a server that a laboratory can **add newly measured interactions to**
as they are produced, without a rebuild and without touching the filesystem by hand.

This is a larger piece of work than it looks, and the honest prerequisites are:

- an authenticated write path through the REST API, which today is read-only;
- validation at the point of entry, with the same checks the private-data ingestion performs;
- an incremental update of the database and indexes rather than a full rebuild;
- provenance for every submission, which overlaps with the curation item above.

### Automatic Retention of Run Evidence — done in 0.8.1

Snakemake deletes a rule's outputs before re-running it. That is correct behaviour, but it means a
partial or exploratory re-run can destroy the logs, reports and CSV summaries of the previous
build, which are the only record of what that build contained. Several of them are not
reproducible without re-running the whole pipeline: `reports/host_status_report.csv`,
`csv/host_metadata.csv`, `csv/assembly_metadata.csv` and `csv/pipeline_run_provenance.csv`.

This used to be a human convention: nothing in the workflow copied, rotated or protected
`pipeline_logs/`, and the operator was expected to remember. `protected()` was never the answer —
it makes an output read-only, which blocks the re-run instead of preserving the evidence.

`workflow/rules/retention.smk` now registers an `onstart` handler that copies `pipeline_logs/` to a
timestamped directory before the first job runs, and prunes to the last *N* copies. The four points
that had to be settled were settled as follows:

- **Cost.** About 1 GB per run, so `log_retention.keep` bounds it (five copies by default) and
  `log_retention.directory` / `PBI_LOGS_RETENTION_DIR` moves the root.
- **Scope.** Everything is copied, rather than a maintained list of the irreplaceable files, which
  would drift. `__pycache__` and the retention root itself are skipped.
- **When not to run.** `onstart` does not fire under `--dry-run`, which was verified rather than
  assumed. `PBI_LOGS_RETENTION=off` disables it outright.
- **Reporting.** The run log prints the destination and each pruned copy, and every copy carries a
  `RETENTION.json` recording when it was taken, from where, and how many files it holds.

One limit worth stating: the default root is inside `pipeline_logs/`, so it is on the same
filesystem as the originals. That guards against Snakemake deleting a file, not against losing the
disk — point the root at another mount for that.

### Sequence Encoding and Framework Interoperability

Models do not consume DNA as text. Every project that trains on PBI-Scope output therefore writes
the same conversion layer, and today that layer is entirely the user's to write.

**What the package does today**

- `PhageHostStreamingDataset` and `PhageHostIndexedDataset` both accept a `transform=` callable,
  applied to each sample as it is produced. The hook exists and works.
- `phage_host_collate_fn` assembles a batch by grouping each field into a list, which is what lets
  a batch hold mixed types (identifiers, metadata, sequences of different lengths).
- Sequences therefore reach the model as **variable-length strings**, and the batch as **lists of
  Python objects**.

**What the package does not do**

- **No encoders ship.** There is no one-hot encoder, no k-mer counter, no integer encoding, and no
  reverse-complement augmentation. `transform=` is an empty socket.
- **No fixed-shape batching.** Nothing pads or truncates to a declared length, and the collate
  function returns lists rather than arrays or tensors, so there is no path to a rectangular batch
  without writing one.
- **No TensorFlow or Keras path.** Both dataset classes derive from `torch.utils.data`, and the
  documented usage is PyTorch's `DataLoader`.

**Proposed**

1. **An encoding module** (`pbi.encoding`), a few composable callables usable directly as
   `transform=`, each documenting its output shape and dtype: one-hot over an explicit `A, C, G, T`
   order with a zero vector for unknown bases and padding; k-mer frequency vectors; ordinal
   encoding; optional reverse-complement augmentation. The alphabet order must be part of the
   documented contract, since a model trained under one order silently misreads data encoded under
   another.
2. **A fixed-shape batch assembler**, offered as an alternative collate function: pad or truncate
   to a declared maximum length and emit arrays or tensors. **Whether an over-long sequence is
   truncated or dropped must be an explicit, logged choice**, not an implementation detail — a
   quiet truncation changes what the model is trained on without changing any visible count.
3. **A TensorFlow/Keras equivalent**, if it can be done without a hard dependency. The retrieval
   layer is framework-agnostic; only the dataset wrappers are not. The natural form is
   `tf.data.Dataset.from_generator` over the same iterator with an explicit `output_signature`,
   with TensorFlow kept an optional extra so a PyTorch-only or framework-free install is unaffected.
4. **Document the memory arithmetic**, because it decides what is feasible. A dense one-hot
   encoding of a 7 Mbp bacterial genome in `float32` is about 112 MB **per sample**, so even a
   small batch exceeds what most machines will hold; `int8` cuts that to 28 MB, and packed or
   sparse representations further. Whole-genome dense encoding is a design choice with a price
   attached, and the documentation should state the price rather than let a user discover it.

### Private Data: Enrichment and Ingestion Experience

Private sources are ingested with the identifiers, host names, labels and basic sequence statistics
(length, GC content, contig count, measured at ingestion since v0.8.0), but none of the annotation
that public records inherit from PhageScope: no gene calls, protein functions, lifestyle,
completeness, terminators or tRNAs. Anything that filters or groups on those fields therefore
leaves private records out.

- **A pleasant way to add features on the fly.** A declarative, opt-in enrichment step — "annotate
  these private sources with X" — rather than a hand-written script per dataset.
- **Default to the tools PhageScope uses**, so private and public annotations are comparable rather
  than merely co-located (gene calling, protein function, lifestyle, completeness, terminators, tRNAs;
  see the PhageScope papers for the current set). Each enrichment should record which tool and version
  produced it, in the same spirit as the host-evidence provenance.
- **Clearer ingestion documentation**, with worked examples of the directory layout, a minimal
  `metadata.csv`, the phage-only case, and what each column does to the resulting rows.
- **Invalidate the manifest automatically when private data change.** `private_manifest.json`
  currently persists after files are edited, so a stale fingerprint can describe data that no longer
  matches; it should be detected and refreshed (or removed) as part of ingestion.
- **A machine-readable guide for AI agents** (a descriptive Markdown file shipped with the private-data
  documentation) describing the expected layout, column semantics and validation rules, so an agent
  asked to clean or reformat someone's dataset for ingestion has the contract in front of it instead
  of inferring it from the code.

### User Interface
- Web-based interface for database exploration
- Interactive query builder
- Data visualization dashboard
- User-friendly report generation

### Integration Capabilities
- Integration with Galaxy workflow platform
- Nextflow/Snakemake module publication
- Docker Hub automated builds
- Bioconda package publication

## Community and Collaboration

### Documentation
- Video tutorials and walkthroughs
- API usage examples in multiple languages
- Best practices guide
- Troubleshooting knowledge base
- **Rewrite `notebooks/04_data_release_exploration.ipynb` after the next data release.** The notebook
  demonstrates exploring a published release archive — the database without the sequence files — and
  the release layout has changed enough since it was written that it is better redone against the
  next archive than patched now. It is the one notebook still committed with failed cells
  (`tests/test_notebooks_committed.py` lists it as a known failure).

### Community Engagement
- Contributing guidelines
- Issue templates
- Discussion forum or chat
- Regular releases with changelogs

### Research Applications
- Published use cases and case studies
- Benchmark datasets
- Collaboration with research groups
- Integration with other phage databases

## Priorities

The order below is by what each item costs a user today, not by a calendar. The dated version of
this section listed "basic CI/CD pipeline setup" as upcoming work long after continuous integration
was running on every pull request, which is the hazard of promising months: the dates go stale
before the work does.

**Next** — each removes a cost a user pays on every build, and none needs new data:

- A `blast.enabled` switch, default on. The BLAST databases are 132 GiB of the 278 GiB a finished
  build keeps, and a user who only wants data pays for them anyway.
- Replacing the profiling reports with a marker file. They are the heaviest stage of the build at
  52 GiB of memory per task. The trap is that they also *trigger* the metadata download and merge,
  so they cannot simply be dropped.
- A `proteins.enabled` switch, default on. The protein lookup table costs 43 GiB and about 17
  minutes on first use, against 1.4 GiB for the phage one.

**After that** — correctness and convenience, in rough order of how often they bite:

- Keying protein sequences on `(Protein_ID, Source_DB)`, and rebuilding the protein BLAST database
  from a `Protein_ID`-first FASTA, so a hit can be traced to the protein it came from.
- A sequence converter (one-hot, k-mer, ordinal) and a fixed-shape batch assembler, so every
  consumer stops rewriting the same conversion layer.
- Closing the GFF3 index gaps (95.9% coverage, three distinct causes).
- Ingesting the vOTU table, so a train/test split can be made on the species-level grouping
  PhageScope 2.0 recommends rather than on sequence clusters that are recomputed every release.
- The private-data enrichment and ingestion work described above.

**Open-ended** — valuable, but none of it is on anyone's critical path: richer authentication, a
web interface, a GraphQL endpoint, deployment automation, and the community platform items below.

## Contributing

We welcome contributions to any of these future development areas. If you're interested in working on any of these features, please:

1. Open an issue to discuss your proposal
2. Check existing issues and pull requests
3. Follow our contributing guidelines
4. Submit a pull request with your changes

For questions or suggestions about future development, please open an issue on our [GitHub repository](https://github.com/ThibaultSchowing/PBI-Scope/issues).
