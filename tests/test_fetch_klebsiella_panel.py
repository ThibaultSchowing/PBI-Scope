"""Tests for the Klebsiella host-range panel adapter.

None of these touch the network. They build small archives shaped like the ones
on Zenodo, including the two traps that archive carries (macOS resource forks and
BLAST index files beside the FASTA files) and the one the phage files carry (56
of 105 are not newline-terminated), and check that the conversion handles each.

The counts of the real panel are asserted by the conversion itself at run time;
what is checked here is the conversion logic, which is what a reader's own
dataset will go through.

⚠️ **The conversion moved.** It used to be local functions in
``scripts/fetch_klebsiella_panel.py``; it is now
:mod:`pbi.datasets.klebsiella_panel`, adapter #1, and the script is a thin
wrapper that still works because its exact path is cited in material already
written. The logic these tests exercise did not change, so they are retargeted
rather than rewritten: ``panel`` below is a small shim giving the moved helpers
their former names and signatures, which also documents what moved where.
"""
from __future__ import annotations

import csv
import importlib.util
import sys
import types
import zipfile
from pathlib import Path

import pytest

from pbi import datasets as ds
from pbi.datasets import klebsiella_panel as adapter

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/fetch_klebsiella_panel.py"


def load_script():
    """Import the wrapper script, to check the published command line still works."""
    spec = importlib.util.spec_from_file_location("fetch_klebsiella_panel", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _shim() -> types.SimpleNamespace:
    """The former module surface, in terms of where each piece now lives."""
    return types.SimpleNamespace(
        # Moved to the shared package, because adapter two needs them too.
        fasta_members=lambda archive: ds.safe_members(archive, ".fasta"),
        verdict=lambda counts: ds.verdict(adapter.DATASET, counts, echo=lambda *_: None),
        # Still the adapter's own: specific to this deposit's layout.
        read_matrix=adapter.read_matrix,
        write_phage_fasta=adapter.write_phage_fasta,
        write_host_fasta=adapter.write_host_fasta,
        # Declarations, now fields of the Dataset rather than module constants.
        EXPECTED=dict(adapter.DATASET.expected),
        FILES={name: (spec.size, spec.md5) for name, spec in adapter.DATASET.files.items()},
        ZENODO_DOI=adapter.DATASET.data_doi,
        ZENODO_RECORD=adapter.ZENODO_RECORD,
        url_for=adapter._url,
        main=lambda argv: load_script().main(argv),
    )


panel = _shim()


def make_zip(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


class TestFastaMembers:
    def test_keeps_only_genuine_fasta_files(self, tmp_path):
        """klebsiella_genomes.zip ships BLAST indexes beside the 200 FASTA files."""
        archive = make_zip(tmp_path / "hosts.zip", {
            "klebsiella_genomes/": b"",
            "klebsiella_genomes/strainA.fasta": b">1_length=10\nACGT\n",
            "klebsiella_genomes/strainA.fasta.ndb": b"binary",
            "klebsiella_genomes/strainA.fasta.ntf": b"binary",
            "klebsiella_genomes/strainA.fasta.nto": b"binary",
            "klebsiella_genomes/strainA.fasta.not": b"binary",
            "__MACOSX/klebsiella_genomes/._strainA.fasta": b"resource fork",
        })
        assert panel.fasta_members(archive) == {
            "strainA": "klebsiella_genomes/strainA.fasta"
        }

    def test_rejects_a_member_that_would_escape_the_archive(self, tmp_path):
        archive = make_zip(tmp_path / "evil.zip", {"../outside.fasta": b">x\nA\n"})
        with pytest.raises(SystemExit, match="unsafe member"):
            panel.fasta_members(archive)

    def test_rejects_two_members_sharing_a_stem(self, tmp_path):
        archive = make_zip(tmp_path / "dup.zip", {
            "a/strainA.fasta": b">1\nA\n",
            "b/strainA.fasta": b">1\nC\n",
        })
        with pytest.raises(SystemExit, match="share the stem"):
            panel.fasta_members(archive)


class TestReadMatrix:
    def test_untested_cells_are_dropped_and_outcomes_are_labelled(self, tmp_path):
        matrix = tmp_path / "m.csv"
        matrix.write_text(",ph1,ph2\nhostA,1.0,0.0\nhostB,,1.0\n", encoding="utf-8")
        phages, hosts, outcomes = panel.read_matrix(matrix)
        assert phages == ["ph1", "ph2"]
        assert hosts == ["hostA", "hostB"]
        # the empty cell is absent entirely: untested is not a negative
        assert outcomes == {
            ("ph1", "hostA"): "infection",
            ("ph2", "hostA"): "no_infection",
            ("ph2", "hostB"): "infection",
        }

    def test_the_denial_label_is_one_pbi_recognises(self):
        """Otherwise a tested non-interaction is served as a link."""
        from pbi.private_data import is_non_interaction_label

        assert is_non_interaction_label("no_infection")
        assert not is_non_interaction_label("infection")


class TestWritePhageFasta:
    def test_records_are_newline_terminated(self, tmp_path):
        """56 of the 105 published phage files lack a trailing newline; glued
        together as given, one record's last line joins the next header and the
        record is lost."""
        archive = make_zip(tmp_path / "phages.zip", {
            "phages_genomes/p1.fasta": b">p1 whatever\nACGT",      # no trailing newline
            "phages_genomes/p2.fasta": b">p2 whatever\nTTTT\n",
        })
        members = panel.fasta_members(archive)
        out = tmp_path / "phage.fasta"
        written = panel.write_phage_fasta(archive, members, {"p1", "p2"}, out, "src")
        assert written == 2
        text = out.read_text()
        assert text.count(">") == 2, "a lost record means the newline fix regressed"
        assert text.splitlines() == [
            ">p1 Klebsiella phage p1 | Source: src", "ACGT",
            ">p2 Klebsiella phage p2 | Source: src", "TTTT",
        ]

    def test_the_first_token_of_each_header_is_the_phage_id(self, tmp_path):
        archive = make_zip(tmp_path / "phages.zip",
                           {"phages_genomes/p1.fasta": b">something else entirely\nACGT\n"})
        out = tmp_path / "phage.fasta"
        panel.write_phage_fasta(archive, panel.fasta_members(archive), {"p1"}, out, "src")
        assert out.read_text().split("\n")[0].split()[0] == ">p1"

    def test_a_multi_record_phage_file_is_refused(self, tmp_path):
        archive = make_zip(tmp_path / "phages.zip",
                           {"phages_genomes/p1.fasta": b">a\nAC\n>b\nGT\n"})
        with pytest.raises(SystemExit, match="expected one record"):
            panel.write_phage_fasta(archive, panel.fasta_members(archive), {"p1"},
                                    tmp_path / "out.fasta", "src")


class TestWriteHostFasta:
    def test_contigs_are_renamed_after_the_host(self, tmp_path):
        """Published assemblies are headed >1_length=..., which repeats in every
        file; the validator needs the first token to be the Host_ID and forbids a
        repeated identifier inside one file."""
        archive = make_zip(tmp_path / "hosts.zip", {
            "klebsiella_genomes/strainA.fasta": b">1_length=10\nACGT\n>2_length=4\nTTTT\n",
        })
        out_dir = tmp_path / "hosts"
        out_dir.mkdir()
        total, per_host = panel.write_host_fasta(archive, panel.fasta_members(archive),
                                                 {"strainA"}, out_dir, "src")
        assert (total, per_host) == (2, [2])
        headers = [l.split()[0] for l in (out_dir / "strainA.fna").read_text().splitlines()
                   if l.startswith(">")]
        assert headers == [">strainA", ">strainA_c2"]

    def test_identifiers_are_unique_within_the_file(self, tmp_path):
        archive = make_zip(tmp_path / "hosts.zip", {
            "klebsiella_genomes/s.fasta": b">1\nA\n>1\nC\n>1\nG\n",
        })
        out_dir = tmp_path / "hosts"
        out_dir.mkdir()
        panel.write_host_fasta(archive, panel.fasta_members(archive), {"s"}, out_dir, "src")
        ids = [l.split()[0] for l in (out_dir / "s.fna").read_text().splitlines()
               if l.startswith(">")]
        assert len(ids) == len(set(ids)) == 3


class TestVerdict:
    def test_matching_counts_succeed(self):
        assert panel.verdict(dict(panel.EXPECTED)) == 0

    def test_a_wrong_count_fails(self):
        counts = dict(panel.EXPECTED)
        counts["pairs"] = 10005
        assert panel.verdict(counts) == 1

    def test_the_pinned_expectations_are_self_consistent(self):
        e = panel.EXPECTED
        assert e["interactions"] + e["non_interactions"] == e["pairs"]
        assert e["pairs"] <= e["tested"] <= e["cells"]


class TestSourceDbGuard:
    def test_a_name_that_disagrees_with_the_directory_is_refused(self, tmp_path):
        """validate_private_source() reads the name from the directory, so a
        metadata.csv claiming anything else fails validation after a 357 MB
        download. Refuse before downloading instead."""
        with pytest.raises(SystemExit, match="does not match the output directory"):
            panel.main(["--out", str(tmp_path / "wrongname"),
                        "--source-db", "klebsiella_panel"])


class TestPinning:
    def test_the_version_doi_is_pinned_not_the_concept_doi(self):
        """The concept DOI follows later versions, which would change the counts
        this script asserts."""
        assert panel.ZENODO_DOI == "10.5281/zenodo.11061100"
        assert panel.ZENODO_RECORD in panel.url_for("x")

    def test_every_file_carries_a_size_and_a_checksum(self):
        for name, (size, md5) in panel.FILES.items():
            assert size > 0, name
            assert len(md5) == 32 and all(c in "0123456789abcdef" for c in md5), name
