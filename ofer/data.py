"""Loads and merges the word-bank data files into weighted token pools."""

import json
import re
import unicodedata
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _slug(token: str) -> str:
    """Lowercase, strip accents/punctuation - matches real username token style."""
    nfkd = unicodedata.normalize("NFKD", token)
    ascii_token = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"[^a-z]", "", ascii_token.lower())


def _scale_to_100(entries: list[dict]) -> dict[str, float]:
    """entries: [{"token": ..., "count" or "score": ...}, ...] -> {slug: weight in [0,100]}.

    Each source list is scaled independently against its own max so that
    combining sources with very different absolute magnitudes (Chaturbate
    counts in the hundreds vs. SSA counts in the thousands) doesn't let one
    source silently dominate the merged pool.
    """
    if not entries:
        return {}
    key = "count" if "count" in entries[0] else "score"
    max_val = max(e[key] for e in entries) or 1
    weights: dict[str, float] = {}
    for e in entries:
        slug = _slug(e["token"])
        if not slug:
            continue
        weights[slug] = weights.get(slug, 0) + (e[key] / max_val) * 100
    return weights


def _merge(*weight_dicts: dict[str, float]) -> dict[str, float]:
    merged: dict[str, float] = {}
    for wd in weight_dicts:
        for token, weight in wd.items():
            merged[token] = merged.get(token, 0) + weight
    return merged


class WordBanks:
    """Weighted token pools per category, ready for random.choices()."""

    def __init__(self, data_dir: Path = DATA_DIR):
        chaturlist = json.loads((data_dir / "word_banks_chaturlist.json").read_text(encoding="utf-8"))
        public = json.loads((data_dir / "word_banks_public_names.json").read_text(encoding="utf-8"))

        chaturlist_categories = chaturlist["categories"]

        # How often each category actually shows up in real usernames (measured
        # from the Chaturbate corpus) - drives which category a segment draws
        # from. Kept separate from pool *richness* below, which is enriched
        # with public datasets for given_name/surname without changing how
        # often those categories get picked.
        self.category_mass = {
            cat: sum(p["count"] for p in pairs) for cat, pairs in chaturlist_categories.items()
        }

        given_name = _merge(
            _scale_to_100(chaturlist_categories["given_name"]),
            _scale_to_100(public["given_name_us_recent"]),
            _scale_to_100(public["given_name_latam"]),
            _scale_to_100(public["given_name_spain"]),
        )
        surname = _merge(
            _scale_to_100(chaturlist_categories["surname"]),
            _scale_to_100(public["surname_us_census_top"]),
            _scale_to_100(public["surname_us_census_hispanic_leaning"]),
        )

        self.pools: dict[str, dict[str, float]] = {"given_name": given_name, "surname": surname}
        for cat, pairs in chaturlist_categories.items():
            if cat in ("given_name", "surname"):
                continue
            self.pools[cat] = _scale_to_100(pairs)

        # "invented_syllable" (see invented.py) is procedural, not a measured
        # pool - it has no real-corpus count to derive a category weight from
        # (see the class docstring... i.e. GENERATOR_DESIGN.md section 1).
        # Set its mass equal to the single largest real category (given_name)
        # so it gets a strong, clearly-felt presence - the user explicitly
        # wants it well represented ("mejor que sobre a que falte") - without
        # swamping every other category combined.
        self.category_mass["invented_syllable"] = self.category_mass["given_name"]

        self.categories = list(self.pools.keys()) + ["invented_syllable"]

    def pick_category(self, rng) -> str:
        weights = [self.category_mass.get(c, 1) for c in self.categories]
        return rng.choices(self.categories, weights=weights, k=1)[0]

    def pick_token(self, category: str, rng) -> str:
        pool = self.pools[category]
        return rng.choices(list(pool.keys()), weights=list(pool.values()), k=1)[0]
