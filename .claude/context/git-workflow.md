# Git & change workflow

Agreed 2026-12-02. `main` is the cited, releasable branch: a Zenodo DOI points at it and the paper
tells readers to clone it, so **main must always build and pass CI**.

## Branch-per-unit-of-work

1. Branch from up-to-date `main`. Naming:
   - `rev/<point>-<slug>` for paper-revision work, e.g. `rev/r1.1-provenance-stats`
   - `feat/`, `fix/`, `docs/`, `test/`, `refactor/` otherwise (matches the commit prefixes)
   One reviewer point (or one logical change) per branch — small branches review and revert cleanly.
2. Conventional commits (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`), as in `CONTRIBUTING.md`.
3. Run `python -m pytest tests/ -v` locally before pushing.
4. Push with `git push -u origin <branch>`, open a PR filling the repo template.
5. Let CI finish (builds the image, runs `Snakefile.ci` on 2 sources, then the smoke tests, ~40 min).
   Never merge red CI; never skip or disable a test to get green.
6. **Squash merge** into `main` so each point lands as one reviewable commit, then delete the branch.

Ask before: pushing, opening a PR, merging, tagging, or starting a full pipeline run.

## Releases

Tag `main` (`vX.Y.Z`, bump `__version__` in `src/pbi/__init__.py`) when submitting the revision, so
the manuscript cites a frozen, archived version rather than a moving branch. Zenodo picks up the
GitHub release automatically. The journal requires the software to stay available for two years
after publication, and the archived version plus test data must be reachable from the abstract's
availability section.

## What does and does not belong in git

- **In git:** code, tests, docs, and the *scripts and result files* for benchmarks — reviewers asked
  for resource numbers, so they must be reproducible, not pasted into the paper from a terminal.
- **Never in git:** the manuscript, reviews, and any text derived from them. Those live in
  `.claude/local/` (excluded via `.git/info/exclude`). The paper is unpublished and confidential.
- Pipeline outputs under `data/` stay out, as today.

## While the paper is under review

The repo is public and reviewers may look at it. Keep `main` tidy and its history readable; avoid
force-pushing `main`. Work in progress is fine on branches.
