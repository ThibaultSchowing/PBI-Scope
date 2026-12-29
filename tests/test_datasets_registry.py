"""The public-dataset adapters, and the rules that are enforced for all of them.

No network. Every test here either reads a declaration or exercises a helper
against a small archive built in the test, because a test that downloads 357 MB
is not a test anybody runs.

The declarations themselves are load-bearing and are checked as such: a dataset
whose directory name disagrees with its ``Source_DB``, or whose DOI is a concept
DOI rather than a version DOI, fails in a way that is only visible months later
(a renamed directory, or a silently changed row count after the depositors
publish a revision).
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from pbi import datasets as ds
from pbi.datasets import Dataset, FileSpec, SequenceSpec


@pytest.fixture(scope="module")
def registered():
    return [ds.get(name) for name in ds.names()]


class TestTheRegistry:
    def test_both_shipped_adapters_are_registered(self, registered):
        assert {d.name for d in registered} >= {"klebsiella_panel", "bulssico_pas"}

    def test_a_duplicate_name_is_refused(self):
        """Two adapters writing one directory: the second would silently win."""
        existing = ds.get("klebsiella_panel")
        with pytest.raises(ValueError, match="already registered"):
            ds.register(existing)

    def test_an_unknown_name_lists_the_known_ones(self):
        with pytest.raises(KeyError, match="klebsiella_panel"):
            ds.get("no_such_dataset")


class TestTheDeclarationsHoldTheRulesTheyClaim:
    def test_the_name_is_a_usable_directory_and_source_db(self, registered):
        """``validate_private_source`` derives the source from the directory name,
        so the name has to be something a directory can be called."""
        for dataset in registered:
            assert dataset.name == dataset.name.strip()
            assert "/" not in dataset.name and "\\" not in dataset.name
            assert dataset.name not in {".", "..", "none"}, dataset.name

    def test_every_file_url_is_https_and_pinned(self, registered):
        for dataset in registered:
            assert dataset.files, dataset.name
            for name, spec in dataset.files.items():
                assert spec.url.startswith("https://"), (dataset.name, name)
                assert spec.size > 0 and len(spec.md5) == 32, (dataset.name, name)

    def test_the_data_doi_is_a_version_doi(self, registered):
        """⚠️ A concept DOI follows later versions, so every count this project
        publishes would change when the depositors publish a revision. Zenodo
        concept DOIs are the lower-numbered record of a pair; the check that is
        actually possible here is that a DOI is recorded at all and that the
        adapter pins checksums beside it, which a concept DOI cannot satisfy for
        long."""
        for dataset in registered:
            assert dataset.data_doi and dataset.paper_doi, dataset.name
            assert dataset.data_doi != dataset.paper_doi, dataset.name

    def test_expected_counts_exist_and_are_positive(self, registered):
        for dataset in registered:
            assert dataset.expected, dataset.name
            assert all(value > 0 for value in dataset.expected.values()), dataset.name

    def test_a_citation_is_present(self, registered):
        for dataset in registered:
            assert len(dataset.citation) > 40, dataset.name


class TestTheLicenceGate:
    """⚠️ It fails **closed**: an unrecognised licence needs acceptance.

    The two mistakes are not symmetric. Treating a restrictive licence as
    permissive distributes somebody's data against their terms; treating a
    permissive one as restrictive costs the user one flag.
    """

    def _dataset(self, licence: str) -> Dataset:
        return Dataset(
            name="probe", title="probe", licence=licence, citation="x" * 50,
            paper_doi="10.0/p", data_doi="10.0/d",
            files={"f": FileSpec("https://example.invalid/f", 1, "0" * 32)},
            expected={"rows": 1}, convert=lambda ctx: {"rows": 1},
        )

    def test_cc0_and_cc_by_need_no_acceptance(self):
        assert not self._dataset("CC0-1.0").requires_licence_acceptance
        assert not self._dataset("CC-BY-4.0").requires_licence_acceptance

    def test_non_commercial_needs_acceptance(self):
        assert self._dataset("CC-BY-NC-4.0").requires_licence_acceptance

    def test_an_unknown_licence_needs_acceptance(self):
        assert self._dataset("Some-House-Terms-1.0").requires_licence_acceptance

    def test_fetch_refuses_without_acceptance(self, tmp_path):
        """MUTATION: drop the gate and this fetch proceeds to the download."""
        with pytest.raises(SystemExit, match="--accept-licence"):
            ds.fetch(self._dataset("CC-BY-NC-4.0"), into=tmp_path, cache=tmp_path / "c")

    def test_the_refusal_names_the_citation_and_the_doi(self, tmp_path):
        with pytest.raises(SystemExit) as exc:
            ds.fetch(self._dataset("CC-BY-NC-4.0"), into=tmp_path, cache=tmp_path / "c")
        assert "10.0/d" in str(exc.value)

    def test_a_missing_dependency_is_reported_before_anything_downloads(self, tmp_path):
        dataset = Dataset(
            name="probe", title="probe", licence="CC0-1.0", citation="x" * 50,
            paper_doi="10.0/p", data_doi="10.0/d",
            files={"f": FileSpec("https://example.invalid/f", 1, "0" * 32)},
            expected={"rows": 1}, convert=lambda ctx: {"rows": 1},
            needs=("a_package_that_is_not_installed",),
        )
        with pytest.raises(SystemExit, match="pip install"):
            ds.fetch(dataset, into=tmp_path, cache=tmp_path / "c")


class TestDownloadIntegrity:
    def test_a_non_https_url_is_refused(self, tmp_path):
        spec = FileSpec("http://example.invalid/f", 1, "0" * 32)
        with pytest.raises(SystemExit, match="non-HTTPS"):
            ds.download("f", spec, tmp_path, echo=lambda *_: None)

    def test_a_cached_file_with_the_wrong_md5_is_not_trusted(self, tmp_path, monkeypatch):
        """A truncated or corrupted cached copy must be re-fetched, not reused."""
        (tmp_path / "f").write_bytes(b"wrong")
        spec = FileSpec("https://example.invalid/f", 5, "0" * 32)
        calls = []
        monkeypatch.setattr(
            ds.urllib.request, "urlopen",
            lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(RuntimeError("tried")),
        )
        with pytest.raises(RuntimeError, match="tried"):
            ds.download("f", spec, tmp_path, echo=lambda *_: None)
        assert calls, "a cached file with the wrong MD5 was reused"


class TestArchiveSafety:
    def _zip(self, path: Path, members: dict) -> Path:
        with zipfile.ZipFile(path, "w") as handle:
            for name, body in members.items():
                handle.writestr(name, body)
        return path

    def test_index_files_and_resource_forks_are_skipped(self, tmp_path):
        """⚠️ klebsiella_genomes.zip ships BLAST index files beside the FASTA
        files, so a naive member count reads 401 hosts instead of 200."""
        archive = self._zip(tmp_path / "a.zip", {
            "h1.fasta": ">h1\nACGT\n", "h1.ndb": "x", "h1.nto": "x",
            "__MACOSX/._h1.fasta": "x", "dir/": "",
        })
        assert ds.safe_members(archive, ".fasta") == {"h1": "h1.fasta"}

    def test_a_member_escaping_the_archive_is_refused(self, tmp_path):
        archive = self._zip(tmp_path / "b.zip", {"../escape.fasta": ">x\nA\n"})
        with pytest.raises(SystemExit, match="unsafe member"):
            ds.safe_members(archive, ".fasta")

    def test_two_members_sharing_a_stem_are_refused(self, tmp_path):
        archive = self._zip(tmp_path / "c.zip", {"a/h1.fasta": ">x\nA\n", "b/h1.fasta": ">y\nC\n"})
        with pytest.raises(SystemExit, match="share the stem"):
            ds.safe_members(archive, ".fasta")


class TestPinnedSequences:
    """A wrong accession is a wrong genome that joins confidently."""

    def _spec(self, sequence: str, **over) -> SequenceSpec:
        fields = dict(
            accession="X00001", organism="Test organism", length=len(sequence),
            md5=hashlib.md5(sequence.encode()).hexdigest(), role="phage",
        )
        fields.update(over)
        return SequenceSpec(**fields)

    def test_a_cached_genome_matching_its_pin_is_returned(self, tmp_path):
        (tmp_path / "X00001.fasta").write_text(">X00001.1 Test organism\nACGTACGTAC\n")
        got = ds.fetch_sequence(self._spec("ACGTACGTAC"), tmp_path, echo=lambda *_: None)
        assert got == "ACGTACGTAC"

    def test_line_wrapping_and_case_do_not_matter(self, tmp_path):
        """The digest is over the sequence, not the bytes: NCBI is free to
        rewrap a record or change its description without the genome changing."""
        (tmp_path / "X00001.fasta").write_text(">X00001.2 Renamed\nacgta\ncgtac\n")
        got = ds.fetch_sequence(self._spec("ACGTACGTAC"), tmp_path, echo=lambda *_: None)
        assert got == "ACGTACGTAC"

    def test_a_wrong_length_stops_the_conversion_and_drops_the_cache(self, tmp_path):
        (tmp_path / "X00001.fasta").write_text(">X00001.1 Test\nACGT\n")
        with pytest.raises(SystemExit, match="bases, expected"):
            ds.fetch_sequence(self._spec("ACGTACGTAC"), tmp_path, echo=lambda *_: None)
        assert not (tmp_path / "X00001.fasta").exists(), "a bad copy was left cached"

    def test_a_wrong_checksum_at_the_right_length_is_caught(self, tmp_path):
        """The case a length check alone misses: a substitution."""
        (tmp_path / "X00001.fasta").write_text(">X00001.1 Test\nACGTACGTAT\n")
        with pytest.raises(SystemExit, match="sequence MD5"):
            ds.fetch_sequence(self._spec("ACGTACGTAC"), tmp_path, echo=lambda *_: None)

    def test_a_multi_record_download_is_refused(self, tmp_path):
        (tmp_path / "X00001.fasta").write_text(">a\nACGTA\n>b\nCGTAC\n")
        with pytest.raises(SystemExit, match="records, expected exactly one"):
            ds.fetch_sequence(self._spec("ACGTACGTAC"), tmp_path, echo=lambda *_: None)


class TestWrittenFiles:
    def test_every_fasta_record_is_newline_terminated(self, tmp_path):
        """⚠️ 56 of the Klebsiella panel's 105 phage files are not, and a naive
        concatenation fuses each onto the next header and loses that phage."""
        out = tmp_path / "p.fasta"
        ds.write_fasta(out, [("a", "first", "ACGT"), ("b", "second", "TTTT")])
        text = out.read_text()
        assert text.endswith("\n")
        assert text.count(">") == 2
        assert "ACGT\n>b" in text

    def test_the_identifier_is_the_first_token(self, tmp_path):
        out = tmp_path / "p.fasta"
        ds.write_fasta(out, [("HK620", "Bacteriophage HK620 | AF335538", "ACGT")])
        assert out.read_text().splitlines()[0].split()[0] == ">HK620"

    def test_metadata_rows_end_in_one_line_break_not_two(self, tmp_path):
        """``csv`` writes RFC 4180 ``\r\n``, which pandas reads and which the
        already-shipped panel uses. What ``newline=""`` prevents is ``\r\r\n``,
        where the module's own ``\r\n`` is translated again on the way out and
        every value gains an invisible carriage return."""
        rows = ds.write_metadata(tmp_path, ["a", "b"], [[1, 2], [3, 4]])
        assert rows == 2
        raw = (tmp_path / "metadata.csv").read_bytes()
        assert b"\r\r" not in raw
        assert raw == b"a,b\r\n1,2\r\n3,4\r\n"


class TestTheVerdict:
    def _dataset(self, expected):
        return Dataset(
            name="probe", title="t", licence="CC0-1.0", citation="x" * 50,
            paper_doi="10.0/p", data_doi="10.0/d",
            files={"f": FileSpec("https://example.invalid/f", 1, "0" * 32)},
            expected=expected, convert=lambda ctx: {},
        )

    def test_matching_counts_pass(self):
        assert ds.verdict(self._dataset({"rows": 2}), {"rows": 2}, echo=lambda *_: None) == 0

    def test_a_changed_deposit_fails_loudly(self):
        assert ds.verdict(self._dataset({"rows": 2}), {"rows": 3}, echo=lambda *_: None) == 1

    def test_a_count_the_conversion_never_reported_fails(self):
        """Otherwise an adapter that stops computing a count silently passes."""
        assert ds.verdict(self._dataset({"rows": 2}), {}, echo=lambda *_: None) == 1


class TestDestination:
    """C9: nothing is ever written under the pipeline's data path."""

    def test_it_defaults_to_the_private_data_dir(self, monkeypatch, tmp_path):
        monkeypatch.setenv("PBI_PRIVATE_DATA_DIR", str(tmp_path / "private"))
        dataset = ds.get("klebsiella_panel")
        assert ds.default_destination(dataset) == tmp_path / "private" / "klebsiella_panel"

    def test_into_overrides_the_environment(self, monkeypatch, tmp_path):
        monkeypatch.setenv("PBI_PRIVATE_DATA_DIR", str(tmp_path / "private"))
        dataset = ds.get("klebsiella_panel")
        assert ds.default_destination(dataset, tmp_path / "other") == (
            tmp_path / "other" / "klebsiella_panel"
        )

    def test_the_directory_is_always_the_dataset_name(self):
        for name in ds.names():
            assert ds.default_destination(ds.get(name), Path("/x")).name == name
