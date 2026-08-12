"""Username generation grammar - templates measured from 40,230 real usernames.

See data/GENERATOR_DESIGN.md for how these percentages were measured.
"""

import random
import string

from .data import WordBanks
from .invented import generate_invented

SEGMENT_COUNT_WEIGHTS = [(1, 46.53), (2, 45.16), (3, 7.67), (4, 0.57), (5, 0.05)]
SEPARATOR_WEIGHTS = [("_", 53.47), ("", 46.53)]
ENDING_WEIGHTS = [("digit", 19.13), ("separator", 10.81), ("plain", 70.06)]
STARTING_WEIGHTS = [("separator", 2.06), ("digit", 0.28), ("plain", 97.66)]

MIN_LEN, MAX_LEN = 3, 22
MAX_ATTEMPTS = 15


def _weighted_pick(options: list[tuple], rng: random.Random):
    values = [v for v, _ in options]
    weights = [w for _, w in options]
    return rng.choices(values, weights=weights, k=1)[0]


def _random_digits(rng: random.Random) -> str:
    """Mostly 1-2 trailing digits, matching the length profile of real trailing-digit usernames."""
    length = _weighted_pick([(1, 60), (2, 40)], rng)
    if length == 1:
        return rng.choice(string.digits)
    return f"{rng.randint(0, 99):02d}"


class UsernameGenerator:
    def __init__(self, seed: int | None = None):
        self.banks = WordBanks()
        self.rng = random.Random(seed)

    def _build_base(self) -> str:
        segment_count = _weighted_pick(SEGMENT_COUNT_WEIGHTS, self.rng)
        separator = _weighted_pick(SEPARATOR_WEIGHTS, self.rng)
        segments = []
        for _ in range(segment_count):
            category = self.banks.pick_category(self.rng)
            if category == "invented_syllable":
                segments.append(generate_invented(self.rng))
            else:
                segments.append(self.banks.pick_token(category, self.rng))
        return separator.join(segments)

    def generate_one(self) -> str:
        name = ""
        for _ in range(MAX_ATTEMPTS):
            name = self._build_base()

            start = _weighted_pick(STARTING_WEIGHTS, self.rng)
            if start == "separator":
                name = "_" + name
            elif start == "digit":
                name = self.rng.choice(string.digits) + name

            end = _weighted_pick(ENDING_WEIGHTS, self.rng)
            if end == "separator":
                name = name + "_"
            elif end == "digit":
                name = name + _random_digits(self.rng)

            if MIN_LEN <= len(name) <= MAX_LEN:
                return name
        return name  # last attempt, even if outside the ideal length range

    def generate_many(self, n: int, unique: bool = True, exclude: set[str] | None = None) -> list[str]:
        """exclude: names to treat as already-used (e.g. everything from past runs),
        so they're skipped just like an in-batch duplicate would be."""
        results: list[str] = []
        seen: set[str] = set(exclude) if exclude else set()
        attempts = 0
        while len(results) < n and attempts < n * 20:
            attempts += 1
            name = self.generate_one()
            if unique and name in seen:
                continue
            seen.add(name)
            results.append(name)
        return results
