from __future__ import annotations

import hashlib
import re


SIMHASH_DISTANCE_THRESHOLD = 5


def content_hash(normalized_text: str | None) -> str:
    return hashlib.md5((normalized_text or "").encode("utf-8")).hexdigest()


def simhash(text: str | None) -> int:
    tokens = re.findall(r"[\u4e00-\u9fff]{1,2}|[a-z0-9]+", text or "")
    vector = [0] * 64
    for token in tokens:
        value = int.from_bytes(hashlib.blake2b(token.encode(), digest_size=8).digest(), "big")
        for bit in range(64):
            vector[bit] += 1 if value & (1 << bit) else -1
    return sum(1 << bit for bit, weight in enumerate(vector) if weight >= 0)


def hamming_distance(left: int, right: int) -> int:
    return (left ^ right).bit_count()
