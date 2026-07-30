from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.url_analyzer import find_url_or_domains


_PHONE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")


@dataclass(slots=True)
class ExtractedEntities:
    phones: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    url_or_domain: str | None = None
    url_or_domain_normalized: str | None = None
    url_or_domain_host: str | None = None
    url_or_domain_variants: list[str] = field(default_factory=list)
    url_is_obfuscated: bool = False
    url_obfuscation_type: str | None = None


def extract_entities(content: str | None) -> ExtractedEntities:
    if not content:
        return ExtractedEntities()
    analyzed = find_url_or_domains(content)
    primary = analyzed[0] if analyzed else None
    urls = [item.raw for item in analyzed]
    domains = [item.host for item in analyzed if item.host]
    phones = [re.sub(r"\D", "", value)[-11:] for value in _PHONE.findall(content)]
    return ExtractedEntities(
        phones=list(dict.fromkeys(phones)),
        urls=list(dict.fromkeys(urls)),
        domains=list(dict.fromkeys(domains)),
        url_or_domain=primary.raw if primary else None,
        url_or_domain_normalized=primary.normalized if primary else None,
        url_or_domain_host=primary.host if primary else None,
        url_or_domain_variants=primary.variants if primary else [],
        url_is_obfuscated=primary.is_obfuscated if primary else False,
        url_obfuscation_type=primary.obfuscation_type if primary else None,
    )
