# Releasing

The release sequence has enough steps, and enough things that only happen once, that doing it from
memory has already gone wrong. This page is the checklist.

## Why the order matters

Three things are read **at the moment a release is published** and are not revisited afterwards:

- the **source tarball** GitHub builds from the tag, which it then caches;
- the **Zenodo record**, if the webhook is enabled — Zenodo archives what the tag pointed at when it
  minted the DOI;
- `CITATION.cff`, which feeds both the Zenodo record title and GitHub's *Cite this repository* box.

So the tag has to point at a commit that is already correct. Moving a tag afterwards fixes the
repository but not the published artefacts: the tarball needs the release re-saving, and the Zenodo
record cannot be updated at all. `v0.8.0` was published one commit early and had to be re-tagged,
which is where this page comes from.

## Checklist

1. **Everything is merged.** The release branch is merged into `main` and the tests are green on
   `main`, not only on the branch.

2. **Bump the version strings, in one commit, before tagging.** All four, or the released artefact
   disagrees with itself:

   | File | What to change |
   |---|---|
   | `src/pbi/__init__.py` | `__version__` |
   | `CITATION.cff` | `version` **and** `date-released` (the real release date, not a placeholder) |
   | `docs/index.md` | the version in the subtitle |
   | `docs/changelog.md` | close the section: `## [x.y.z] - YYYY-MM-DD`, not `unreleased` |

3. **Refresh the README release band.** The `> [!IMPORTANT]` block at the top of `README.md` names
   the version in prose, so it is the part that goes stale. The shields.io badge beside it reads the
   latest tag from the API and never does. Note that `setup.py` uses `README.md` as its
   `long_description`, so the band also appears on any PyPI page, where the GitHub alert degrades to
   a plain blockquote.

4. **Check `CITATION.cff` against Zenodo.** `doi` should be the **concept** DOI (it resolves to the
   latest version), not a version DOI, and `repository-code`, `url` and `title` should be what the
   project is actually called — these become the Zenodo record's own metadata.

5. **Tag the commit from step 2–3**, not an earlier one:

   ```bash
   git tag -a vX.Y.Z -m "PBI-Scope vX.Y.Z"
   git push origin vX.Y.Z
   ```

6. **Publish the release**, with notes written from the changelog. Keep them to what the software
   does; they are public.

7. **Afterwards**: confirm the Zenodo record exists and names the right version, and that the
   source tarball on the release page is the one you expect.

## Rebuilding images after a release

The provenance stamp is a build argument, so an image built without it records no revision:

```bash
export PBI_VERSION=$(sed -n 's/^__version__ *= *"\(.*\)"/\1/p' src/pbi/__init__.py)
export PBI_GIT_COMMIT=$(git rev-parse HEAD)
docker compose build pipeline analysis api
```

Do **not** add these to the `environment:` block of a service: a valueless entry resolves to `""`
and shadows the value baked in at build time, so `pipeline_run_provenance.csv` would record no
revision at all.

## Things that are not part of a release

- **Notebook outputs** that print the package version go stale on every bump. Nothing asserts them,
  so re-executing the notebooks is optional and belongs with a data rebuild rather than with a
  version bump.
- **A database rebuild** is only needed when the release adds tables or columns. The changelog's
  *Upgrading* notes say when.
