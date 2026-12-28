# Legal Provenance & Ingestion Specifications: Oregon Corpus

**Repository:** `enacted-state-or`  
**Parent Entity:** Swapp Technologies LLC (Organized in Maryland)  
**Corpus Scope:** Primary Government Records of Oregon Land-Use & Zoning Law  

---

## 1. The Hard Generation Rule (Record Integrity)

No legislative record file exists in this repository without a primary government source document fetched at generation time (HTTP 200), checked by cryptographic hash and recorded timestamp. Quoted statutory text is mechanically extracted from the fetched document, never drafted from memory.

### Required Record Metadata Fields
Every legislative record file in `<jurisdiction>/ordinances/` carries structured YAML frontmatter:
* `primary_source_url`: The canonical government legislative page URL.
* `source_sha256`: Cryptographic SHA-256 hash of the exact payload fetched at generation time.
* `source_fetched_at`: Actual wall-clock ISO 8601 UTC timestamp of the retrieval that produced `source_sha256`.
* `action_status`: Legislative status (`Adopted`, `Proposed`, `Enacted`, `Introduced`, `Worksession`, `Withdrawn`, `Vetoed`). Unknown dates are omitted, never null.
* `source_credit`: Attribution to the government source as requested by its site policy.
* `official_text_note`: Verbatim note from the county stating which copy is the final authority.

---

## 2. Authoritative Primary Sourcing & Hard Aggregator Blocklist

All corpus records are ingested exclusively from official government portals:
* **Clackamas County:** Official county web portal `www.clackamas.us` only (Zoning and Development Ordinance index, section pages, proposed amendments, planning contact page, `robots.txt`, and liability/public-domain policy page).

### Policy and Robots Timeline
Before reading any legislative page, `scripts/source_timeline.py` checks `robots.txt` and the county's policy page, appends a hash-chained row to `sources/or/clackamas/timeline/timeline.jsonl`, updates `sources/or/clackamas/timeline/timeline.head.json` (row count and SHA-256 of the newest row), regenerates `TIMELINE.md`, and enforces `sources/or/clackamas/approved_terms.yaml`. If either hash differs, `accepted_by` is null on a later run, or a source is unreachable, refused, or redirected off `www.clackamas.us`, the run exits with code 3 before reading any other page.

### Offline Verification Default
`verify_corpus_integrity.py` runs in `--offline` mode by default using only files committed in this repository, making zero network requests and never reading a private capture folder. Live HTTP liveness checks and raw source re-downloads require the explicit `--live` flag, which no automatic workflow uses. In `--offline` mode, checks that cannot run offline are printed by name as `not run offline`, never reported as having run and succeeded.

### Hard Blocklist
Third-party code aggregators and commercial publishers are strictly prohibited from serving as sources:
* `municode.com` (CivicPlus / Municode)
* `amlegal.com` (American Legal Publishing)
* `ecode360.com` (General Code)
* `encodeplus.com` (enCodePlus)

---

## 3. SOURCING_BLOCKED.md Invariant

A jurisdiction whose code lives exclusively on blocklisted third-party aggregators is recorded as `SOURCING_BLOCKED.md` (documenting the portals checked, timestamps, and municipal contacts) and left empty of legislative markdown files.

---

## 4. Licences & Saved County Text

* **Code & Python test files (MIT, [LICENSE](LICENSE)):** `verify_corpus_integrity.py`, `scripts/`, the Python test files in `tests/` (excluding saved county fixtures under `tests/fixtures/clackamas/`), and `.github/workflows/`.
* **Records & metadata (CC0 1.0, [LICENSE-DATA](LICENSE-DATA)):** Swapp Technologies LLC's selection, structure, and metadata in `<jurisdiction>/ordinances/*.md`, `<jurisdiction>/authority.yaml`, `coverage.json`, `sources/or/clackamas/timeline/timeline.jsonl`, `timeline.head.json`, `TIMELINE.md`, `README.md`, and `PROVENANCE.md`.
* **Saved county pages and county wording (not covered by MIT or CC0 1.0):**
  * `.cache/` (saved contact page HTML for hash checks)
  * `tests/fixtures/clackamas/` (sanitized county HTML and `robots.txt` test fixtures)
  * `sources/or/clackamas/zdo/sections/` (baseline section text files)
  * `sources/or/clackamas/zdo/source_captures/` (plain-text source captures for offline field checks)
  * `sources/or/clackamas/zdo/index.json`, `sources/or/clackamas/zdo/history.json`, `sources/or/clackamas/zdo/proposed.json`, and `sources/or/clackamas/zdo/needs_review.json` (JSON files holding county wording)
  * `sources/or/clackamas/timeline/robots/` and `sources/or/clackamas/timeline/policy/` (dated timeline copies)
* **Not licensed:** The Enacted name, mark, and images in `docs/readme/`. No Clackamas County seal, logo, or image is included in this repository.
