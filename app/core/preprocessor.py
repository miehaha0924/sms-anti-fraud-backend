from __future__ import annotations

import re
import unicodedata


_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF]")
_HAN_SPACES = re.compile(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])")
_WHITESPACE = re.compile(r"\s+")


def normalize_text(content: str | None) -> str | None:
    if content is None:
        return None
    text = unicodedata.normalize("NFKC", content)
    text = _ZERO_WIDTH.sub("", text)
    text = _EMOJI.sub("", text)
    while _HAN_SPACES.search(text):
        text = _HAN_SPACES.sub("", text)
    return _WHITESPACE.sub(" ", text).strip().lower()

