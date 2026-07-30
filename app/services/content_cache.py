from __future__ import annotations

from dataclasses import asdict

from app.core.hasher import SIMHASH_DISTANCE_THRESHOLD, hamming_distance, simhash
from app.schemas import ContentResult


_SIMHASH_BUCKET_BITS = 8
_SIMHASH_BUCKET_COUNT = 8
_SIMHASH_BUCKET_MASK = (1 << _SIMHASH_BUCKET_BITS) - 1


class ContentCache:
    def __init__(self):
        self._cache: dict[str, ContentResult] = {}
        self._count: dict[str, int] = {}
        self._contents: dict[str, str] = {}
        self._simhashes: dict[str, int] = {}
        self._simhash_buckets: dict[tuple[int, int], set[str]] = {}
        self.hits = 0
        self.lookups = 0

    def register_content(self, key: str, normalized: str | None, content: str | None) -> None:
        if key in self._simhashes or not normalized:
            return
        fingerprint = simhash(normalized)
        self._contents[key] = content or ""
        self._simhashes[key] = fingerprint
        for band in range(_SIMHASH_BUCKET_COUNT):
            bucket = (band, (fingerprint >> (band * _SIMHASH_BUCKET_BITS)) & _SIMHASH_BUCKET_MASK)
            self._simhash_buckets.setdefault(bucket, set()).add(key)

    def find_similar_contents(self, key: str, limit: int = 10) -> list[str]:
        return [content for _, content, _ in self.find_similar_evidence(key, limit)]

    def find_similar_evidence(self, key: str, limit: int = 10) -> list[tuple[str, str, int]]:
        fingerprint = self._simhashes.get(key)
        if fingerprint is None:
            return []
        candidates: set[str] = set()
        for band in range(_SIMHASH_BUCKET_COUNT):
            bucket = (band, (fingerprint >> (band * _SIMHASH_BUCKET_BITS)) & _SIMHASH_BUCKET_MASK)
            candidates.update(self._simhash_buckets.get(bucket, ()))
        ranked = sorted(
            (
                (hamming_distance(fingerprint, self._simhashes[candidate]), candidate)
                for candidate in candidates
                if candidate != key
            ),
            key=lambda item: (item[0], item[1]),
        )
        return [
            (candidate, self._contents[candidate], self._count.get(candidate, 0))
            for distance, candidate in ranked
            if distance <= SIMHASH_DISTANCE_THRESHOLD
        ][:limit]

    def similar_content_count(self, key: str) -> int:
        return sum(count for _, _, count in self.find_similar_evidence(key, limit=len(self._simhashes)))

    def get(self, key: str) -> ContentResult | None:
        self.lookups += 1
        value = self._cache.get(key)
        if value is not None:
            self.hits += 1
        return value

    def put(self, key: str, result: ContentResult) -> None:
        self._cache[key] = result

    def peek(self, key: str) -> ContentResult | None:
        """读取结果但不影响缓存命中统计。"""
        return self._cache.get(key)

    def export(self) -> dict[str, dict]:
        return {key: asdict(result) for key, result in self._cache.items()}

    def restore(self, values: dict[str, dict]) -> None:
        self._cache.update({key: ContentResult(**value) for key, value in values.items()})

    def increment(self, key: str) -> int:
        self._count[key] = self._count.get(key, 0) + 1
        return self._count[key]

    def count(self, key: str) -> int:
        return self._count.get(key, 0)

    def stats(self) -> dict:
        return {
            "lookups": self.lookups,
            "hits": self.hits,
            "unique_contents": len(self._cache),
            "llm_results": sum(result.sms_method.startswith("llm") for result in self._cache.values()),
            "llm_fallback_results": sum(result.sms_method == "llm_fallback" for result in self._cache.values()),
            "hit_ratio": round(self.hits / self.lookups, 4) if self.lookups else 0.0,
        }
