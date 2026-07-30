from __future__ import annotations

import csv
import logging
import os
import pickle
import re
from array import array
from bisect import bisect_left
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_CANDIDATES = (
    _REPO_ROOT / "data" / "reference" / "callee_belonging.csv",
    _REPO_ROOT / "docs" / "callee_belonging.csv",
)
_CACHE_PATH = _REPO_ROOT / ".tmp" / "geo_table.pkl"

_SERVICE_EXACT = frozenset({
    "10086", "10010", "10000", "10001", "10016", "10050", "10086",
    "95588", "95533", "95555", "95566", "95559", "95528", "95599",
    "12306", "12315", "12345", "12329", "12110",
})
_MVNO_MARKERS = ("虚拟运营商", "虚拟", "mvno")


@dataclass(frozen=True, slots=True)
class GeoInfo:
    province: str | None
    city: str | None
    carrier: str | None
    area_code: str | None
    number_type: str  # mobile | sms_port | service | landline | intl | unknown
    is_mvno: bool
    resolved: bool


@dataclass(frozen=True, slots=True)
class _Region:
    province: str
    city: str
    carrier: str
    area_code: str


def normalize_number(number: str | None) -> str | None:
    if not number:
        return None
    text = str(number).strip()
    if not text:
        return None
    text = re.sub(r"[\s\-\(\)（）]", "", text)
    if text.startswith("+86"):
        text = text[3:]
    elif text.startswith("0086"):
        text = text[4:]
    elif text.startswith("86") and len(text) == 13 and text[2] == "1":
        text = text[2:]
    return text or None


def _is_mvno(carrier: str | None) -> bool:
    if not carrier:
        return False
    lower = carrier.lower()
    return any(marker in carrier or marker in lower for marker in _MVNO_MARKERS)


def _classify(normalized: str) -> str:
    if not normalized.isdigit():
        return "unknown"
    if normalized.startswith("00") and len(normalized) > 4:
        return "intl"
    if normalized.startswith("106"):
        return "sms_port"
    if normalized in _SERVICE_EXACT or normalized.startswith(("95", "96", "400", "800")):
        return "service"
    if len(normalized) == 11 and normalized[0] == "1" and normalized[1] in "3456789":
        return "mobile"
    if normalized.startswith("0") and 10 <= len(normalized) <= 12:
        return "landline"
    if normalized.startswith(("95", "96", "400", "800")):
        return "service"
    return "unknown"


class GeoResolver:
    """Lazy-loaded 7-digit mobile prefix / area-code lookup."""

    def __init__(self, path: str | Path | None = None, *, enable_cache: bool = True):
        self._path = Path(path) if path else self._discover_path()
        self._enable_cache = enable_cache
        self._loaded = False
        self.available = False
        self._prefixes = array("i")
        self._region_ids = array("H")
        self._regions: list[_Region] = []
        self._area_index: dict[str, int] = {}

    @staticmethod
    def _discover_path() -> Path | None:
        env = os.getenv("CALLEE_BELONGING_PATH")
        if env:
            return Path(env)
        for candidate in _DEFAULT_CANDIDATES:
            if candidate.is_file():
                return candidate
        return None

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if self._path is None or not self._path.is_file():
            if not getattr(self, "_warned_once", False):
                logger.warning("归属地表不可用: path=%s", self._path)
                self._warned_once = True
            self.available = False
            return
        try:
            if self._enable_cache and self._load_pickle_cache():
                self.available = True
                return
            self._load_csv(self._path)
            if self._enable_cache:
                self._save_pickle_cache()
            self.available = bool(self._prefixes)
        except Exception:  # noqa: BLE001 — degrade gracefully
            logger.exception("加载归属地表失败: %s", self._path)
            self.available = False
            self._prefixes = array("i")
            self._region_ids = array("H")
            self._regions = []
            self._area_index = {}

    def _cache_key(self) -> tuple[str, float, int]:
        assert self._path is not None
        stat = self._path.stat()
        return (str(self._path.resolve()), stat.st_mtime, stat.st_size)

    def _load_pickle_cache(self) -> bool:
        if not _CACHE_PATH.is_file() or self._path is None:
            return False
        try:
            payload = pickle.loads(_CACHE_PATH.read_bytes())
            if payload.get("key") != self._cache_key():
                return False
            self._prefixes = payload["prefixes"]
            self._region_ids = payload["region_ids"]
            self._regions = payload["regions"]
            self._area_index = payload["area_index"]
            return True
        except Exception:  # noqa: BLE001
            return False

    def _save_pickle_cache(self) -> None:
        if self._path is None:
            return
        try:
            _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "key": self._cache_key(),
                "prefixes": self._prefixes,
                "region_ids": self._region_ids,
                "regions": self._regions,
                "area_index": self._area_index,
            }
            _CACHE_PATH.write_bytes(pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL))
        except Exception:  # noqa: BLE001
            logger.warning("写入归属地缓存失败: %s", _CACHE_PATH, exc_info=True)

    def _load_csv(self, path: Path) -> None:
        region_key_to_id: dict[tuple[str, str, str, str], int] = {}
        rows: list[tuple[int, int]] = []
        area_index: dict[str, int] = {}
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                prefix_raw = (row.get("号段") or "").strip()
                if not prefix_raw.isdigit():
                    continue
                prefix = int(prefix_raw)
                province = (row.get("省份") or "").strip()
                city = (row.get("城市") or "").strip()
                carrier = (row.get("运营商") or "").strip()
                area_code = (row.get("区号") or "").strip()
                if area_code.startswith("00") and len(area_code) > 3:
                    # 个别脏区号如 00479，保留原值但索引时也挂无导零形式
                    pass
                key = (province, city, carrier, area_code)
                region_id = region_key_to_id.get(key)
                if region_id is None:
                    region_id = len(self._regions)
                    region_key_to_id[key] = region_id
                    self._regions.append(_Region(province, city, carrier, area_code))
                rows.append((prefix, region_id))
                if area_code and area_code not in area_index:
                    area_index[area_code] = region_id
                stripped = area_code.lstrip("0")
                if stripped and stripped != area_code and stripped not in area_index:
                    area_index[stripped] = region_id
        rows.sort(key=lambda item: item[0])
        self._prefixes = array("i", (prefix for prefix, _ in rows))
        self._region_ids = array("H", (region_id for _, region_id in rows))
        self._area_index = area_index

    def _lookup_prefix(self, prefix: int) -> _Region | None:
        self._ensure_loaded()
        if not self._prefixes:
            return None
        index = bisect_left(self._prefixes, prefix)
        if index >= len(self._prefixes) or self._prefixes[index] != prefix:
            return None
        return self._regions[self._region_ids[index]]

    def resolve_area_code(self, area_code: str | None) -> GeoInfo | None:
        if not area_code:
            return None
        self._ensure_loaded()
        if not self.available:
            return GeoInfo(None, None, None, area_code, "landline", False, False)
        code = area_code.strip()
        region_id = self._area_index.get(code)
        if region_id is None and code.startswith("0"):
            region_id = self._area_index.get(code.lstrip("0"))
        if region_id is None and not code.startswith("0"):
            region_id = self._area_index.get("0" + code)
        if region_id is None:
            return GeoInfo(None, None, None, code, "landline", False, False)
        region = self._regions[region_id]
        return GeoInfo(
            region.province or None,
            region.city or None,
            region.carrier or None,
            region.area_code or code,
            "landline",
            _is_mvno(region.carrier),
            bool(region.province and region.city),
        )

    def _resolve_landline(self, normalized: str) -> GeoInfo:
        # 最长匹配：4 位区号优先于 3 位
        for length in (4, 3):
            if len(normalized) > length:
                info = self.resolve_area_code(normalized[:length])
                if info and info.resolved:
                    return info
        return GeoInfo(None, None, None, None, "landline", False, False)

    @lru_cache(maxsize=65536)
    def _resolve_cached(self, normalized: str) -> GeoInfo:
        number_type = _classify(normalized)
        if number_type == "mobile":
            self._ensure_loaded()
            region = self._lookup_prefix(int(normalized[:7])) if self.available else None
            if region is None:
                return GeoInfo(None, None, None, None, "mobile", False, False)
            return GeoInfo(
                region.province or None,
                region.city or None,
                region.carrier or None,
                region.area_code or None,
                "mobile",
                _is_mvno(region.carrier),
                bool(region.province and region.city),
            )
        if number_type == "landline":
            return self._resolve_landline(normalized)
        return GeoInfo(None, None, None, None, number_type, False, False)

    def resolve(self, number: str | None) -> GeoInfo | None:
        normalized = normalize_number(number)
        if normalized is None:
            return None
        return self._resolve_cached(normalized)


def empty_geo_resolver() -> GeoResolver:
    """Unavailable resolver for tests / ablation."""
    resolver = GeoResolver(path=None, enable_cache=False)
    resolver._loaded = True
    resolver.available = False
    return resolver
