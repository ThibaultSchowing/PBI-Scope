# Future Development Steps

This page outlines planned improvements and future development directions for the PBI project.

## Docker Security Improvements

### User Management
- Implement non-root user execution within containers
- Add proper user permission management for data volumes
- Configure read-only file systems where appropriate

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
- Automated testing on pull requests
- Code quality checks and linting
- Documentation build verification
- Container image build validation

### Continuous Deployment
- Automated deployment to staging environment
- Container registry integration
- Automated version tagging and releases
- Documentation deployment automation

### Quality Assurance
- Integration tests for API endpoints
- Database integrity tests
- Performance regression testing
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
- Authentication and authorization (JWT, OAuth)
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

### Build Configuration

- **Make the per-source data-profiling reports opt-out.** `reports/<feature>_report.html` is the
  heaviest stage of the whole build at 52 GiB of RAM per task, and a user who only wants the
  database and sequences does not need it — but the reports are listed in `rule all`, where they
  also *trigger* the download and merge of the metadata tables, so removing them means also
  requesting the `<feature>_merged_output` files. A `reports.enabled: true|false` key in
  `workflow/config/config.yaml`, with `rule all` requesting the merged metadata either way, would
  turn a 64 GB RAM requirement into a 48 GB one with a single setting. See
  [Requirements](guides/installation.md#requirements).

### Private Data: Enrichment and Ingestion Experience

Private sources are ingested with only the identifiers, host names and labels the user supplies, so
private rows carry no sequence statistics at all (`fact_phages.Length` and `GC_content`, and
`dim_hosts.Genome_Length`, are `NULL`) and none of the annotation that public records inherit from
PhageScope. The sequences are present and retrievable, but anything that filters, sorts or samples on
those fields — GC-difference-based negative sampling included — silently leaves private records out.

- **Compute basic metrics at ingestion.** Genome length, GC content, contig count: cheap, already
  derivable from the files being validated, and enough to make private rows comparable with public
  ones.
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

## Timeline and Priorities

**Short-term (Next 3 months)**
- Docker security improvements (user management, specific tags)
- Basic CI/CD pipeline setup
- ML container prototype

**Medium-term (3-6 months)**
- Complete CI/CD implementation
- Security scanning integration
- Specialized analysis containers

**Long-term (6+ months)**
- Advanced API features
- Web-based UI
- Community platform
- Integration with external platforms

## Contributing

We welcome contributions to any of these future development areas. If you're interested in working on any of these features, please:

1. Open an issue to discuss your proposal
2. Check existing issues and pull requests
3. Follow our contributing guidelines
4. Submit a pull request with your changes

For questions or suggestions about future development, please open an issue on our [GitHub repository](https://github.com/ThibaultSchowing/PBI-Scope/issues).
