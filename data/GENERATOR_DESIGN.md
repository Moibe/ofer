# Username Generator — Design Notes (Feminine Names)

**Status (2026-08-09): implemented, including invented_syllable.** `ofer/data.py` (loads + merges word banks), `ofer/generator.py` (grammar templates below), and `ofer/invented.py` (procedural portmanteau generator, see below) are real code. Run with `python generate.py -n 20` from the repo root.

**Consumption layer added (2026-08-09): SQLite queue + FastAPI, separate from generate.py.** `generate.py` (txt files under `output/`) stays a scratch/preview tool - nothing it prints is tracked or consumable. The real "generate a pool, hand them out one at a time, mark used" workflow now lives in `ofer/db.py` (`output/ofer.db`, table `usernames`, status `available -> retrieved -> used`) + `api/app.py` (`uvicorn api.app:app --port 8010`): `POST /generar` tops up the pool, `GET /siguiente` reserves one (retrieved), `POST /marcar-usado/{name}` confirms it was actually used, `POST /liberar/{name}` sends a retrieved-but-unused one back to available. Retrieve and confirm are deliberately two separate calls (user's choice) so an unconfirmed retrieval doesn't silently disappear from the pool - `/liberar` recovers it.

**`invented_syllable` is a first-class category, not a separate opt-in mode** — user's explicit call ("lo quiero dentro, mejor que sobre a que falte"). Since it has no measured count in the real corpus (see Section 1: invented words are long-tail by nature), its category-selection weight is hand-set equal to `given_name`'s real measured mass — the single largest real category — so it gets a strong, clearly-felt presence without outweighing every other category combined. `ofer/invented.py` builds 2-4 CV/CVC syllables (soft consonants, occasional doubled vowels/reduplication, occasional stylized trailing letter) chained 2-4 times, tuned by ear against the original examples (aru, laozus, merkuma, ayuma, soopipoopi) — chain length skews toward 2-3 syllables since multiple invented segments can land in one fused username and stack length fast.

Generated 2026-08-09 from two sources of evidence: 12 hand-picked examples the user gave first, and structural + token-frequency analysis of 40,230 real female Chaturbate usernames from the user's own `chaturlist` project (`chaturlist.db`, `modelos` table, `gender='f'`).

Raw data files (same `data/` folder):
- `female_usernames_raw.txt` — all 40,230 real usernames, one per line
- `female_usernames_stats.json` — structural stats over all of them
- `female_username_top_tokens.json` — top 600 tokens by frequency
- `word_banks_chaturlist.json` — top 300 tokens classified into word-bank categories

## 1. Reconciliation with the 12 hand-picked examples

**Confirmed:**
- No-separator ("fused") construction is real and even more dominant than the examples suggested: 46.53% of all real usernames have zero separator, essentially tied with underscore usage (53.47%).
- Underscore as primary separator is real (53.47%), validating a `[seg1]_[seg2]` template.
- Trailing separator rate (10.81% measured) is close to what the examples implied (`peachri_`-style).
- Three-segment structures exist at a plausible rate (7.67% measured vs ~8% implied by `valentinazarateesc`-style examples).
- Length target holds: mean 11.53 / median 11, matching the "6-18 chars clustering around 10" read from the examples.

**Contradicted — flagged to the user, not silently dropped:**
- The dot separator (`aru.rinh`-style) has **0% support** in the real corpus (`pct_with_dot = 0.00`, exact zero across 40,230 usernames). This is a real conflict between the user's curated taste and what real Chaturbate usernames do. Needs a decision: keep as an optional non-default template, or drop it.

**New, not visible in the 12 examples at all:**
- Digits: 21.92% of real usernames contain a digit, 19.13% specifically trailing. None of the 12 examples had digits — this is a new template dimension.
- Two new content categories: `color` (black, red, pink, scarlet, blue, violet...) and, separately, two **sensitive** categories described below.
- `invented_syllable_gen` (portmanteau words like soopipoopi/laozus/merkuma) is neither confirmed nor refuted by this analysis — such words are long-tail/low-frequency by nature and wouldn't surface in a top-300-by-count list even if common in aggregate. Treat as unverified-but-plausible.
- `fandom_suffixes` from the examples has no counterpart in the real top tokens — likely more of a Twitter/Twitch convention than a Chaturbate one.

## 2. Word-bank categories (see `word_banks_chaturlist.json` for full lists)

| Category | Richness |
|---|---|
| `given_name` | Very rich — backbone of the generator |
| `surname` | Rich — mostly Anglo, some Latam |
| `aesthetic_soft_word` | Largest/most concentrated (sweet=376 is the single top token overall) |
| `nature_element` | Rich, has spelling variants (rosee, cristal) |
| `diminutive_nickname` | Moderate |
| `animal_creature` | Shallow (9 tokens) |
| `color` | Shallow (9 tokens), new vs. the examples |
| `physical_descriptor_sfw` | Shallow-moderate |
| `filler_word_or_pronoun` | Small closed set, low priority |
| `abbreviation_or_unclear` | Small closed set, some likely noise (`gh`, `ch`, `tx`) |
| `invented_syllable_gen` | Not measurable from real data — procedural, from examples only |

## 3. Sensitive content — RESOLVED 2026-08-09

The real corpus (naturally, given the source is an adult cam site) contains two categories not present in the 12 curated examples:

- **`explicit_adult_descriptor`** (23 tokens, e.g. sexy=200, hot=178, milf=79, naughty=61, horny=43, boobs=37, pussy=31, slut=23...)
- **`ethnicity_region_descriptor`** (4 tokens: ebony=96, asian=46, pinay=39, indian=23)

**Decision: full explicitness is valid, no filtering, no separate flag.** Both categories are first-class entries in the default weighted word-bank pool, at their natural observed frequency — since tame tokens (given_name, aesthetic_soft_word) are far more frequent in the real data, most generated usernames will still read as tame, but explicit output is equally legitimate, not gated. See `word_banks_chaturlist.json`.

## 4. Grammar templates, with real measured percentages

- Separator: underscore 53.47%, none (fused) 46.53%, dot 0% (see contradiction above)
- Segment count: 1 → 46.53%, 2 → 45.16%, 3 → 7.67%, 4 → 0.57%, 5 → 0.05%
- Digits: any digit 21.92%, trailing digit 19.13%, leading digit 0.28%
- Separator position: trailing 10.81%, leading 2.06%
- Length buckets: ≤5 → 0.31%, 6-8 → 11.49%, 9-11 → 40.43%, 12-14 → 35.21%, 15-18 → 11.4%, 19+ → 1.16%

## 4b. Public-dataset enrichment (2026-08-09) — given_name / surname now much deeper

Added `data/word_banks_public_names.json`, built from legitimate public/government sources (raw downloads kept in `data/raw_sources/` for provenance):

- **`given_name_us_recent`** (500 names): US SSA baby names, female, years 2001-2020 aggregated. Public domain. Top: emma, olivia, isabella, emily, sophia, madison, ava, abigail, mia... Skews Anglo but recent years already include real Hispanic-American popularity (valentina, camila, sofia, ximena etc. show up further down).
- **`given_name_latam`** (77 names): Wikipedia-sourced most-popular female given names across 13 Latin American countries (AR, BO, CL, CO, EC, SV, MX, PA, PY, PE, PR, UY, VE), rank-weighted and cross-country-weighted. Top by cross-country consistency: isabella, emma, mia, victoria, valentina, sofia, maria, camila, catalina, antonella...
- **`given_name_spain`** (22 names): same method, Spain only, kept separate since Spain is Spanish-speaking but not Latin American (lucia, julia, ane, martina, laia, sofia...).
- **`surname_us_census_top`** (1000 surnames): US Census 2010 surname frequency file, public domain. Already heavily Hispanic-inflected by real US demographics — garcia (#6), rodriguez (#9), martinez (#10), hernandez, lopez, gonzalez all rank in the top 15 nationally.
- **`surname_us_census_hispanic_leaning`** (300 surnames): same Census file filtered to surnames where ≥40% of bearers self-identified as Hispanic (`pcthispanic` field) — a deliberately Latino-skewed surname subset, topped by garcia, rodriguez, martinez, hernandez, lopez, gonzalez, perez, sanchez, ramirez, torres...

**Deliberately NOT used**: `philipperemy/name-dataset` (730K names extracted from a mass Facebook data dump) — using a dataset whose provenance is itself an unauthorized Facebook scrape would contradict the reasoning for not scraping Facebook directly. Skipped on principle, not just availability.

## 5. MVP build order

1. Word banks as plain Python lists (from `word_banks_chaturlist.json`, excluding `_UNRESOLVED_*` until decided), weighted by observed count via `random.choices(tokens, weights=counts)`.
2. Segment-count sampler using the measured weights above.
3. Separator sampler: binary `_` vs `""`, skip `.` by default.
4. Digit-suffix overlay: ~19% trailing digit, ~0.3% leading digit.
5. Length-based rejection/retry to keep output near the 9-14 char core (75.6% of real usernames).
6. `invented_syllable_gen` as a separate opt-in "quirky mode" function, not blended into the default weighted pipeline.
7. `explicit_adult_descriptor` / `ethnicity_region_descriptor` banks are included in the default weighted pool alongside the others (resolved — see Section 3).
8. `filler_word_or_pronoun` / `abbreviation_or_unclear` deferred to v2.
