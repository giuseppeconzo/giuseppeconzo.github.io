# Giuseppe Conzo — scientific website

Static bilingual website published with GitHub Pages at
<https://giuseppeconzo.github.io/>.

## Publication data

`data/publications.json` is the canonical, versioned source for the static
publication list, counters, timeline and `export-bibtex.bib`. The rendered
HTML is committed to `index.html`, so the publication list remains readable
without JavaScript.

Confirmed counting rules:

- 15 authored works, including preprints and accepted works;
- 8 first-author works;
- 2 acknowledgment-only contributions, displayed separately and excluded
  from publication counts and the timeline;
- Heidari et al. 2026 is included as an accepted co-authored work.

Regenerate and validate everything offline with:

```bash
python3 scripts/update_publications.py --render
python3 scripts/update_publications.py --check
python3 -m unittest discover -s tests -v
```

## Weekly automation

`.github/workflows/update-publications.yml` runs every Monday and can also be
started manually. It reads the public ORCID record
`0000-0002-2412-1558`, enriches DOI metadata through Crossref and arXiv
metadata through the arXiv API, runs the tests, renders the site and opens or
updates a pull request. It never commits directly to `main`. If the first run
can push the automation branch but cannot create the pull request, enable
**Settings → Actions → General → Workflow permissions → Allow GitHub Actions
to create and approve pull requests** in the repository settings.

A new work is added automatically only when Crossref or arXiv metadata
verifies Giuseppe Conzo as an author. Ambiguous works and works where he is
not in the author list — including acknowledgment-only contributions — go to
`data/publication-candidates.json` and are not published.

Deduplication uses DOI, arXiv ID, ADS bibcode and normalized title. Curated
role, category, discovery flag, display authors, notes and citation are not
overwritten by remote metadata. When a known preprint becomes published, its
status/category/citation/BibTeX are updated while curated notes and role are
preserved.

## Holds

These records are deliberately blocked in `data/publications.json`:

- Gliese 48 b / OEJV 273 / arXiv:2605.11123 — arXiv v3 withdrawn;
- TIC 393818343 c / arXiv:2410.07425 — controversial planet status;
- the duplicate VizieR dataset record for ExoClock III.

Do not remove a hold unless Giuseppe explicitly decides to publish that work.
The commented Gliese card/media on the site must remain disabled while the
hold is active.

## Approving a candidate

Review the automation pull request first. To approve a candidate, edit its
entry in `data/publication-candidates.json` in that pull request:

```json
{
  "decision": "approved",
  "approved_role": "author"
}
```

Use `"approved_role": "acknowledgment"` for an acknowledgment-only
contribution. Optional `approved_record` fields can correct title, venue,
identifiers or other metadata. After the approval is merged, the next update
imports the candidate into `data/publications.json` and renders it. Set
`"decision": "rejected"` to keep a candidate from being proposed again.

## Optional NASA ADS token

The current automation does not need a NASA ADS token. If ADS enrichment is
added later, create the token in NASA ADS and store it only as a GitHub
Actions repository secret named `NASA_ADS_API_TOKEN` under
**Settings → Secrets and variables → Actions**. Never commit the token or send
it in chat. The workflow can then expose it to the update step as an
environment variable from `secrets.NASA_ADS_API_TOKEN`.

## Press & Media automation

The Press section is rendered from `data/press.json` by
`scripts/update_press.py` (`--render` / `--check` offline, `--update` for
discovery). The `Update press` workflow runs every Monday at 05:47 UTC,
searches free keyless news sources (Google News RSS, Bing News RSS, GDELT)
for articles about Giuseppe Conzo, and opens a pull request from
`automation/press-update` only if something changed. Only allowlisted
outlets (major newspapers, science magazines, agencies, institutions) are
added automatically, at most 3 per run; everything else lands in
`data/press-candidates.json` and is never published automatically.
Articles about works on hold (Gliese 48 b / Ross 318 b, TIC 393818343 c)
are never auto-added. To publish a pending candidate, move its entry into
`data/press.json` (adding an English title) in a pull request and re-render.
The press list shows at most 6 cards; beyond that it scrolls vertically
inside the same physical space.
