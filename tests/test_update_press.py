"""Offline tests for the press-section updater."""

import importlib.util
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "update_press", ROOT / "scripts" / "update_press.py")
press = importlib.util.module_from_spec(spec)
spec.loader.exec_module(press)


class PressDataTest(unittest.TestCase):
    def test_canonical_data_valid_and_sorted(self):
        data = json.loads((ROOT / "data" / "press.json").read_text(encoding="utf-8"))
        items = data["items"]
        self.assertGreaterEqual(len(items), 4)
        for item in items:
            for field in ("id", "outlet", "title_it", "title_en", "date", "url"):
                self.assertTrue(item[field], f"{item.get('id')} missing {field}")
        dates = [i["date"] for i in press.sort_items(items)]
        self.assertEqual(dates, sorted(dates, reverse=True))
        urls = [press.normalise_url(i["url"]) for i in items]
        self.assertEqual(len(urls), len(set(urls)), "duplicate press URLs")

    def test_index_in_sync_and_scrollable(self):
        index = (ROOT / "index.html").read_text(encoding="utf-8")
        data = json.loads((ROOT / "data" / "press.json").read_text(encoding="utf-8"))
        self.assertEqual(press.render_index(data["items"], index), index)
        self.assertIn("media-grid-scroll", index)
        self.assertIn("overflow-y: auto", index)
        self.assertEqual(index.count('class="media-card"'), len(data["items"]))

    def test_render_idempotent(self):
        data = json.loads((ROOT / "data" / "press.json").read_text(encoding="utf-8"))
        index = (ROOT / "index.html").read_text(encoding="utf-8")
        once = press.render_index(data["items"], index)
        self.assertEqual(press.render_index(data["items"], once), once)


class ClassifyTest(unittest.TestCase):
    def article(self, title, url, description=""):
        return {"title": title, "url": url, "description": description,
                "date": "2026-12-21", "outlet_hint": ""}

    def test_allowlisted_outlet_auto_added(self):
        kind, record = press.classify(self.article(
            "Giuseppe Conzo scopre un esopianeta - ANSA",
            "https://www.ansa.it/canale_scienza/notizie/2026/12/21/x.html"))
        self.assertEqual(kind, "auto")
        self.assertEqual(record["outlet"], "ANSA Scienza")
        self.assertNotIn("ANSA", record["title_it"].rsplit(" - ", 1)[-1])

    def test_unknown_outlet_stays_candidate(self):
        kind, _ = press.classify(self.article(
            "Giuseppe Conzo e il nuovo esopianeta",
            "https://blog.example.com/conzo-esopianeta"))
        self.assertEqual(kind, "candidate")

    def test_hold_topics_never_auto(self):
        kind, _ = press.classify(self.article(
            "Giuseppe Conzo e la Super-Terra Gliese 48 b",
            "https://www.corriere.it/tecnologia/gliese-48-b.shtml"))
        self.assertEqual(kind, "candidate")

    def test_namesake_without_context_skipped(self):
        kind, _ = press.classify(self.article(
            "Giuseppe Conzo vince il torneo di scacchi",
            "https://www.ansa.it/sport/scacchi.html"))
        self.assertEqual(kind, "skip")

    def test_dedupe_normalisation(self):
        self.assertEqual(
            press.normalise_url("https://www.ansa.it/a/b.html?utm=1"),
            press.normalise_url("http://ansa.it/a/b.html/"))
        self.assertEqual(
            press.normalise_title("L'esopianeta di Conzo!"),
            press.normalise_title("l esopianeta di conzo"))


if __name__ == "__main__":
    unittest.main()
