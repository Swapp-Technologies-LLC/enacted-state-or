<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/readme/banner-dark.svg">
    <img alt="Enacted — Oregon. What changed. What’s current. Who to ask." src="docs/readme/banner-light.svg" width="100%">
  </picture>
</p>

<p align="center">
  <img alt="Records: Markdown + YAML" src="docs/readme/badge-records.svg">
  <img alt="Provenance: SHA-256 per source" src="docs/readme/badge-provenance.svg">
  <img alt="Models in pipeline: none" src="docs/readme/badge-models.svg">
  <img alt="Checks: Python 3.12+" src="docs/readme/badge-python.svg">
  <a href="LICENSE-DATA"><img alt="Records licence: CC0 1.0" src="docs/readme/badge-license-data.svg"></a>
  <a href="LICENSE"><img alt="Code: MIT" src="docs/readme/badge-license-code.svg"></a>
</p>

# Enacted: Oregon records

This repository records the enacted law. It does not advise, approve, determine, or certify anything.

Nothing here is legal advice, and using it does not create an attorney-client relationship with anyone. The government source cited in each record controls: a record may have been amended, superseded or corrected since it was fetched. If a decision depends on a rule, read the cited source and, where it matters, ask the office named for that jurisdiction or a licensed professional there.

These records are prepared for enacted.app. The Oregon pages are not live there yet.

## Contents

- [What's in it](#whats-in-it)
- [Coverage](#coverage)
  - [Zoning and land use](#zoning-and-land-use)
- [How a record is made](#how-a-record-is-made)
- [Checking the records](#checking-the-records)
- [Reuse and licences](#reuse-and-licences)
- [Corrections](#corrections)
- [About](#about)

## What's in it

| Path | What it holds |
| :-- | :-- |
| `<jurisdiction>/ordinances/` | Zoning and land-use records for that county, one Markdown file per ordinance or proposed amendment |
| `<jurisdiction>/authority.yaml` | Who to ask: the office's public line, quoted from the government's own contact page, with that page's SHA-256 |
| `sources/or/clackamas/source.yaml` | Source configuration for Clackamas County (`www.clackamas.us` only) |
| `sources/or/clackamas/health_rulings.yaml` | Founder rulings on matched health watch terms (`ordinance`, `terms`, `decision`, `decided_by`, `decided_at`) |
| `sources/health_watch_terms.yaml`, `sources/health_watch_terms.sha256` | Copy of the site's health watch term list and its SHA-256 checksum |
| `sources/or/clackamas/timeline/` | Dated, hash-chained copies of `robots.txt` and the county's liability/public-domain policy page, plus `timeline.jsonl`, `timeline.head.json` (row count and SHA-256 of the newest row), and `TIMELINE.md` |
| `sources/or/clackamas/zdo/` | Captured baseline text of each Zoning and Development Ordinance section (`sections/<number>.txt`), committed plain-text source captures (`source_captures/<sha>.txt`), `index.json`, `history.json`, `proposed.json`, `needs_review.json`, and `accepted_unattributed_changes.yaml` |
| `sources/contracts/clackamas_zdo.yaml` | Selectors and required fields contract for the Clackamas County ZDO importer |
| `.cache/` | Saved copy of the contact page HTML so its SHA-256 hash can be recomputed (raw legislative HTML cache is gitignored and not committed) |
| `coverage.json` | Every jurisdiction this repository tracks |
| `verify_corpus_integrity.py`, `tests/`, `scripts/` | The checks, policy timeline tools, and deterministic importer |

## Coverage

### Zoning and land use

1 Oregon jurisdiction is tracked here: Clackamas County.

| Jurisdiction | Folder | Source | Status |
| :-- | :-- | :-- | :-- |
| Clackamas County | [`clackamas/`](clackamas/) | Clackamas County Zoning and Development Ordinance ([www.clackamas.us/planning/zdo](https://www.clackamas.us/planning/zdo)) | Records |

## How a record is made

- **Policy and `robots.txt` checked first.** Every run executes `scripts/source_timeline.py` before fetching any legislative page, records exact `robots.txt` bytes and normalized policy text under `sources/or/clackamas/timeline/` (anchored by `timeline.head.json`), and stops with exit code 3 if terms are unaccepted or changed.
- **From the government's own site.** Each record names its source (`primary_source_url`), the SHA-256 of the exact page fetched (`source_sha256`), and when it was fetched in UTC (`source_fetched_at`).
- **Quoted, not summarised.** Quoted text is copied mechanically from the fetched page. Where a baseline section has no earlier captured text, the record states that no comparison is shown.
- **No commercial code publishers.** Sites such as Municode, American Legal Publishing, eCode360 and enCodePlus are not used.
- **No news or commentary.** Articles and opinion pieces are never cited.
- **No AI models.** Nothing in fetching, building, comparing or sending these records calls a model.

## Checking the records

```bash
pip install pyyaml beautifulsoup4 requests pytest pillow
python scripts/wording_gate.py
python verify_corpus_integrity.py --offline   # default mode; repository files only, no network access (pass --live to re-fetch cited sources)
python scripts/check_field_accuracy.py
python scripts/policy_on.py --source or/clackamas --date 2026-12-28
python -m pytest tests
```

## Reuse and licences

- **Records: CC0 1.0** ([LICENSE-DATA](LICENSE-DATA)). The record files and their YAML metadata, the contact files, `coverage.json`, the timeline metadata (`timeline.jsonl`, `timeline.head.json`, `TIMELINE.md`), and the documentation are dedicated to the public domain, free to reuse with no permission or credit needed. When credit is given, a link to the cited government source is the most useful kind.
- **Code: MIT** ([LICENSE](LICENSE)). MIT covers Swapp Technologies LLC's code and Python test files: `verify_corpus_integrity.py`, `scripts/`, the Python test files in `tests/` (excluding saved county fixtures under `tests/fixtures/clackamas/`), and `.github/workflows/`. It does not cover saved county pages or county text. Keep the copyright notice when copying them.
- **Clackamas County public domain statement.** Source: Clackamas County, Oregon ([https://www.clackamas.us/liability.html](https://www.clackamas.us/liability.html)). Clackamas County's own text is in the public domain by the county's statement:
  > "Information generated by Clackamas County is in the public domain and may be used, reproduced, published, or otherwise transmitted without the County's specific authorization. When such materials are used, Clackamas County should be cited as the source of the material."
- **Not covered by either.** Text quoted from a government document keeps whatever status it has at its source; the dedication covers what Swapp Technologies LLC added (the selection, structure and metadata). Saved county pages and county wording live in `.cache/`, `tests/fixtures/clackamas/`, `sources/or/clackamas/zdo/sections/`, `sources/or/clackamas/zdo/source_captures/`, `sources/or/clackamas/zdo/index.json`, `sources/or/clackamas/zdo/history.json`, `sources/or/clackamas/zdo/proposed.json`, `sources/or/clackamas/zdo/needs_review.json`, and the timeline copies in `sources/or/clackamas/timeline/robots/` and `sources/or/clackamas/timeline/policy/`. Those copies belong to their publisher and are kept only so hashes and fields can be checked. The Enacted name, its mark and the images in `docs/readme/` are not licensed. No Clackamas County seal, logo or image is included in this repository.

## Corrections

If an error appears (a wrong date, a broken source link, a quote that doesn't match its source), open an issue on this repository with the record's path and the source checked. A correction goes through the same checks as every other record.

Enacted can't say whether or how a rule applies to a particular property, project or license. The office listed in that jurisdiction's `authority.yaml` can.

## About

Published by Swapp Technologies LLC (Maryland). These records are prepared for enacted.app. The Oregon pages are not live there yet.

Related repositories: [enacted-state-md](https://github.com/Swapp-Technologies-LLC/enacted-state-md) · [enacted-state-dc](https://github.com/Swapp-Technologies-LLC/enacted-state-dc) · [enacted-state-va](https://github.com/Swapp-Technologies-LLC/enacted-state-va) · [enacted-federal](https://github.com/Swapp-Technologies-LLC/enacted-federal)
