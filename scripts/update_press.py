#!/usr/bin/env python3
"""Maintain the Press & Media section of Giuseppe Conzo's site.

Canonical data lives in data/press.json and is rendered into index.html
between PRESS:START / PRESS:END markers (--render / --check, offline).

--update (weekly GitHub Actions) searches free, keyless news sources
(Google News RSS, Bing News RSS, GDELT) for articles about Giuseppe Conzo.
Conservative rules, mirroring the publications automation:
- only outlets on the allowlist below are added automatically (max 3/run);
- everything else goes to data/press-candidates.json and is never published
  automatically;
- articles about works on hold (Gliese 48 b / Ross 318 b, TIC 393818343 c)
  are never auto-added, even from allowlisted outlets;
- opaque redirect URLs (unresolved Google News links) stay pending;
- deduplication by normalised URL and normalised title.
Only the Python standard library is used. No secrets, no paid services.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PRESS_JSON = ROOT / "data" / "press.json"
CANDIDATES_JSON = ROOT / "data" / "press-candidates.json"
INDEX_HTML = ROOT / "index.html"
USER_AGENT = "giuseppeconzo.github.io press updater (mailto:giuseppe.conzo@astrofilipalidoro.it)"

QUERIES = [
    '"Giuseppe Conzo" astronomo',
    '"Giuseppe Conzo" esopianeta',
    '"Giuseppe Conzo" astrofili',
    '"Conzo" "Gruppo Astrofili Palidoro"',
]

# Domain -> outlet display name. Only these may be auto-published.
ALLOWLIST = {
    "ansa.it": "ANSA Scienza",
    "adnkronos.com": "Adnkronos",
    "corriere.it": "Corriere della Sera",
    "repubblica.it": "La Repubblica",
    "ilmessaggero.it": "Il Messaggero",
    "lastampa.it": "La Stampa",
    "ilsole24ore.com": "Il Sole 24 Ore",
    "libero.it": "Libero Magazine",
    "liberoquotidiano.it": "Libero",
    "tgcom24.mediaset.it": "TGcom24",
    "rainews.it": "RaiNews",
    "sky.it": "Sky TG24",
    "altoadige.it": "Alto Adige",
    "ecodibergamo.it": "L'Eco di Bergamo",
    "media.inaf.it": "Media INAF",
    "inaf.it": "INAF",
    "asi.it": "ASI",
    "esa.int": "ESA",
    "eso.org": "ESO",
    "uai.it": "Unione Astrofili Italiani",
    "coelum.com": "Coelum Astronomia",
    "phys.org": "Phys.org",
    "space.com": "Space.com",
    "universetoday.com": "Universe Today",
    "skyandtelescope.org": "Sky & Telescope",
    "astronomy.com": "Astronomy Magazine",
    "newscientist.com": "New Scientist",
    "nature.com": "Nature",
    "science.org": "Science",
}

CONTEXT_KEYWORDS = (
    "conzo", "astrofil", "esopianet", "exoplanet", "pianeta", "planet",
    "tess", "astronom", "stella", "cometa", "supernova", "transiente",
    "palidoro", "rosetta", "exoclock", "gliese", "super-terra", "super terra",
)
# Works on hold on the site: never auto-publish press about them.
HOLD_KEYWORDS = ("gliese 48", "ross 318", "tic 393818343 c", "393818343c")
MAX_AUTO_PER_RUN = 3
MAX_CANDIDATES = 50


def load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def normalise_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url.strip())
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/") or "/"
    return f"{host}{path}"


def normalise_title(title: str) -> str:
    text = unicodedata.normalize("NFKD", title.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def domain_of(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


def outlet_for(url: str) -> str | None:
    host = domain_of(url)
    for domain, name in ALLOWLIST.items():
        if host == domain or host.endswith("." + domain):
            return name
    return None


def has_context(text: str) -> bool:
    low = text.lower()
    return "conzo" in low and any(k in low for k in CONTEXT_KEYWORDS if k != "conzo")


def on_hold(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in HOLD_KEYWORDS)


def sort_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(items, key=lambda i: i.get("date", ""), reverse=True)


def render_cards(items: list[dict[str, Any]]) -> str:
    cards = []
    for item in sort_items(items):
        year = str(item.get("date", ""))[:4]
        cards.append(
            f'        <a href="{html.escape(item["url"], quote=True)}" target="_blank" '
            f'rel="noopener noreferrer" class="media-card">\n'
            f'          <div>\n'
            f'            <div class="media-tag">{html.escape(item["outlet"])}</div>\n'
            f'            <div class="media-title"><span class="lang-it">'
            f'{html.escape(item["title_it"])}</span><span class="lang-en">'
            f'{html.escape(item.get("title_en") or item["title_it"])}</span></div>\n'
            f'          </div>\n'
            f'          <div class="media-source"><span>{html.escape(item["outlet"])}</span> '
            f'<span>{year} 🔗</span></div>\n'
            f'        </a>'
        )
    return "\n".join(cards)


def render_index(items: list[dict[str, Any]], index_text: str) -> str:
    block = (
        '      <!-- PRESS:START -->\n'
        '      <div class="media-grid media-grid-scroll" tabindex="0" role="region" '
        'aria-label="Press and media coverage">\n'
        + render_cards(items)
        + '\n      </div>\n'
        '      <!-- PRESS:END -->'
    )
    pattern = re.compile(r"      <!-- PRESS:START -->.*?      <!-- PRESS:END -->", re.S)
    if not pattern.search(index_text):
        raise SystemExit("PRESS markers not found in index.html")
    return pattern.sub(lambda _m: block, index_text, count=1)


def fetch(url: str, timeout: int = 25) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def resolve_redirect(url: str) -> str:
    """Follow redirects; return final URL (opaque Google links stay pending)."""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.geturl()
    except Exception:
        return url


def parse_rss(data: bytes) -> list[dict[str, str]]:
    results = []
    root = ET.fromstring(data)
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", item.findtext("description") or "")
        pub = (item.findtext("pubDate") or "").strip()
        date = ""
        if pub:
            try:
                date = parsedate_to_datetime(pub).date().isoformat()
            except Exception:
                date = ""
        source = item.find("source")
        outlet = (source.text or "").strip() if source is not None else ""
        if title and link:
            results.append({"title": title, "url": link, "description": desc.strip(),
                            "date": date, "outlet_hint": outlet})
    return results


def discover() -> tuple[list[dict[str, str]], list[str]]:
    """Query free sources; each failure is logged, never fatal."""
    found: list[dict[str, str]] = []
    errors: list[str] = []
    for query in QUERIES:
        google = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": query, "hl": "it", "gl": "IT", "ceid": "IT:it"})
        bing = "https://www.bing.com/news/search?" + urllib.parse.urlencode(
            {"q": query, "format": "rss"})
        for name, url in (("google-news", google), ("bing-news", bing)):
            try:
                found.extend(parse_rss(fetch(url)))
            except Exception as exc:  # noqa: BLE001 - fail soft per source
                errors.append(f"{name} {query}: {exc}")
    try:
        gdelt = "https://api.gdeltproject.org/api/v2/doc/doc?" + urllib.parse.urlencode(
            {"query": '"Giuseppe Conzo"', "mode": "ArtList", "maxrecords": "25",
             "format": "json", "sort": "DateDesc", "timespan": "3months"})
        payload = json.loads(fetch(gdelt).decode("utf-8", "ignore"))
        for art in payload.get("articles", []):
            seen = str(art.get("seendate", ""))
            date = f"{seen[:4]}-{seen[4:6]}-{seen[6:8]}" if len(seen) >= 8 else ""
            found.append({"title": art.get("title", ""), "url": art.get("url", ""),
                          "description": "", "date": date,
                          "outlet_hint": art.get("domain", "")})
    except Exception as exc:  # noqa: BLE001
        errors.append(f"gdelt: {exc}")
    return found, errors


def clean_title(title: str, outlet: str) -> str:
    title = html.unescape(title).strip()
    for sep in (" - ", " | "):
        if sep in title:
            head, tail = title.rsplit(sep, 1)
            if normalise_title(tail) in normalise_title(outlet) or len(tail) < 40:
                title = head.strip()
                break
    return title


def classify(article: dict[str, str]) -> tuple[str, dict[str, Any]]:
    """Return ('auto'|'candidate'|'skip', record)."""
    text = f"{article['title']} {article.get('description', '')}"
    if not has_context(text):
        return "skip", {}
    url = article["url"]
    # Bing News wraps the real article URL in an apiclick redirect.
    if domain_of(url).endswith("bing.com"):
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if params.get("url"):
            url = params["url"][0]
    if "news.google." in domain_of(url):
        url = resolve_redirect(url)
    outlet = outlet_for(url)
    title = clean_title(article["title"], outlet or article.get("outlet_hint", ""))
    record = {
        "outlet": outlet or article.get("outlet_hint") or domain_of(url),
        "title_it": title,
        "title_en": title,
        "date": article.get("date") or datetime.now(timezone.utc).date().isoformat(),
        "url": url,
        "source": "auto" if outlet else "candidate",
    }
    if on_hold(text) or "news.google." in domain_of(url):
        record["source"] = "candidate"
        return "candidate", record
    if outlet:
        return "auto", record
    return "candidate", record


def update() -> int:
    press = load_json(PRESS_JSON, {"items": []})
    candidates = load_json(CANDIDATES_JSON, {"candidates": []})
    known_urls = {normalise_url(i["url"]) for i in press["items"]}
    known_urls |= {normalise_url(c["url"]) for c in candidates["candidates"]}
    known_titles = {normalise_title(i["title_it"]) for i in press["items"]}
    known_titles |= {normalise_title(c["title_it"]) for c in candidates["candidates"]}

    found, errors = discover()
    for error in errors:
        print(f"warning: source failed: {error}", file=sys.stderr)
    print(f"discovered {len(found)} raw results")

    added, pending = [], []
    for article in found:
        if not article.get("title") or not article.get("url"):
            continue
        kind, record = classify(article)
        if kind == "skip":
            continue
        if normalise_url(record["url"]) in known_urls:
            continue
        if normalise_title(record["title_it"]) in known_titles:
            continue
        known_urls.add(normalise_url(record["url"]))
        known_titles.add(normalise_title(record["title_it"]))
        if kind == "auto" and len(added) < MAX_AUTO_PER_RUN:
            record["id"] = "auto-" + normalise_title(record["title_it"]).replace(" ", "-")[:60]
            added.append(record)
        else:
            pending.append(record)

    if added:
        press["items"] = sort_items(press["items"] + added)
        write_json(PRESS_JSON, press)
        print(f"auto-added {len(added)}: " + "; ".join(a['title_it'] for a in added))
    if pending:
        merged = (candidates["candidates"] + pending)[:MAX_CANDIDATES]
        write_json(CANDIDATES_JSON, {"candidates": merged})
        print(f"pending candidates +{len(pending)} (not published)")
    if not added and not pending:
        print("no new press articles")
    return render()


def render() -> int:
    press = load_json(PRESS_JSON, {"items": []})
    index_text = INDEX_HTML.read_text(encoding="utf-8")
    new_text = render_index(press["items"], index_text)
    if new_text != index_text:
        INDEX_HTML.write_text(new_text, encoding="utf-8")
        print(f"rendered {len(press['items'])} press cards into index.html")
    else:
        print("index.html already up to date")
    return 0


def check() -> int:
    press = load_json(PRESS_JSON, {"items": []})
    index_text = INDEX_HTML.read_text(encoding="utf-8")
    if render_index(press["items"], index_text) != index_text:
        print("index.html press section is not in sync with data/press.json", file=sys.stderr)
        return 1
    print(f"press check OK ({len(press['items'])} cards)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--render", action="store_true")
    group.add_argument("--check", action="store_true")
    group.add_argument("--update", action="store_true")
    args = parser.parse_args()
    if args.render:
        return render()
    if args.check:
        return check()
    return update()


if __name__ == "__main__":
    raise SystemExit(main())
