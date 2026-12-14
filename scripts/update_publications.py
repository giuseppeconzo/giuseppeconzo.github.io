#!/usr/bin/env python3
"""Maintain Giuseppe Conzo's static publication list.

The public site is rendered ahead of time from data/publications.json.  The
--render and --check modes are completely offline.  --update is intended for
GitHub Actions: it reads the public ORCID record and enriches DOI/arXiv
identifiers through Crossref and arXiv, then applies the conservative rules
documented in README.md.  Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import copy
import html
import json
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

ORCID = "0000-0002-2412-1558"
SITE_URL = "https://giuseppeconzo.github.io/"
USER_AGENT = "giuseppeconzo.github.io publication updater (mailto:giuseppe.conzo@astrofilipalidoro.it)"

CATEGORIES = [
    ("preprints", "🆕", "Preprint e lavori accettati", "Preprints and accepted works"),
    ("refereed", "⭐", "Articoli in riviste peer-reviewed internazionali", "Refereed international journal articles"),
    ("research-notes", "📝", "Note di ricerca e brevi contributi (RNAAS)", "Research notes and short contributions (RNAAS)"),
    ("open-journals", "📖", "Riviste aperte, associative e note astronomiche", "Open journals, association journals and astronomical notes"),
    ("acknowledgments", "🤝", "Contributi riconosciuti negli Acknowledgments", "Contributions recognized in the Acknowledgments"),
]
CATEGORY_IDS = {item[0] for item in CATEGORIES}
REQUIRED_FIELDS = {
    "id", "title", "authors_display", "authors_full", "authors_complete", "year",
    "date", "venue", "volume", "issue", "pages", "article_number", "doi",
    "data_doi", "arxiv", "ads_bibcode", "url", "category", "role", "first_author",
    "discovery", "refereed", "status", "notes", "citation", "bibtex",
    "source", "override_fields", "hold",
}


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_if_changed(path: Path, content: str) -> bool:
    old = path.read_text(encoding="utf-8") if path.exists() else None
    if old == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return True


def strip_accents(value: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch))


def normalize_title(value: str | None) -> str:
    if not value:
        return ""
    value = strip_accents(value).lower()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def normalize_doi(value: str | None) -> str:
    if not value:
        return ""
    value = value.strip().lower()
    value = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value)
    value = re.sub(r"^doi:\s*", "", value)
    return value.strip().strip(".")


def normalize_arxiv(value: str | None) -> str:
    if not value:
        return ""
    value = value.strip().lower()
    value = re.sub(r"^https?://arxiv\.org/(?:abs|pdf)/", "", value)
    value = re.sub(r"^arxiv:\s*", "", value)
    value = re.sub(r"^10\.48550/arxiv\.", "", value)
    value = re.sub(r"v\d+$", "", value)
    value = value.removesuffix(".pdf")
    return value.strip()


def normalize_bibcode(value: str | None) -> str:
    return (value or "").strip().upper()


def identifiers(record: dict[str, Any]) -> dict[str, str]:
    doi = normalize_doi(record.get("doi"))
    arxiv = normalize_arxiv(record.get("arxiv"))
    # arXiv DOIs are another spelling of the arXiv identifier, not a journal DOI.
    if doi.startswith("10.48550/arxiv."):
        arxiv = arxiv or normalize_arxiv(doi)
        doi = ""
    return {
        "doi": doi,
        "arxiv": arxiv,
        "ads_bibcode": normalize_bibcode(record.get("ads_bibcode")),
        "title": normalize_title(record.get("title")),
    }


def records_match(left: dict[str, Any], right: dict[str, Any]) -> bool:
    a, b = identifiers(left), identifiers(right)
    for key in ("doi", "arxiv", "ads_bibcode"):
        if a[key] and a[key] == b[key]:
            return True
    return bool(a["title"] and a["title"] == b["title"])


def find_match(records: Iterable[dict[str, Any]], remote: dict[str, Any]) -> dict[str, Any] | None:
    for record in records:
        if records_match(record, remote):
            return record
    return None


def matching_hold(data: dict[str, Any], remote: dict[str, Any]) -> dict[str, Any] | None:
    return find_match(data.get("holds", []), remote)


def slugify(value: str, fallback: str = "publication") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", strip_accents(value).lower()).strip("-")
    return (slug[:72].strip("-") or fallback)


def unique_id(base: str, used: set[str]) -> str:
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def author_family_given(author: Any) -> tuple[str, str, str]:
    """Return normalized family, given name and ORCID for common author shapes."""
    if isinstance(author, dict):
        family = str(author.get("family") or author.get("surname") or "")
        given = str(author.get("given") or author.get("given-names") or "")
        orcid = str(author.get("orcid") or author.get("ORCID") or "")
        if not family and author.get("name"):
            return author_family_given(str(author["name"]))
        return normalize_title(family), normalize_title(given), orcid
    text = str(author).strip()
    if "," in text:
        family, given = text.split(",", 1)
    else:
        parts = text.split()
        family, given = (parts[-1], " ".join(parts[:-1])) if parts else ("", "")
    return normalize_title(family), normalize_title(given), ""


def conzo_author_status(authors: Iterable[Any] | None) -> bool | None:
    """True if Conzo is demonstrably an author, False if a full list excludes him.

    None means that authorship cannot be verified from the supplied metadata.
    A surname alone is deliberately not enough.
    """
    authors = list(authors or [])
    if not authors:
        return None
    saw_ambiguous_conzo = False
    for author in authors:
        family, given, orcid = author_family_given(author)
        if ORCID in orcid:
            return True
        if family == "conzo":
            if given.startswith("giuseppe") or given == "g" or given.startswith("g "):
                return True
            saw_ambiguous_conzo = True
    return None if saw_ambiguous_conzo else False


def first_author_is_conzo(authors: Iterable[Any] | None) -> bool:
    authors = list(authors or [])
    return bool(authors and conzo_author_status([authors[0]]) is True)


def display_authors(authors: list[Any]) -> str:
    names: list[str] = []
    for author in authors:
        if isinstance(author, dict):
            family = str(author.get("family") or "").strip()
            given = str(author.get("given") or "").strip()
            initials = " ".join(f"{part[0]}." for part in re.split(r"[\s-]+", given) if part)
            names.append(f"{family} {initials}".strip())
        else:
            text = str(author).strip()
            if "," in text:
                family, given = [part.strip() for part in text.split(",", 1)]
                initials = " ".join(f"{part[0]}." for part in re.split(r"[\s.-]+", given) if part)
                names.append(f"{family} {initials}".strip())
            else:
                names.append(text)
    if len(names) > 4:
        return f"{names[0]} et al. (incl. Conzo G.)" if conzo_author_status(authors) else f"{names[0]} et al."
    return ", ".join(names)


def full_author_names(authors: Iterable[Any]) -> list[str]:
    result = []
    for author in authors:
        if isinstance(author, dict):
            family = str(author.get("family") or "").strip()
            given = str(author.get("given") or "").strip()
            result.append(f"{family}, {given}".strip(", "))
        else:
            result.append(str(author).strip())
    return [name for name in result if name]


def infer_category(remote: dict[str, Any]) -> str:
    venue = normalize_title(str(remote.get("venue") or ""))
    if remote.get("status") in {"preprint", "accepted"} or "arxiv" in venue:
        return "preprints"
    if "research notes of the american astronomical society" in venue or venue == "rnaas":
        return "research-notes"
    if any(token in venue for token in ("open european journal", "astronomia", "transient name server")):
        return "open-journals"
    return "refereed"


def bibtex_escape(value: Any) -> str:
    return str(value or "").replace("{", "").replace("}", "").strip()


def make_bibtex(record: dict[str, Any]) -> str:
    key = record.get("ads_bibcode") or slugify(f"{record.get('year')}-{record.get('title')}")
    entry_type = "misc" if record.get("category") == "preprints" else "article"
    authors = record.get("authors_full") or []
    author_text = " and ".join(authors) if authors else record.get("authors_display", "")
    fields: list[tuple[str, Any]] = [
        ("author", author_text),
        ("title", record.get("title")),
        ("journal", record.get("venue") if entry_type == "article" else None),
        ("year", record.get("year")),
        ("volume", record.get("volume")),
        ("number", record.get("issue")),
        ("pages", record.get("pages") or record.get("article_number")),
        ("doi", record.get("doi")),
        ("eprint", record.get("arxiv")),
        ("archivePrefix", "arXiv" if record.get("arxiv") else None),
        ("adsurl", f"https://ui.adsabs.harvard.edu/abs/{record['ads_bibcode']}" if record.get("ads_bibcode") else None),
        ("url", record.get("url")),
    ]
    lines = [f"@{entry_type}{{{key},"]
    present = [(k, v) for k, v in fields if v not in (None, "")]
    for index, (key_name, value) in enumerate(present):
        comma = "," if index < len(present) - 1 else ""
        lines.append(f"  {key_name} = {{{bibtex_escape(value)}}}{comma}")
    lines.append("}")
    return "\n".join(lines)


def make_citation(record: dict[str, Any]) -> str:
    authors = record.get("authors_full") or []
    if authors:
        family = authors[0].split(",", 1)[0].strip()
        label = f"{family} et al." if len(authors) > 2 else " & ".join(a.split(",", 1)[0].strip() for a in authors)
    else:
        label = str(record.get("authors_display") or "Unknown").split(" et al.")[0]
    venue = record.get("venue") or ""
    if record.get("arxiv") and record.get("category") == "preprints":
        return f"{label}, {record.get('year')}, arXiv:{record['arxiv']}"
    details = ", ".join(str(x) for x in [venue, record.get("volume"), record.get("article_number") or record.get("pages")] if x)
    return f"{label}, {record.get('year')}, {details}".rstrip(", ")


def counts(data: dict[str, Any]) -> dict[str, int]:
    pubs = data.get("publications", [])
    authored = [p for p in pubs if p.get("role") == "author" and not p.get("hold")]
    return {
        "authored": len(authored),
        "first_author": sum(1 for p in authored if p.get("first_author")),
        "acknowledgments": sum(1 for p in pubs if p.get("role") == "acknowledgment" and not p.get("hold")),
    }


def validate_data(data: dict[str, Any], candidates: dict[str, Any] | None = None) -> list[str]:
    errors: list[str] = []
    if data.get("orcid") != ORCID:
        errors.append(f"ORCID must be {ORCID}")
    try:
        date.fromisoformat(str(data.get("updated_at")))
    except ValueError:
        errors.append("updated_at must be an ISO date")
    seen_ids: set[str] = set()
    seen_identifiers: dict[tuple[str, str], str] = {}
    for record in data.get("publications", []):
        rid = str(record.get("id") or "<missing id>")
        missing = REQUIRED_FIELDS - set(record)
        if missing:
            errors.append(f"{rid}: missing fields {sorted(missing)}")
        if rid in seen_ids:
            errors.append(f"duplicate publication id: {rid}")
        seen_ids.add(rid)
        if record.get("category") not in CATEGORY_IDS:
            errors.append(f"{rid}: unknown category {record.get('category')!r}")
        if record.get("role") not in {"author", "acknowledgment"}:
            errors.append(f"{rid}: unknown role {record.get('role')!r}")
        if record.get("role") == "acknowledgment" and record.get("category") != "acknowledgments":
            errors.append(f"{rid}: acknowledgment role outside acknowledgments category")
        if record.get("category") == "acknowledgments" and record.get("role") != "acknowledgment":
            errors.append(f"{rid}: acknowledgments category without acknowledgment role")
        if record.get("first_author") and record.get("role") != "author":
            errors.append(f"{rid}: first_author is only valid for authored works")
        if record.get("hold"):
            errors.append(f"{rid}: held works must not be in publications")
        if matching_hold(data, record):
            errors.append(f"{rid}: matches a hold/denylist entry")
        if record.get("url") and not str(record["url"]).startswith("https://"):
            errors.append(f"{rid}: url must use HTTPS")
        if not str(record.get("bibtex") or "").strip():
            errors.append(f"{rid}: missing curated BibTeX")
        for key, value in identifiers(record).items():
            if key == "title" or not value:
                continue
            token = (key, value)
            if token in seen_identifiers:
                errors.append(f"{rid}: duplicate {key} also used by {seen_identifiers[token]}")
            seen_identifiers[token] = rid
    bib_keys: set[str] = set()
    for record in data.get("publications", []):
        match = re.match(r"@\w+\{([^,]+),", str(record.get("bibtex") or "").strip())
        if not match:
            errors.append(f"{record.get('id')}: BibTeX key not found")
        elif match.group(1) in bib_keys:
            errors.append(f"duplicate BibTeX key: {match.group(1)}")
        else:
            bib_keys.add(match.group(1))
    if candidates is not None:
        candidate_ids = [str(c.get("id")) for c in candidates.get("candidates", [])]
        if len(candidate_ids) != len(set(candidate_ids)):
            errors.append("duplicate candidate ids")
        for candidate in candidates.get("candidates", []):
            if candidate.get("decision") not in {"pending", "approved", "rejected"}:
                errors.append(f"{candidate.get('id')}: invalid candidate decision")
            if matching_hold(data, candidate):
                errors.append(f"{candidate.get('id')}: held work must not be a candidate")
    return errors


def venue_line(record: dict[str, Any]) -> str:
    venue = str(record.get("venue") or "")
    volume, issue = record.get("volume"), record.get("issue")
    article, pages = record.get("article_number"), record.get("pages")
    if volume and issue:
        venue += f", {volume}({issue})"
    elif volume:
        venue += f", {volume}"
    elif issue:
        venue += f", N. {issue}"
    locator = article or pages
    if locator:
        # Avoid repeating an article number already used as the page locator.
        venue += f", {locator}"
    return venue


def identifier_line(record: dict[str, Any]) -> str:
    parts: list[str] = []
    doi = record.get("doi")
    if doi:
        parts.append(f'DOI: <a href="https://doi.org/{html.escape(str(doi), quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(str(doi))}</a>')
    if record.get("data_doi"):
        data_doi = html.escape(str(record["data_doi"]), quote=True)
        parts.append(f'Data DOI: <a href="https://doi.org/{data_doi}" target="_blank" rel="noopener noreferrer">{html.escape(str(record["data_doi"]))}</a>')
    if record.get("arxiv"):
        arxiv = html.escape(str(record["arxiv"]))
        parts.append(f'arXiv: <a href="https://arxiv.org/abs/{arxiv}" target="_blank" rel="noopener noreferrer">{arxiv}</a>')
    if record.get("ads_bibcode"):
        bibcode = html.escape(str(record["ads_bibcode"]))
        parts.append(f'ADS: <a href="https://ui.adsabs.harvard.edu/abs/{bibcode}" target="_blank" rel="noopener noreferrer">{bibcode}</a>')
    return " | ".join(parts)


def render_publication(record: dict[str, Any]) -> str:
    badges = [f'<span class="badge">{record["year"]}</span>']
    if record.get("first_author"):
        badges.append('<span class="first-author-badge">★ <span class="lang-it">1° Autore</span><span class="lang-en">1st Author</span></span>')
    if record.get("discovery"):
        badges.append('<span class="note">⭐ <span class="lang-it">SCOPERTA</span><span class="lang-en">DISCOVERY</span></span>')
    if record.get("status") == "preprint":
        badges.append('<span class="note note-neutral"><span class="lang-it">Preprint</span><span class="lang-en">Preprint</span></span>')
    elif record.get("status") == "accepted":
        badges.append('<span class="note note-neutral"><span class="lang-it">Accettato</span><span class="lang-en">Accepted</span></span>')
    if record.get("role") == "acknowledgment":
        badges.append('<span class="note note-neutral">Acknowledgments</span>')
    title = html.escape(str(record["title"]))
    url = record.get("url")
    title_html = (
        f'<a href="{html.escape(str(url), quote=True)}" target="_blank" rel="noopener noreferrer">{title}</a>'
        if url else title
    )
    note_it = str((record.get("notes") or {}).get("it") or "")
    note_en = str((record.get("notes") or {}).get("en") or "")
    note_html = ""
    if note_it or note_en:
        note_html = (
            ' <span class="note note-neutral">'
            f'<span class="lang-it">{html.escape(note_it)}</span>'
            f'<span class="lang-en">{html.escape(note_en)}</span></span>'
        )
    identifiers_html = identifier_line(record)
    return f'''        <article class="pub" id="pub-{html.escape(str(record['id']), quote=True)}" data-publication-id="{html.escape(str(record['id']), quote=True)}" data-year="{record['year']}" data-first="{str(bool(record.get('first_author'))).lower()}" data-discovery="{str(bool(record.get('discovery'))).lower()}" data-refereed="{str(bool(record.get('refereed'))).lower()}" data-role="{html.escape(str(record.get('role')), quote=True)}" data-category="{html.escape(str(record.get('category')), quote=True)}">
          <p class="authors">{' '.join(badges)} {html.escape(str(record['authors_display']))}</p>
          <h4 class="title">{title_html}</h4>
          <p class="journal">{html.escape(venue_line(record))}{note_html}</p>
          {f'<p class="doi">{identifiers_html}</p>' if identifiers_html else ''}
          <div class="pub-actions">
            <button type="button" class="copy-btn" data-copy-citation="{html.escape(str(record['id']), quote=True)}"><span class="lang-it">📋 Citazione</span><span class="lang-en">📋 Citation</span></button>
            <button type="button" class="copy-btn" data-copy-bibtex="{html.escape(str(record['id']), quote=True)}">📦 BibTeX</button>
          </div>
        </article>'''


def sorted_publications(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(records, key=lambda r: (str(r.get("date") or r.get("year")), str(r.get("title"))), reverse=True)


def render_publications_block(data: dict[str, Any]) -> str:
    pubs = [p for p in data.get("publications", []) if not p.get("hold")]
    chunks: list[str] = []
    for category, icon, title_it, title_en in CATEGORIES:
        records = sorted_publications([p for p in pubs if p.get("category") == category])
        if not records:
            continue
        intro = ""
        if category == "acknowledgments":
            intro = '''        <p class="category-note"><span class="lang-it">Contributi riconosciuti negli Acknowledgments: mostrati separatamente e non inclusi nei conteggi delle pubblicazioni o della timeline.</span><span class="lang-en">Contributions recognized in the Acknowledgments: shown separately and excluded from publication counts and the timeline.</span></p>\n'''
        body = "\n\n".join(render_publication(record) for record in records)
        chunks.append(f'''      <section class="pub-category-container" data-publication-category="{category}" aria-labelledby="pub-category-{category}">
        <h3 class="subsection-title" id="pub-category-{category}">{icon} <span class="lang-it">{html.escape(title_it)}</span><span class="lang-en">{html.escape(title_en)}</span></h3>
{intro}{body}
      </section>''')
    bibtex_map = {p["id"]: {"citation": p["citation"], "bibtex": p["bibtex"]} for p in pubs}
    bibtex_json = json.dumps(bibtex_map, ensure_ascii=False, indent=2).replace("</", "<\\/")
    chunks.append(f'''      <p class="pub-no-results" id="pub-no-results" hidden aria-live="polite"><span class="lang-it">Nessuna pubblicazione corrisponde alla ricerca o al filtro selezionato.</span><span class="lang-en">No publications match the selected search or filter.</span></p>
      <script type="application/json" id="publication-citation-data">
{bibtex_json}
      </script>''')
    return "\n\n".join(chunks)


def render_timeline_block(data: dict[str, Any]) -> str:
    authored = [p for p in data.get("publications", []) if p.get("role") == "author" and not p.get("hold")]
    years = sorted({int(p["year"]) for p in authored}, reverse=True)
    groups: list[tuple[str, list[int]]] = []
    if years:
        groups = [(str(year), [year]) for year in years[:4]]
        older = years[4:]
        if older:
            label = f"{max(older)}-{min(older)}" if len(older) > 1 else str(older[0])
            groups.append((label, older))
    colors = ["", "", "#FC3D21", "#718096", "#A0AEC0"]
    chunks = []
    for index, (label, group_years) in enumerate(groups):
        records = [p for p in authored if int(p["year"]) in group_years]
        refereed = sum(1 for p in records if p.get("refereed"))
        years_attr = ",".join(str(year) for year in group_years)
        style = f' style="background:{colors[index]}"' if index < len(colors) and colors[index] else ""
        chunks.append(f'''        <div class="timeline-item" role="button" tabindex="0" data-timeline-years="{years_attr}" aria-label="{label}: {len(records)}">
          <span class="timeline-left"><span class="dot"{style}></span><span class="year">{label}</span></span>
          <span class="timeline-counts"><span><strong class="count-num">{len(records)}</strong> tot</span><span><strong class="ref-num">{refereed}</strong> Ref.</span></span>
        </div>''')
    return "\n".join(chunks)


def render_bibtex(data: dict[str, Any]) -> str:
    pubs = [p for p in data.get("publications", []) if not p.get("hold")]
    authored = sorted_publications([p for p in pubs if p.get("role") == "author"])
    acknowledged = sorted_publications([p for p in pubs if p.get("role") == "acknowledgment"])
    chunks = [
        "% Giuseppe Conzo — curated publication export",
        f"% Generated from data/publications.json; updated {data.get('updated_at')}",
        "",
        "% Authored works (including preprints and accepted works)",
    ]
    chunks.extend(record["bibtex"].strip() + "\n" for record in authored)
    if acknowledged:
        chunks.extend(["% Acknowledgment-only contributions (not counted as publications)"])
        chunks.extend(record["bibtex"].strip() + "\n" for record in acknowledged)
    return "\n".join(chunks).rstrip() + "\n"


def replace_between(text: str, start: str, end: str, replacement: str) -> str:
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    if not pattern.search(text):
        raise ValueError(f"missing render markers: {start} / {end}")
    return pattern.sub(start + "\n" + replacement + "\n      " + end, text, count=1)


def replace_id_text(text: str, element_id: str, value: Any) -> str:
    pattern = re.compile(r'(<[^>]+\bid="' + re.escape(element_id) + r'"[^>]*>)(.*?)(</[^>]+>)', re.DOTALL)
    if not pattern.search(text):
        return text
    return pattern.sub(lambda m: m.group(1) + html.escape(str(value)) + m.group(3), text, count=1)


def format_updated_dates(updated_at: str) -> tuple[str, str]:
    parsed = date.fromisoformat(updated_at)
    months_it = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"]
    months_en = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
    return (
        f"{parsed.day} {months_it[parsed.month - 1]} {parsed.year}",
        f"{months_en[parsed.month - 1]} {parsed.day}, {parsed.year}",
    )


def render_html(data: dict[str, Any], current_html: str) -> str:
    rendered = replace_between(
        current_html,
        "<!-- TIMELINE:START -->",
        "<!-- TIMELINE:END -->",
        render_timeline_block(data),
    )
    rendered = replace_between(
        rendered,
        "<!-- PUBLICATIONS:START -->",
        "<!-- PUBLICATIONS:END -->",
        render_publications_block(data),
    )
    totals = counts(data)
    rendered = replace_id_text(rendered, "metric-pubs-count", f"{totals['authored']} / {totals['first_author']}")
    for element_id in ("sec-total-pubs", "sec-total-pubs-en", "profile-total-pubs", "profile-total-pubs-en"):
        rendered = replace_id_text(rendered, element_id, totals["authored"])
    for element_id in ("sec-first-pubs", "sec-first-pubs-en", "profile-first-pubs", "profile-first-pubs-en"):
        rendered = replace_id_text(rendered, element_id, totals["first_author"])
    for element_id in ("profile-ack-pubs", "profile-ack-pubs-en", "sec-ack-pubs", "sec-ack-pubs-en"):
        rendered = replace_id_text(rendered, element_id, totals["acknowledgments"])
    exo_count = len(re.findall(r'data-exoplanet-card(?:\s|=|>)', rendered))
    for element_id in ("metric-exo-count", "exo-discovered-count-it", "exo-discovered-count-en"):
        rendered = replace_id_text(rendered, element_id, exo_count)
    updated_it, updated_en = format_updated_dates(str(data["updated_at"]))
    rendered = replace_id_text(rendered, "publications-updated-it", updated_it)
    rendered = replace_id_text(rendered, "publications-updated-en", updated_en)
    return rendered


def check_html(root: Path, data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    index = root / "index.html"
    if not index.exists():
        return ["index.html is missing"]
    text = index.read_text(encoding="utf-8")
    try:
        expected = render_html(data, text)
    except ValueError as exc:
        errors.append(str(exc))
    else:
        if expected != text:
            errors.append("index.html is not up to date; run scripts/update_publications.py --render")
    bib_path = root / "export-bibtex.bib"
    if not bib_path.exists() or bib_path.read_text(encoding="utf-8") != render_bibtex(data):
        errors.append("export-bibtex.bib is not up to date; run scripts/update_publications.py --render")
    ids = re.findall(r'\bid="([^"]+)"', text)
    duplicates = sorted({item for item in ids if ids.count(item) > 1})
    if duplicates:
        errors.append(f"duplicate HTML ids: {duplicates}")
    for match in re.finditer(r'<a\b[^>]*\btarget="_blank"[^>]*>', text, re.IGNORECASE):
        tag = match.group(0)
        rel = re.search(r'\brel="([^"]*)"', tag, re.IGNORECASE)
        values = set((rel.group(1) if rel else "").split())
        if not {"noopener", "noreferrer"}.issubset(values):
            errors.append(f"target=_blank link without rel=noopener noreferrer: {tag[:120]}")
    for match in re.finditer(r'<img\b[^>]*>', text, re.IGNORECASE):
        if not re.search(r'\balt="[^"]*"', match.group(0), re.IGNORECASE):
            errors.append(f"image without alt attribute: {match.group(0)[:120]}")
    for attr, target in re.findall(r'\b(href|src)="([^"]+)"', text):
        if target.startswith(("#", "data:", "mailto:", "tel:", "${")) or re.match(r"https?://", target):
            continue
        local = urllib.parse.unquote(target.split("#", 1)[0].split("?", 1)[0])
        if local and not (root / local).exists():
            errors.append(f"missing local {attr} target: {target}")
    publication_block = ""
    match = re.search(r"<!-- PUBLICATIONS:START -->(.*?)<!-- PUBLICATIONS:END -->", text, re.DOTALL)
    if match:
        publication_block = match.group(1)
    for hold in data.get("holds", []):
        for key in ("doi", "arxiv", "ads_bibcode"):
            value = str(hold.get(key) or "")
            if value and value in publication_block:
                errors.append(f"held identifier {value} appears in rendered publications")
            if value and bib_path.exists() and value in bib_path.read_text(encoding="utf-8"):
                errors.append(f"held identifier {value} appears in BibTeX export")
    return errors


def fetch_text(url: str, accept: str = "application/json") -> str:
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed public APIs
        return response.read().decode("utf-8")


def parse_orcid_works(payload: dict[str, Any]) -> list[dict[str, Any]]:
    remotes: list[dict[str, Any]] = []
    for group in payload.get("group", []):
        summaries = group.get("work-summary", [])
        if not summaries:
            continue
        # Prefer the summary with the richest external identifiers.
        summary = max(summaries, key=lambda item: len((item.get("external-ids") or {}).get("external-id", [])))
        external_ids = (summary.get("external-ids") or {}).get("external-id", [])
        doi = arxiv = bibcode = ""
        for external in external_ids:
            kind = str(external.get("external-id-type") or "").lower()
            value = str(external.get("external-id-value") or "")
            if kind == "doi":
                doi = normalize_doi(value)
                if doi.startswith("10.48550/arxiv."):
                    arxiv = normalize_arxiv(doi)
                    doi = ""
            elif kind == "arxiv":
                arxiv = normalize_arxiv(value)
            elif kind in {"bibcode", "ads"}:
                bibcode = normalize_bibcode(value)
        title = (((summary.get("title") or {}).get("title") or {}).get("value") or "").strip()
        journal = ((summary.get("journal-title") or {}).get("value") or "").strip()
        pub_date = summary.get("publication-date") or {}
        year_value = ((pub_date.get("year") or {}).get("value"))
        month_value = ((pub_date.get("month") or {}).get("value"))
        day_value = ((pub_date.get("day") or {}).get("value"))
        year = int(year_value) if str(year_value or "").isdigit() else None
        date_value = None
        if year:
            date_value = str(year)
            if str(month_value or "").isdigit():
                date_value += f"-{int(month_value):02d}"
                if str(day_value or "").isdigit():
                    date_value += f"-{int(day_value):02d}"
        remotes.append({
            "title": title,
            "authors": [],
            "year": year,
            "date": date_value,
            "venue": journal,
            "doi": doi or None,
            "arxiv": arxiv or None,
            "ads_bibcode": bibcode or None,
            "url": ((summary.get("url") or {}).get("value") or None),
            "status": "preprint" if arxiv and not doi else "published",
            "source": {"kind": "orcid", "detail": ORCID},
        })
    return dedupe_remotes(remotes)


def crossref_date(message: dict[str, Any]) -> tuple[int | None, str | None]:
    for key in ("published", "published-print", "published-online", "issued", "created"):
        parts = (((message.get(key) or {}).get("date-parts") or [[]])[0])
        if parts and isinstance(parts[0], int):
            year = parts[0]
            date_value = str(year)
            if len(parts) > 1 and isinstance(parts[1], int):
                date_value += f"-{parts[1]:02d}"
                if len(parts) > 2 and isinstance(parts[2], int):
                    date_value += f"-{parts[2]:02d}"
            return year, date_value
    return None, None


def parse_crossref(payload: dict[str, Any]) -> dict[str, Any]:
    message = payload.get("message", payload)
    year, date_value = crossref_date(message)
    authors = []
    for author in message.get("author", []):
        authors.append({
            "family": author.get("family", ""),
            "given": author.get("given", ""),
            "orcid": author.get("ORCID", ""),
        })
    doi = normalize_doi(message.get("DOI"))
    arxiv = normalize_arxiv(doi) if doi.startswith("10.48550/arxiv.") else ""
    return {
        "title": (message.get("title") or [""])[0],
        "authors": authors,
        "year": year,
        "date": date_value,
        "venue": (message.get("container-title") or [""])[0],
        "volume": message.get("volume"),
        "issue": message.get("issue"),
        "pages": message.get("page"),
        "article_number": message.get("article-number"),
        "doi": None if arxiv else (doi or None),
        "arxiv": arxiv or None,
        "url": message.get("URL"),
        "status": "published",
        "source": {"kind": "crossref", "detail": doi},
    }


def parse_arxiv_atom(xml_text: str) -> list[dict[str, Any]]:
    ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    root = ET.fromstring(xml_text)
    remotes = []
    for entry in root.findall("atom:entry", ns):
        entry_id = entry.findtext("atom:id", default="", namespaces=ns)
        arxiv = normalize_arxiv(entry_id)
        title = re.sub(r"\s+", " ", entry.findtext("atom:title", default="", namespaces=ns)).strip()
        authors = [node.findtext("atom:name", default="", namespaces=ns).strip() for node in entry.findall("atom:author", ns)]
        published = entry.findtext("atom:published", default="", namespaces=ns)
        journal_ref = entry.findtext("arxiv:journal_ref", default="", namespaces=ns).strip()
        comment = entry.findtext("arxiv:comment", default="", namespaces=ns).strip()
        doi = normalize_doi(entry.findtext("arxiv:doi", default="", namespaces=ns))
        status = "published" if journal_ref or doi else ("accepted" if "accepted" in comment.lower() else "preprint")
        remotes.append({
            "title": title,
            "authors": authors,
            "year": int(published[:4]) if published[:4].isdigit() else None,
            "date": published[:10] if len(published) >= 10 else None,
            "venue": journal_ref or "arXiv preprint",
            "doi": doi or None,
            "arxiv": arxiv or None,
            "url": f"https://arxiv.org/abs/{arxiv}" if arxiv else entry_id,
            "status": status,
            "comment": comment,
            "source": {"kind": "arxiv", "detail": arxiv},
        })
    return remotes


def merge_remote_fields(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in extra.items():
        if key == "authors":
            if len(value or []) > len(merged.get("authors") or []):
                merged[key] = value
        elif value not in (None, "", []):
            # Crossref/arXiv enrichment wins over sparse ORCID summaries, except
            # that a journal DOI must not erase an arXiv identifier.
            merged[key] = value
    if base.get("arxiv") and not merged.get("arxiv"):
        merged["arxiv"] = base["arxiv"]
    if base.get("doi") and not merged.get("doi"):
        merged["doi"] = base["doi"]
    return merged


def dedupe_remotes(remotes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for remote in remotes:
        match = find_match(result, remote)
        if match is None:
            result.append(copy.deepcopy(remote))
        else:
            match.update(merge_remote_fields(match, remote))
    return result


def enrich_remote(
    remote: dict[str, Any],
    crossref_fetcher: Callable[[str], dict[str, Any]] | None = None,
    arxiv_fetcher: Callable[[str], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    enriched = copy.deepcopy(remote)
    if enriched.get("doi") and crossref_fetcher:
        try:
            enriched = merge_remote_fields(enriched, crossref_fetcher(str(enriched["doi"])))
        except Exception as exc:  # network enrichment is best-effort in Actions
            enriched.setdefault("enrichment_errors", []).append(f"Crossref: {exc}")
    if enriched.get("arxiv") and arxiv_fetcher:
        try:
            matches = arxiv_fetcher(str(enriched["arxiv"]))
            if matches:
                enriched = merge_remote_fields(enriched, matches[0])
        except Exception as exc:
            enriched.setdefault("enrichment_errors", []).append(f"arXiv: {exc}")
    return enriched


def update_known_record(record: dict[str, Any], remote: dict[str, Any]) -> bool:
    before = copy.deepcopy(record)
    overrides = set(record.get("override_fields") or [])
    was_preprint = record.get("status") in {"preprint", "accepted"} or record.get("category") == "preprints"
    became_published = was_preprint and remote.get("status") == "published" and bool(remote.get("doi") or remote.get("venue"))
    fields = [
        "title", "year", "date", "venue", "volume", "issue", "pages",
        "article_number", "doi", "arxiv", "ads_bibcode", "url", "status",
    ]
    for field in fields:
        value = remote.get(field)
        if value in (None, "", []):
            continue
        if field in overrides and not (became_published and field in {"venue", "doi", "status", "year", "date"}):
            continue
        if field == "title" and record.get("title"):
            continue
        if field == "venue" and record.get("venue") and not became_published:
            continue
        if field == "status" and record.get("status") == "published":
            continue
        record[field] = value
    authors = remote.get("authors") or []
    if authors and (not record.get("authors_full") or not record.get("authors_complete")):
        full = full_author_names(authors)
        if len(full) > len(record.get("authors_full") or []):
            record["authors_full"] = full
            record["authors_complete"] = True
    if became_published:
        record["status"] = "published"
        if "category_locked" not in overrides:
            record["category"] = infer_category(record)
        record["refereed"] = record["category"] in {"refereed", "open-journals"}
        if "citation_locked" not in overrides:
            record["citation"] = make_citation(record)
        if "bibtex_locked" not in overrides:
            record["bibtex"] = make_bibtex(record)
    return record != before


def new_record_from_remote(remote: dict[str, Any], used_ids: set[str], today: str) -> dict[str, Any]:
    authors = remote.get("authors") or []
    year = int(remote.get("year") or today[:4])
    first_family = author_family_given(authors[0])[0] if authors else "publication"
    base_id = slugify(f"{first_family}-{year}-{remote.get('title')}")
    record: dict[str, Any] = {
        "id": unique_id(base_id, used_ids),
        "title": remote.get("title") or "Untitled",
        "authors_display": display_authors(authors),
        "authors_full": full_author_names(authors),
        "authors_complete": bool(authors),
        "year": year,
        "date": remote.get("date"),
        "venue": remote.get("venue") or ("arXiv preprint" if remote.get("arxiv") else ""),
        "volume": remote.get("volume"),
        "issue": remote.get("issue"),
        "pages": remote.get("pages"),
        "article_number": remote.get("article_number"),
        "doi": normalize_doi(remote.get("doi")) or None,
        "data_doi": normalize_doi(remote.get("data_doi")) or None,
        "arxiv": normalize_arxiv(remote.get("arxiv")) or None,
        "ads_bibcode": normalize_bibcode(remote.get("ads_bibcode")) or None,
        "url": remote.get("url") or (f"https://doi.org/{remote['doi']}" if remote.get("doi") else None),
        "category": infer_category(remote),
        "role": "author",
        "first_author": first_author_is_conzo(authors),
        "discovery": False,
        "refereed": infer_category(remote) in {"refereed", "open-journals"},
        "status": remote.get("status") or ("preprint" if remote.get("arxiv") and not remote.get("doi") else "published"),
        "notes": {"it": "", "en": ""},
        "citation": "",
        "bibtex": "",
        "source": remote.get("source") or {"kind": "automation", "detail": today},
        "override_fields": [],
        "hold": False,
    }
    record["citation"] = make_citation(record)
    record["bibtex"] = make_bibtex(record)
    return record


def candidate_from_remote(remote: dict[str, Any], reason: str, today: str, used_ids: set[str]) -> dict[str, Any]:
    base = slugify(f"candidate-{remote.get('year') or today[:4]}-{remote.get('title')}")
    return {
        "id": unique_id(base, used_ids),
        "decision": "pending",
        "reason": reason,
        "discovered_at": today,
        "title": remote.get("title") or "",
        "authors": full_author_names(remote.get("authors") or []),
        "year": remote.get("year"),
        "date": remote.get("date"),
        "venue": remote.get("venue") or "",
        "doi": normalize_doi(remote.get("doi")) or None,
        "arxiv": normalize_arxiv(remote.get("arxiv")) or None,
        "ads_bibcode": normalize_bibcode(remote.get("ads_bibcode")) or None,
        "url": remote.get("url"),
        "status": remote.get("status"),
        "source": remote.get("source") or {},
    }


def process_approved_candidates(
    data: dict[str, Any], candidates: dict[str, Any], today: str
) -> int:
    """Import candidates explicitly approved in the candidates file.

    Approval is a reviewed file change in a pull request: set decision to
    "approved" and, for acknowledgment-only works, approved_role to
    "acknowledgment".  Optional approved_record fields override metadata.
    """
    imported = 0
    remaining = []
    used_ids = {str(p["id"]) for p in data.get("publications", [])}
    for candidate in candidates.get("candidates", []):
        if candidate.get("decision") != "approved":
            remaining.append(candidate)
            continue
        if matching_hold(data, candidate) or find_match(data.get("publications", []), candidate):
            continue
        remote = {
            "title": candidate.get("title"),
            "authors": candidate.get("authors") or [],
            "year": candidate.get("year"),
            "date": candidate.get("date"),
            "venue": candidate.get("venue"),
            "doi": candidate.get("doi"),
            "arxiv": candidate.get("arxiv"),
            "ads_bibcode": candidate.get("ads_bibcode"),
            "url": candidate.get("url"),
            "status": candidate.get("status") or "published",
            "source": {"kind": "approved-candidate", "detail": candidate.get("id")},
        }
        remote.update(candidate.get("approved_record") or {})
        record = new_record_from_remote(remote, used_ids, today)
        if candidate.get("approved_role") == "acknowledgment":
            record["role"] = "acknowledgment"
            record["category"] = "acknowledgments"
            record["first_author"] = False
            record["discovery"] = False
            record["notes"] = {
                "it": "Contributo riconosciuto negli Acknowledgments; non conteggiato tra le pubblicazioni.",
                "en": "Contribution recognized in the Acknowledgments; not counted as a publication.",
            }
        data.setdefault("publications", []).append(record)
        imported += 1
    candidates["candidates"] = remaining
    return imported


def merge_remote_records(
    data: dict[str, Any],
    candidates: dict[str, Any],
    remotes: list[dict[str, Any]],
    today: str | None = None,
) -> dict[str, int]:
    today = today or date.today().isoformat()
    stats = {"known_updated": 0, "added": 0, "candidates_added": 0, "held": 0, "approved_imported": 0}
    stats["approved_imported"] = process_approved_candidates(data, candidates, today)
    publications = data.setdefault("publications", [])
    candidate_list = candidates.setdefault("candidates", [])
    used_ids = {str(p["id"]) for p in publications} | {str(c["id"]) for c in candidate_list}
    for remote in dedupe_remotes(remotes):
        if not remote.get("title"):
            continue
        if matching_hold(data, remote):
            stats["held"] += 1
            continue
        known = find_match(publications, remote)
        if known is not None:
            if update_known_record(known, remote):
                stats["known_updated"] += 1
            continue
        if find_match(candidate_list, remote):
            continue
        authors = remote.get("authors") or []
        status = conzo_author_status(authors)
        if status is True:
            publications.append(new_record_from_remote(remote, used_ids, today))
            stats["added"] += 1
        else:
            reason = (
                "acknowledgment_or_not_author"
                if status is False
                else "authorship_not_verified_by_crossref_or_arxiv"
            )
            candidate_list.append(candidate_from_remote(remote, reason, today, used_ids))
            stats["candidates_added"] += 1
    return stats


def fetch_crossref(doi: str) -> dict[str, Any]:
    url = "https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="")
    return parse_crossref(json.loads(fetch_text(url)))


def fetch_arxiv(arxiv_id: str) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"id_list": arxiv_id, "max_results": 1})
    return parse_arxiv_atom(fetch_text("https://export.arxiv.org/api/query?" + query, accept="application/atom+xml"))


def fetch_remote_records(data: dict[str, Any]) -> list[dict[str, Any]]:
    orcid_payload = json.loads(fetch_text(f"https://pub.orcid.org/v3.0/{ORCID}/works"))
    remotes = parse_orcid_works(orcid_payload)
    # Also enrich known DOI/arXiv records so a preprint/accepted work can move
    # to its published form even before ORCID catches up.
    for record in data.get("publications", []):
        remote = {
            "title": record.get("title"),
            "authors": [],
            "year": record.get("year"),
            "date": record.get("date"),
            "venue": record.get("venue"),
            "doi": record.get("doi"),
            "arxiv": record.get("arxiv"),
            "ads_bibcode": record.get("ads_bibcode"),
            "url": record.get("url"),
            "status": record.get("status"),
            "source": {"kind": "known-record", "detail": record.get("id")},
        }
        if remote["doi"] or remote["arxiv"]:
            remotes.append(remote)
    enriched = [enrich_remote(remote, fetch_crossref, fetch_arxiv) for remote in dedupe_remotes(remotes)]
    return dedupe_remotes(enriched)


def render_all(root: Path, data: dict[str, Any]) -> list[Path]:
    changed: list[Path] = []
    index = root / "index.html"
    if write_if_changed(index, render_html(data, index.read_text(encoding="utf-8"))):
        changed.append(index)
    bib = root / "export-bibtex.bib"
    if write_if_changed(bib, render_bibtex(data)):
        changed.append(bib)
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--render", action="store_true", help="render static HTML/BibTeX offline")
    mode.add_argument("--check", action="store_true", help="validate data and rendered files offline")
    mode.add_argument("--update", action="store_true", help="fetch ORCID/Crossref/arXiv and update (GitHub Actions)")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--today", help="ISO date override, mainly for tests")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    data_path = root / "data" / "publications.json"
    candidates_path = root / "data" / "publication-candidates.json"
    data = load_json(data_path)
    candidates = load_json(candidates_path) if candidates_path.exists() else {"schema_version": 1, "candidates": []}
    errors = validate_data(data, candidates)
    if errors:
        print("\n".join(f"ERROR: {error}" for error in errors), file=sys.stderr)
        return 1
    if args.check:
        errors = check_html(root, data)
        if errors:
            print("\n".join(f"ERROR: {error}" for error in errors), file=sys.stderr)
            return 1
        totals = counts(data)
        print(f"OK: {totals['authored']} authored, {totals['first_author']} first-author, {totals['acknowledgments']} acknowledgment-only")
        return 0
    if args.render:
        changed = render_all(root, data)
        print("Rendered: " + (", ".join(str(path.relative_to(root)) for path in changed) or "no changes"))
        return 0
    today = args.today or datetime.now(timezone.utc).date().isoformat()
    before_data = copy.deepcopy(data)
    before_candidates = copy.deepcopy(candidates)
    remotes = fetch_remote_records(data)
    stats = merge_remote_records(data, candidates, remotes, today=today)
    errors = validate_data(data, candidates)
    if errors:
        print("\n".join(f"ERROR: {error}" for error in errors), file=sys.stderr)
        return 1
    changed_records = data != before_data or candidates != before_candidates
    if changed_records:
        data["updated_at"] = today
    write_json(data_path, data)
    write_json(candidates_path, candidates)
    changed = render_all(root, data)
    print(json.dumps({"stats": stats, "counts": counts(data), "rendered": [str(p.relative_to(root)) for p in changed]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
