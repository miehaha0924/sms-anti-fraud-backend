from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit, urlunsplit


_URL_TOKEN = re.compile(
    r"(?:(?:https?|hxxps?)\s*(?::|：|\[:\])\s*(?://|\\\\|/\\|\\/)|www\.)[^\s<>\u3000]+",
    re.I,
)
_BARE_DOMAIN = re.compile(
    r"(?<![@\w])(?:[a-z0-9\u4e00-\u9fff-]+(?:\.|\[\.\]))+(?:[a-z\u4e00-\u9fff]{2,63}|xn--[a-z0-9-]+)"
    r"(?:/[\w./?%&=+#-]*)?",
    re.I,
)
_TRAILING_PUNCTUATION = ".,，。;；:：!！?？'\"）)]】}>"
_PERCENT_ESCAPE = re.compile(r"%[0-9a-f]{2}", re.I)


@dataclass(slots=True)
class URLAnalysis:
    raw: str
    normalized: str
    host: str | None
    variants: list[str] = field(default_factory=list)
    is_obfuscated: bool = False
    obfuscation_type: str | None = None


def _unique(values: list[str | None]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _number(value: str) -> tuple[int, str] | None:
    lowered = value.lower()
    try:
        if lowered.startswith("0x"):
            return int(lowered[2:], 16), "hex"
        if len(lowered) > 1 and lowered.startswith("0"):
            return int(lowered[1:] or "0", 8), "octal"
        return int(lowered, 10), "decimal"
    except ValueError:
        return None


def _canonical_ipv4(host: str) -> tuple[str, str | None]:
    """支持浏览器历史上接受的 inet_aton 数字 IPv4 写法。"""
    parts = host.split(".")
    if not 1 <= len(parts) <= 4:
        return host, None
    parsed = [_number(part) for part in parts]
    if any(item is None for item in parsed):
        return host, None
    numbers = [item[0] for item in parsed if item is not None]
    radices = [item[1] for item in parsed if item is not None]
    if any(number < 0 for number in numbers):
        return host, None

    if len(numbers) == 1:
        if numbers[0] > 0xFFFFFFFF:
            return host, None
        value = numbers[0]
    elif len(numbers) == 2:
        if numbers[0] > 0xFF or numbers[1] > 0xFFFFFF:
            return host, None
        value = (numbers[0] << 24) | numbers[1]
    elif len(numbers) == 3:
        if numbers[0] > 0xFF or numbers[1] > 0xFF or numbers[2] > 0xFFFF:
            return host, None
        value = (numbers[0] << 24) | (numbers[1] << 16) | numbers[2]
    else:
        if any(number > 0xFF for number in numbers):
            return host, None
        value = (numbers[0] << 24) | (numbers[1] << 16) | (numbers[2] << 8) | numbers[3]

    canonical = str(ipaddress.IPv4Address(value))
    if len(numbers) == 4 and radices == ["decimal"] * 4 and canonical == host:
        return canonical, None
    if len(numbers) == 1:
        return canonical, f"ipv4_{radices[0]}_integer"
    if len(numbers) < 4:
        return canonical, "ipv4_short_form"
    if len(set(radices)) > 1:
        return canonical, "ipv4_mixed_radix"
    return canonical, f"ipv4_{radices[0]}"


def _canonical_host(host: str, types: list[str]) -> str:
    decoded = unquote(host)
    if decoded != host:
        types.append("percent_encoded_host")
    host = decoded.rstrip(".").lower()
    canonical_ip, ip_type = _canonical_ipv4(host)
    if ip_type:
        types.append(ip_type)
        return canonical_ip
    if any(ord(char) > 127 for char in host):
        types.append("unicode_domain")
        try:
            return host.encode("idna").decode("ascii")
        except UnicodeError:
            return host
    if any(label.startswith("xn--") for label in host.split(".")):
        types.append("punycode_domain")
    return host


def analyze_url_or_domain(value: str, *, is_url: bool | None = None) -> URLAnalysis:
    raw = value.strip().rstrip(_TRAILING_PUNCTUATION)
    working = unicodedata.normalize("NFKC", raw)
    types: list[str] = []
    if working != raw:
        types.append("fullwidth_characters")

    scheme_match = re.match(r"(?P<scheme>https?|hxxps?)", working, re.I)
    if scheme_match:
        raw_scheme = scheme_match.group("scheme")
        lowered_scheme = raw_scheme.lower()
        if raw_scheme not in {"http", "https", "hxxp", "hxxps"}:
            types.append("mixed_case_scheme")
        if lowered_scheme in {"hxxp", "hxxps"}:
            types.append("hxxp_scheme")
            replacement = "https" if lowered_scheme == "hxxps" else "http"
            working = replacement + working[len(raw_scheme):]

    if "[:]" in working:
        types.append("bracketed_colon")
        working = working.replace("[:]", ":")
    if "[.]" in working:
        types.append("bracketed_dot")
        working = working.replace("[.]", ".")
    if "\\" in working:
        types.append("backslash_separator")
        working = working.replace("\\", "/")

    inferred_url = is_url if is_url is not None else bool(re.match(r"(?:https?|hxxps?)|www\.", raw, re.I))
    parse_value = working
    if parse_value.lower().startswith("www."):
        parse_value = f"http://{parse_value}"
    elif not re.match(r"https?://", parse_value, re.I):
        parse_value = f"http://{parse_value}"

    authority = parse_value.split("//", 1)[1].split("/", 1)[0] if "//" in parse_value else ""
    if _PERCENT_ESCAPE.search(authority):
        types.append("percent_encoded_host")
        parse_value = parse_value.replace(authority, unquote(authority), 1)
    if "@" in authority:
        types.append("userinfo_host")

    try:
        parsed = urlsplit(parse_value)
    except ValueError:
        types.append("malformed_url")
        types = _unique(types)
        return URLAnalysis(
            raw=raw,
            normalized=working.lower(),
            host=None,
            variants=_unique([raw, working, working.lower()]),
            is_obfuscated=True,
            obfuscation_type=",".join(types),
        )
    raw_host = parsed.hostname
    host = _canonical_host(raw_host, types) if raw_host else None
    port = None
    try:
        port = parsed.port
    except ValueError:
        pass

    if host:
        userinfo = ""
        if parsed.username is not None:
            userinfo = parsed.username
            if parsed.password is not None:
                userinfo += f":{parsed.password}"
            userinfo += "@"
        netloc = f"{userinfo}{host}{f':{port}' if port is not None else ''}"
        normalized_url = urlunsplit((parsed.scheme.lower(), netloc, parsed.path, parsed.query, parsed.fragment))
    else:
        normalized_url = working.lower()

    normalized = normalized_url if inferred_url else (host or working.lower())
    variants = _unique([raw, working, normalized, raw_host.lower() if raw_host else None, host])
    types = _unique(types)
    return URLAnalysis(
        raw=raw,
        normalized=normalized,
        host=host,
        variants=variants,
        is_obfuscated=bool(types),
        obfuscation_type=",".join(types) or None,
    )


def find_url_or_domains(content: str | None) -> list[URLAnalysis]:
    if not content:
        return []
    scan_content = unicodedata.normalize("NFKC", content)
    candidates: list[tuple[int, int, str, bool]] = []
    url_spans: list[tuple[int, int]] = []
    for match in _URL_TOKEN.finditer(scan_content):
        normalized_value = match.group().rstrip(_TRAILING_PUNCTUATION)
        value = content[match.start():match.start() + len(normalized_value)]
        end = match.start() + len(value)
        candidates.append((match.start(), end, value, True))
        url_spans.append((match.start(), end))
    for match in _BARE_DOMAIN.finditer(scan_content):
        if any(match.start() >= start and match.end() <= end for start, end in url_spans):
            continue
        normalized_value = match.group().rstrip(_TRAILING_PUNCTUATION)
        value = content[match.start():match.start() + len(normalized_value)]
        candidates.append((match.start(), match.start() + len(value), value, False))
    candidates.sort(key=lambda item: item[0])
    return [analyze_url_or_domain(value, is_url=is_url) for _, _, value, is_url in candidates]
