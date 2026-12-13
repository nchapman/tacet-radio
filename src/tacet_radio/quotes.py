"""Compare contiguous evidence without modifying excerpts or model output."""
import re
import unicodedata
from collections.abc import Iterable

from .intake import Row

TYPOGRAPHY = str.maketrans({'‘': "'", '’': "'", '“': '"', '”': '"',
                            '‐': '-', '‑': '-', '‒': '-', '–': '-', '—': '-'})
LINK = re.compile(r'\[([^\[\]\n]+)\]\((?:[^\s()]|\([^\s()]*\))+\)')


def normalize(text: str) -> str:
    text = unicodedata.normalize('NFC', text)
    return ' '.join(text.translate(TYPOGRAPHY).split())


def needs_boundary(char: str) -> bool:
    # Do not require spaces around excerpts from scripts without word separators.
    return char.isalnum() and not unicodedata.name(char, '').startswith(
        ('CJK ', 'HIRAGANA ', 'KATAKANA ', 'THAI ', 'LAO ', 'KHMER ', 'MYANMAR '))


def match_quote(quote: str, sources: list[Row], indices: Iterable[int]) -> int | None:
    # Only elide destinations in the source. A model-supplied link must itself be supported.
    text = normalize(quote)
    label, links = LINK.subn(r'\1', text)
    if len(label.strip()) < 5:
        return None
    pattern = re.compile((r'(?<!\w)' if needs_boundary(text[0]) else '') + re.escape(text)
                         + (r'(?!\w)' if needs_boundary(text[-1]) else ''))
    fallback = None
    for i in indices:
        source = sources[i]['text']
        visible = source if links else LINK.sub(r'\1', source)
        if pattern.search(normalize(visible)):
            if quote in source:
                return i
            if fallback is None:
                fallback = i
    return fallback
