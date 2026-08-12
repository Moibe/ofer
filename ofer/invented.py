"""Procedural 'invented syllable' generator - portmanteau-style names like
soopipoopi / laozus / merkuma / aru / rinh / ayuma from the user's original
12 hand-picked examples.

Not grounded in the real Chaturbate corpus: invented one-off words are too
long-tail to show up in a top-300 frequency list even if the *behavior* of
using one is common (see data/GENERATOR_DESIGN.md, section 1). So instead of
a weighted-frequency pool like the other categories, this is a hand-tuned
phonotactic model derived from the sound pattern of the original examples.
"""

import random

_ONSETS = list("mnrslkptdyzbfvhgj")
_VOWELS = list("aeiou")
_CODAS = list("nrszm")  # soft consonants only, kept short on purpose


def _syllable(rng: random.Random) -> str:
    vowel = rng.choice(_VOWELS)
    if rng.random() < 0.25:
        vowel *= 2  # reduplicated vowel, e.g. the "oo" in soopipoopi
    syllable = rng.choice(_ONSETS) + vowel
    if rng.random() < 0.3:
        syllable += rng.choice(_CODAS)
    return syllable


def generate_invented(rng: random.Random) -> str:
    # Skewed toward 2-3 syllables (matches aru/laozus/merkuma/ayuma); 4 is the
    # rarer, more elaborate case (soopipoopi). Kept modest so that when
    # multiple invented segments land in the same fused (no-separator)
    # username, the result doesn't balloon into unreadable syllable soup.
    chain_length = rng.choices([2, 3, 4], weights=[55, 35, 10], k=1)[0]
    syllables: list[str] = []
    for i in range(chain_length):
        if i > 0 and rng.random() < 0.25:
            # echo the previous syllable's vowel with a new onset, for a
            # "soopipoopi"-style reduplicated/rhyming feel
            syllables.append(rng.choice(_ONSETS) + syllables[-1][1:])
        else:
            syllables.append(_syllable(rng))
    word = "".join(syllables)
    if rng.random() < 0.15:
        word += rng.choice("hxz")  # stylized silent trailing letter, e.g. the "h" in rinh
    return word
