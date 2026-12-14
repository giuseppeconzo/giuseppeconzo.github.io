import copy
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "update_publications", ROOT / "scripts" / "update_publications.py"
)
updater = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(updater)


def load_data():
    return json.loads((ROOT / "data" / "publications.json").read_text(encoding="utf-8"))


def empty_candidates():
    return {"schema_version": 1, "candidates": []}


class PublicationDataTests(unittest.TestCase):
    def test_confirmed_counts_and_categories(self):
        data = load_data()
        self.assertEqual(
            updater.counts(data),
            {"authored": 15, "first_author": 8, "acknowledgments": 2},
        )
        by_category = {}
        for record in data["publications"]:
            by_category[record["category"]] = by_category.get(record["category"], 0) + 1
        self.assertEqual(
            by_category,
            {
                "preprints": 2,
                "refereed": 4,
                "research-notes": 3,
                "open-journals": 6,
                "acknowledgments": 2,
            },
        )
        self.assertEqual(updater.validate_data(data, empty_candidates()), [])

    def test_bibliographic_corrections(self):
        records = {record["id"]: record for record in load_data()["publications"]}
        ngts = records["obrien-2024-aj-167-238-acknowledgment"]
        self.assertEqual(ngts["role"], "acknowledgment")
        self.assertEqual(ngts["article_number"], "238")
        self.assertEqual(ngts["arxiv"], "2404.15395")
        self.assertEqual(ngts["ads_bibcode"], "2024AJ....167..238O")
        rnaas = records["conzo-2022-rnaas-6-275"]
        self.assertEqual((rnaas["volume"], rnaas["issue"], rnaas["article_number"]), ("6", "12", "275"))
        self.assertEqual(rnaas["doi"], "10.3847/2515-5172/acad04")
        self.assertEqual(records["conzo-2022-oevj-229-1"]["doi"], "10.5817/OEJV2022-0229")
        self.assertEqual(records["conzo-2022-oevj-229-1"]["arxiv"], "2206.04926")
        self.assertEqual(records["bianciardi-2023-tnsan-213-1"]["doi"], "10.48550/arXiv.2307.05612")
        self.assertEqual(records["heidari-2026-sophie-tess"]["status"], "accepted")
        self.assertIsNone(records["velardo-2026-tic-9066956-b"]["doi"])
        self.assertEqual(
            records["velardo-2026-tic-9066956-b"]["data_doi"],
            "10.5281/zenodo.24902147",
        )

    def test_static_rendering_timeline_and_bibtex(self):
        data = load_data()
        block = updater.render_publications_block(data)
        self.assertIn("SOPHIE and TESS characterization", block)
        self.assertIn('data-role="acknowledgment"', block)
        self.assertNotIn("2605.11123", block)
        self.assertNotIn("2410.07425", block)
        timeline = updater.render_timeline_block(data)
        self.assertIn('data-timeline-years="2026"', timeline)
        self.assertIn("<strong class=\"count-num\">4</strong>", timeline)
        self.assertIn('data-timeline-years="2022,2021,2020"', timeline)
        bibtex = updater.render_bibtex(data)
        self.assertEqual(bibtex.count("\n@"), 17)
        self.assertNotIn("2026OEJV..273....1C", bibtex)
        self.assertNotIn("2024arXiv241007425C", bibtex)
        self.assertNotIn("2023yCat..22650004K", bibtex)
        self.assertEqual(updater.check_html(ROOT, data), [])


class ParserTests(unittest.TestCase):
    def test_orcid_duplicates_are_deduplicated(self):
        payload = json.loads((ROOT / "tests/fixtures/orcid-works.json").read_text())
        remotes = updater.parse_orcid_works(payload)
        self.assertEqual(len(remotes), 1)
        self.assertEqual(remotes[0]["doi"], "10.1234/example.1")
        self.assertEqual(remotes[0]["arxiv"], "2701.00001")

    def test_crossref_and_arxiv_parsers_verify_conzo(self):
        crossref = updater.parse_crossref(
            json.loads((ROOT / "tests/fixtures/crossref-work.json").read_text())
        )
        self.assertIs(updater.conzo_author_status(crossref["authors"]), True)
        self.assertEqual(crossref["article_number"], "42")
        arxiv = updater.parse_arxiv_atom(
            (ROOT / "tests/fixtures/arxiv-feed.xml").read_text(encoding="utf-8")
        )[0]
        self.assertIs(updater.conzo_author_status(arxiv["authors"]), True)
        self.assertEqual(arxiv["status"], "accepted")


class MergeRuleTests(unittest.TestCase):
    def test_holds_are_never_added_or_candidates(self):
        data, candidates = load_data(), empty_candidates()
        remotes = [
            {
                "title": "Detection and characterization of the temperate super-earth Gliese 48 b",
                "authors": ["Giuseppe Conzo"],
                "doi": "10.5817/OEJV2026-0273",
                "arxiv": "2605.11123",
                "year": 2026,
                "status": "published",
            },
            {
                "title": "TIC 393818343 c: Discovery and characterization of a Neptune-like planet in the Delphinus constellation",
                "authors": ["Giuseppe Conzo"],
                "arxiv": "2410.07425",
                "year": 2024,
                "status": "preprint",
            },
            {
                "title": "VizieR Online Data Catalog: ExoClock project. III. 450 exoplanet ephemerides (Kokori+, 2023)",
                "authors": ["Giuseppe Conzo"],
                "ads_bibcode": "2023yCat..22650004K",
                "year": 2023,
                "status": "published",
            },
        ]
        stats = updater.merge_remote_records(data, candidates, remotes, today="2027-01-01")
        self.assertEqual(stats["held"], 3)
        self.assertEqual(updater.counts(data)["authored"], 15)
        self.assertEqual(candidates["candidates"], [])

    def test_acknowledgment_only_and_unverified_works_become_candidates(self):
        data, candidates = load_data(), empty_candidates()
        remotes = [
            {
                "title": "Kilonova Seekers example",
                "authors": ["Killestein, T. L.", "Kelsey, L."],
                "doi": "10.1234/kilonova",
                "year": 2024,
                "venue": "Monthly Notices of the Royal Astronomical Society",
                "status": "published",
            },
            {
                "title": "Rosetta example",
                "authors": ["Usher, Helen", "Snodgrass, Colin"],
                "doi": "10.1234/rosetta",
                "year": 2020,
                "venue": "The Planetary Science Journal",
                "status": "published",
            },
            {
                "title": "ORCID-only ambiguous work",
                "authors": [],
                "year": 2027,
                "status": "published",
            },
        ]
        stats = updater.merge_remote_records(data, candidates, remotes, today="2027-01-01")
        self.assertEqual(stats["candidates_added"], 3)
        self.assertEqual(updater.counts(data)["authored"], 15)
        reasons = {candidate["reason"] for candidate in candidates["candidates"]}
        self.assertEqual(
            reasons,
            {
                "acknowledgment_or_not_author",
                "authorship_not_verified_by_crossref_or_arxiv",
            },
        )
        # A second run does not duplicate candidates.
        stats = updater.merge_remote_records(data, candidates, remotes, today="2027-01-02")
        self.assertEqual(stats["candidates_added"], 0)
        self.assertEqual(len(candidates["candidates"]), 3)

    def test_new_verified_coauthor_is_added_once(self):
        data, candidates = load_data(), empty_candidates()
        remote = updater.parse_crossref(
            json.loads((ROOT / "tests/fixtures/crossref-work.json").read_text())
        )
        stats = updater.merge_remote_records(data, candidates, [remote, copy.deepcopy(remote)], today="2027-02-03")
        self.assertEqual(stats["added"], 1)
        self.assertEqual(updater.counts(data)["authored"], 16)
        added = updater.find_match(data["publications"], remote)
        self.assertEqual(added["category"], "refereed")
        self.assertFalse(added["first_author"])
        self.assertIn("10.1234/example.2", added["bibtex"])

    def test_preprint_becoming_published_preserves_curated_role_and_notes(self):
        data, candidates = load_data(), empty_candidates()
        before = next(p for p in data["publications"] if p["id"] == "velardo-2026-tic-9066956-b")
        curated_notes = copy.deepcopy(before["notes"])
        remote = {
            "title": before["title"],
            "authors": ["Velardo, Federico", "Conzo, Giuseppe"],
            "year": 2027,
            "date": "2027-03-01",
            "venue": "The Astronomical Journal",
            "volume": "173",
            "issue": "3",
            "article_number": "99",
            "pages": "99",
            "doi": "10.1234/published-version",
            "arxiv": "2612.10001",
            "status": "published",
        }
        stats = updater.merge_remote_records(data, candidates, [remote], today="2027-03-01")
        self.assertEqual(stats["known_updated"], 1)
        after = next(p for p in data["publications"] if p["id"] == before["id"])
        self.assertEqual(after["status"], "published")
        self.assertEqual(after["category"], "refereed")
        self.assertTrue(after["discovery"])
        self.assertEqual(after["notes"], curated_notes)
        self.assertIn("10.1234/published-version", after["bibtex"])
        self.assertEqual(updater.counts(data)["authored"], 15)

    def test_approved_acknowledgment_candidate_import(self):
        data = load_data()
        candidates = {
            "schema_version": 1,
            "candidates": [
                {
                    "id": "candidate-example",
                    "decision": "approved",
                    "approved_role": "acknowledgment",
                    "reason": "acknowledgment_or_not_author",
                    "title": "Approved acknowledgment example",
                    "authors": ["Rossi, Ada"],
                    "year": 2027,
                    "venue": "The Astronomical Journal",
                    "doi": "10.1234/approved-ack",
                    "status": "published",
                }
            ],
        }
        stats = updater.merge_remote_records(data, candidates, [], today="2027-01-01")
        self.assertEqual(stats["approved_imported"], 1)
        self.assertEqual(updater.counts(data)["authored"], 15)
        self.assertEqual(updater.counts(data)["acknowledgments"], 3)
        self.assertEqual(candidates["candidates"], [])


if __name__ == "__main__":
    unittest.main()
