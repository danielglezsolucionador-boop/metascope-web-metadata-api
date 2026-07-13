from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import os
import re
import socket
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup, Tag
from fastapi import FastAPI, Header, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse


SERVICE_NAME = "MetaScope Web Metadata API"
VERSION = "1.0.0"
MAX_REDIRECTS = 5
MAX_HTML_BYTES = 750 * 1024
TOTAL_TIMEOUT_SECONDS = 10.0
MAX_JSON_LD_BLOCKS = 20
MAX_JSON_LD_BLOCK_CHARS = 4000
USER_AGENT = "MetaScopeWebMetadata/1.0 (+https://rapidapi.com/metascope)"

ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_PORTS = frozenset({80, 443})
REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})
TRACKED_HEADER_NAMES = (
    "content-type",
    "content-language",
    "content-length",
    "cache-control",
    "etag",
    "last-modified",
    "server",
    "x-robots-tag",
    "strict-transport-security",
    "vary",
)
BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
    }
)
BLOCKED_HOSTNAME_SUFFIXES = (".local", ".internal", ".localhost")
CLOUD_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.169.253"),
        ipaddress.ip_address("100.100.100.200"),
    }
)
OG_REQUIRED_FIELDS = ("og:title", "og:description", "og:type", "og:url", "og:image")
TWITTER_REQUIRED_FIELDS = ("twitter:card", "twitter:title", "twitter:description")
VALID_TWITTER_CARDS = frozenset({"summary", "summary_large_image", "app", "player"})
TITLE_MIN_LENGTH = 10
TITLE_MAX_LENGTH = 60
DESCRIPTION_MIN_LENGTH = 50
DESCRIPTION_MAX_LENGTH = 160
HREFLANG_PATTERN = re.compile(r"^(x-default|[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*)$")
CHARSET_PATTERN = re.compile(
    rb"charset\s*=\s*['\"]?([A-Za-z0-9._-]+)", re.IGNORECASE
)


class URLValidationError(ValueError):
    """Raised when a URL is malformed or blocked by SSRF policy."""


class DNSResolutionError(URLValidationError):
    """Raised when a hostname cannot be resolved safely."""


class UnsupportedContentTypeError(ValueError):
    """Raised when the final response is not HTML or XHTML."""


@dataclass(frozen=True)
class ValidatedURL:
    original_url: str
    normalized_url: str
    hostname: str
    scheme: str
    port: int
    resolved_public_ips: tuple[str, ...]
    url_length: int


@dataclass(frozen=True)
class FetchResult:
    status_code: int
    http_version: str
    response_time_ms: int
    headers: dict[str, str]
    body: bytes
    downloaded_bytes: int
    truncated: bool


app = FastAPI(
    title=SERVICE_NAME,
    version=VERSION,
    description=(
        "Stateless web metadata extraction API for SEO, social previews, content "
        "systems, catalog enrichment, monitoring, and SaaS link intelligence."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_tags=[
        {"name": "service", "description": "Public service metadata."},
        {"name": "extract", "description": "Commercial metadata extraction endpoint."},
    ],
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.get("/", tags=["service"], summary="Service metadata")
async def root() -> dict[str, str]:
    return {
        "service": SERVICE_NAME,
        "status": "ok",
        "version": VERSION,
        "documentation": "/docs",
        "commercial_endpoint": "/v1/extract?url=https://example.com",
    }


@app.get("/health", tags=["service"], summary="Health check")
async def health() -> dict[str, str]:
    return {"status": "ok", "version": VERSION}


@app.get(
    "/v1/extract",
    tags=["extract"],
    summary="Extract metadata from a public web page",
    description=(
        "Downloads a limited amount of public HTML, follows redirects manually, "
        "and extracts SEO, Open Graph, Twitter Card, JSON-LD, link, and HTTP metadata."
    ),
)
async def extract_endpoint(
    url: Annotated[
        str,
        Query(
            min_length=1,
            description="Public http or https URL to inspect.",
            examples=["https://example.com"],
        ),
    ],
    x_rapidapi_proxy_secret: Annotated[
        str | None,
        Header(alias="X-RapidAPI-Proxy-Secret"),
    ] = None,
) -> JSONResponse:
    validate_rapidapi_proxy_secret(x_rapidapi_proxy_secret)

    try:
        async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS):
            report = await build_metadata_report(url)
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Extraction timed out before the configured 10 second limit.",
        ) from exc
    except UnsupportedContentTypeError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=str(exc),
        ) from exc
    except DNSResolutionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except URLValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Connection to the destination timed out.",
        ) from exc
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not connect to the destination URL.",
        ) from exc

    return JSONResponse(status_code=status.HTTP_200_OK, content=report)


def validate_rapidapi_proxy_secret(received_secret: str | None) -> None:
    configured_secret = os.getenv("RAPIDAPI_PROXY_SECRET")
    if not configured_secret:
        return

    if received_secret is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="RapidAPI proxy secret is required.",
        )

    if not hmac.compare_digest(received_secret, configured_secret):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid RapidAPI proxy secret.",
        )


async def build_metadata_report(raw_url: str) -> dict[str, Any]:
    started_at = datetime.now(UTC)
    started = time.perf_counter()
    redirects: list[dict[str, Any]] = []
    visited_urls: set[str] = set()
    current_url = raw_url.strip()
    initial_validated: ValidatedURL | None = None

    async with create_http_client() as client:
        for hop_number in range(1, MAX_REDIRECTS + 2):
            validated = await validate_public_url(current_url)
            if initial_validated is None:
                initial_validated = validated

            if validated.normalized_url in visited_urls:
                raise URLValidationError("Redirect loop detected.")
            visited_urls.add(validated.normalized_url)

            result = await perform_http_request(client, validated.normalized_url)
            location_header = get_header(result.headers, "location")

            if result.status_code not in REDIRECT_STATUS_CODES:
                final_validated = validated
                final_result = result
                break

            if not location_header:
                raise URLValidationError("Redirect response is missing a Location header.")

            next_url = resolve_redirect_url(validated.normalized_url, location_header)
            next_validated = await validate_public_url(next_url)
            redirects.append(
                {
                    "hop_number": hop_number,
                    "requested_url": current_url,
                    "normalized_url": validated.normalized_url,
                    "hostname": validated.hostname,
                    "status_code": result.status_code,
                    "http_version": result.http_version,
                    "response_time_ms": result.response_time_ms,
                    "location_header": location_header,
                    "next_url": next_validated.normalized_url,
                    "changed_domain": validated.hostname != next_validated.hostname,
                    "changed_scheme": validated.scheme != next_validated.scheme,
                    "is_cross_domain": validated.hostname != next_validated.hostname,
                    "resolved_public_ips": list(validated.resolved_public_ips),
                }
            )

            if len(redirects) >= MAX_REDIRECTS:
                raise URLValidationError("Maximum redirect limit exceeded.")

            current_url = next_validated.normalized_url
        else:
            raise URLValidationError("Maximum redirect limit exceeded.")

    content_type = get_header(final_result.headers, "content-type")
    if not is_html_content_type(content_type):
        raise UnsupportedContentTypeError("Final response Content-Type is not HTML or XHTML.")

    charset = detect_charset(final_result.headers, final_result.body)
    html = decode_html(final_result.body, charset)
    soup = BeautifulSoup(html, "html.parser")

    page_metadata = extract_page_metadata(soup, final_validated.normalized_url, final_result)
    open_graph = extract_open_graph(soup, final_validated.normalized_url)
    twitter = extract_twitter_cards(soup, final_validated.normalized_url)
    json_ld = extract_json_ld(soup)
    links = extract_links(soup, final_validated.normalized_url)
    http_headers = extract_relevant_headers(final_result.headers)

    findings: list[dict[str, Any]] = []
    add_metadata_findings(
        findings=findings,
        page_metadata=page_metadata,
        open_graph=open_graph,
        twitter=twitter,
        json_ld=json_ld,
        links=links,
        redirects=redirects,
        initial_url=initial_validated,
        final_url=final_validated,
        final_result=final_result,
    )

    score_data = calculate_score(findings)
    elapsed_ms = round((time.perf_counter() - started) * 1000)

    return {
        "page": {
            "requested_url": raw_url,
            "final_url": final_validated.normalized_url,
            "hostname": final_validated.hostname,
            "status_code": final_result.status_code,
            "http_version": final_result.http_version,
            "response_time_ms": final_result.response_time_ms,
            "content_type": content_type,
            "content_language": get_header(final_result.headers, "content-language"),
            "charset": charset,
            "html_lang": page_metadata["html_lang"],
            "title": page_metadata["title"],
            "fetched_at": started_at.isoformat(),
        },
        "summary": {
            "completion_score": score_data["score"],
            "grade": score_data["grade"],
            "quality_level": score_data["quality_level"],
            "total_findings": len(findings),
            "findings_by_severity": count_findings_by_severity(findings),
            "recommendations": summarize_recommendations(findings),
            "redirect_count": len(redirects),
            "final_url_different": (
                initial_validated.normalized_url != final_validated.normalized_url
            ),
            "has_open_graph": open_graph["present"],
            "has_twitter_card": twitter["present"],
            "has_json_ld": json_ld["present"],
            "html_truncated": final_result.truncated,
        },
        "metadata": page_metadata,
        "open_graph": open_graph,
        "twitter": twitter,
        "json_ld": json_ld,
        "links": links,
        "http_headers": http_headers,
        "redirects": redirects,
        "response_metadata": {
            "status_code": final_result.status_code,
            "http_version": final_result.http_version,
            "response_time_ms": final_result.response_time_ms,
            "total_time_ms": elapsed_ms,
            "downloaded_bytes": final_result.downloaded_bytes,
            "html_bytes_analyzed": len(final_result.body),
            "content_truncated": final_result.truncated,
            "content_type_is_html": True,
            "redirects_followed": len(redirects),
        },
        "findings": findings,
        "limits": build_limits(),
        "disclaimer": (
            "MetaScope Web Metadata API performs a best-effort static HTML metadata "
            "analysis from the API runtime. It does not execute JavaScript, download "
            "subresources, or claim absolute SEO/social optimization. Results can vary "
            "by CDN, geography, headers, redirects, and target availability."
        ),
    }


def create_http_client() -> httpx.AsyncClient:
    timeout = httpx.Timeout(connect=3.0, read=3.0, write=3.0, pool=1.0)
    limits = httpx.Limits(max_connections=20, max_keepalive_connections=5)
    return httpx.AsyncClient(
        follow_redirects=False,
        timeout=timeout,
        http2=True,
        limits=limits,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
        },
    )


async def perform_http_request(client: httpx.AsyncClient, url: str) -> FetchResult:
    start = time.perf_counter()
    body = bytearray()
    truncated = False

    async with client.stream("GET", url, follow_redirects=False) as response:
        headers = {key.lower(): value for key, value in response.headers.items()}
        should_read_body = (
            response.status_code not in REDIRECT_STATUS_CODES
            and is_html_content_type(headers.get("content-type"))
        )

        if should_read_body:
            async for chunk in response.aiter_bytes():
                remaining = MAX_HTML_BYTES - len(body)
                if remaining <= 0:
                    truncated = True
                    break
                body.extend(chunk[:remaining])
                if len(chunk) > remaining or len(body) >= MAX_HTML_BYTES:
                    truncated = True
                    break

        return FetchResult(
            status_code=response.status_code,
            http_version=response.http_version,
            response_time_ms=round((time.perf_counter() - start) * 1000),
            headers=headers,
            body=bytes(body),
            downloaded_bytes=len(body),
            truncated=truncated,
        )


async def validate_public_url(raw_url: str) -> ValidatedURL:
    if not raw_url or not raw_url.strip():
        raise URLValidationError("URL is required.")

    parsed = safe_urlsplit(raw_url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise URLValidationError("Only http and https URLs are allowed.")

    if not parsed.netloc or parsed.hostname is None:
        raise URLValidationError("URL must include a hostname.")

    if parsed.username is not None or parsed.password is not None:
        raise URLValidationError("URLs with embedded credentials are not allowed.")

    hostname = normalize_hostname(parsed.hostname)
    if is_blocked_hostname(hostname):
        raise URLValidationError("Hostname is blocked by SSRF policy.")

    port = get_effective_port(parsed, scheme)
    if port not in ALLOWED_PORTS:
        raise URLValidationError("Only ports 80 and 443 are allowed.")

    direct_ip = parse_ip_address(hostname)
    if direct_ip is not None:
        ensure_public_ip(direct_ip)

    resolved_public_ips = await resolve_public_ips(hostname, port)
    normalized_url = normalize_url(parsed, hostname)

    return ValidatedURL(
        original_url=raw_url,
        normalized_url=normalized_url,
        hostname=hostname,
        scheme=scheme,
        port=port,
        resolved_public_ips=resolved_public_ips,
        url_length=len(normalized_url),
    )


def safe_urlsplit(raw_url: str):
    try:
        return urlsplit(raw_url)
    except ValueError as exc:
        raise URLValidationError("URL is invalid.") from exc


def normalize_hostname(hostname: str) -> str:
    clean_hostname = hostname.strip().strip(".").lower()
    if not clean_hostname:
        raise URLValidationError("URL must include a hostname.")

    if parse_ip_address(clean_hostname) is not None:
        return clean_hostname

    try:
        return clean_hostname.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise URLValidationError("Hostname is invalid.") from exc


def get_effective_port(parsed: Any, scheme: str) -> int:
    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise URLValidationError("URL port is invalid.") from exc

    if explicit_port is not None:
        return explicit_port
    return 443 if scheme == "https" else 80


def normalize_url(parsed: Any, hostname: str) -> str:
    scheme = parsed.scheme.lower()
    port = get_effective_port(parsed, scheme)
    path = parsed.path or "/"
    query = normalize_query(parsed.query)
    netloc = f"[{hostname}]" if ":" in hostname and parse_ip_address(hostname) else hostname

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise URLValidationError("URL port is invalid.") from exc

    if explicit_port is not None:
        netloc = f"{netloc}:{port}"

    return urlunsplit((scheme, netloc, path, query, ""))


def normalize_query(query: str) -> str:
    if not query:
        return ""
    pairs = parse_qsl(query, keep_blank_values=True)
    return urlencode(pairs, doseq=True)


def parse_ip_address(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def is_blocked_hostname(hostname: str) -> bool:
    if hostname in BLOCKED_HOSTNAMES:
        return True
    return hostname.endswith(BLOCKED_HOSTNAME_SUFFIXES)


async def resolve_public_ips(hostname: str, port: int) -> tuple[str, ...]:
    try:
        addrinfo = await asyncio.to_thread(
            socket.getaddrinfo,
            hostname,
            port,
            socket.AF_UNSPEC,
            socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise DNSResolutionError("Hostname could not be resolved.") from exc

    ips: set[str] = set()
    for item in addrinfo:
        sockaddr = item[4]
        if not sockaddr:
            continue
        ip = ipaddress.ip_address(sockaddr[0])
        ensure_public_ip(ip)
        ips.add(str(ip))

    if not ips:
        raise DNSResolutionError("Hostname did not resolve to any public IP address.")

    return tuple(sorted(ips))


def ensure_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ensure_public_ip(ip.ipv4_mapped)
        return

    if ip in CLOUD_METADATA_IPS or not ip.is_global:
        raise URLValidationError("Destination resolves to a non-public IP address.")


def resolve_redirect_url(base_url: str, location_header: str) -> str:
    return urljoin(base_url, location_header.strip())


def is_html_content_type(content_type: str | None) -> bool:
    if not content_type:
        return False
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type in HTML_CONTENT_TYPES


def detect_charset(headers: dict[str, str], body: bytes) -> str:
    content_type = get_header(headers, "content-type") or ""
    match = re.search(r"charset\s*=\s*([^;\s]+)", content_type, flags=re.IGNORECASE)
    if match:
        return match.group(1).strip("\"'").lower()

    body_match = CHARSET_PATTERN.search(body[:4096])
    if body_match:
        return body_match.group(1).decode("ascii", errors="ignore").lower()

    return "utf-8"


def decode_html(body: bytes, charset: str) -> str:
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def extract_page_metadata(
    soup: BeautifulSoup, base_url: str, result: FetchResult
) -> dict[str, Any]:
    title = clean_text(soup.title.string if soup.title else None)
    html_lang = None
    if soup.html and isinstance(soup.html, Tag):
        html_lang = clean_text(soup.html.get("lang"))

    canonical = first_link_href(soup, base_url, "canonical")
    manifest = first_link_href(soup, base_url, "manifest")
    favicon = first_icon(soup, base_url)
    apple_touch_icon = first_link_href(soup, base_url, "apple-touch-icon")

    return {
        "title": title,
        "description": first_meta_content(soup, "name", "description"),
        "keywords": first_meta_content(soup, "name", "keywords"),
        "canonical": canonical,
        "robots": first_meta_content(soup, "name", "robots"),
        "googlebot": first_meta_content(soup, "name", "googlebot"),
        "viewport": first_meta_content(soup, "name", "viewport"),
        "author": first_meta_content(soup, "name", "author"),
        "generator": first_meta_content(soup, "name", "generator"),
        "application_name": first_meta_content(soup, "name", "application-name"),
        "theme_color": first_meta_content(soup, "name", "theme-color"),
        "manifest": manifest,
        "favicon": favicon,
        "apple_touch_icon": apple_touch_icon,
        "html_lang": html_lang,
        "charset": detect_charset(result.headers, result.body),
    }


def extract_open_graph(soup: BeautifulSoup, base_url: str) -> dict[str, Any]:
    all_properties: dict[str, list[str]] = {}
    empty_fields: list[str] = []
    relative_url_fields: list[str] = []
    original_image_was_relative = False

    for tag in soup.find_all("meta"):
        if not isinstance(tag, Tag):
            continue
        prop = clean_text(tag.get("property"))
        if not prop or not prop.lower().startswith("og:"):
            continue

        key = prop.lower()
        content = clean_text(tag.get("content"))
        if content is None:
            empty_fields.append(key)
            content = ""

        if is_url_metadata_field(key) and content:
            if is_relative_reference(content):
                relative_url_fields.append(key)
                if key in {"og:image", "og:image:secure_url"}:
                    original_image_was_relative = True
            content = urljoin(base_url, content)

        all_properties.setdefault(key, []).append(content)

    properties = {key: values[0] for key, values in all_properties.items() if values}
    missing = [
        field for field in OG_REQUIRED_FIELDS if not clean_text(properties.get(field))
    ]
    duplicates = sorted(
        key for key, values in all_properties.items() if len(values) > 1
    )
    image = properties.get("og:image") or properties.get("og:image:secure_url")

    return {
        "present": bool(all_properties),
        "properties": properties,
        "all_properties": all_properties,
        "missing": missing,
        "duplicates": duplicates,
        "empty_fields": sorted(set(empty_fields)),
        "relative_url_fields": sorted(set(relative_url_fields)),
        "url_inconsistent": is_reference_inconsistent(properties.get("og:url"), base_url),
        "image": image,
        "image_was_relative": original_image_was_relative,
        "image_is_https": is_https_url(image),
    }


def extract_twitter_cards(soup: BeautifulSoup, base_url: str) -> dict[str, Any]:
    all_properties: dict[str, list[str]] = {}
    relative_url_fields: list[str] = []

    for tag in soup.find_all("meta"):
        if not isinstance(tag, Tag):
            continue
        name = clean_text(tag.get("name")) or clean_text(tag.get("property"))
        if not name or not name.lower().startswith("twitter:"):
            continue

        key = name.lower()
        content = clean_text(tag.get("content")) or ""
        if is_url_metadata_field(key) and content:
            if is_relative_reference(content):
                relative_url_fields.append(key)
            content = urljoin(base_url, content)
        all_properties.setdefault(key, []).append(content)

    properties = {key: values[0] for key, values in all_properties.items() if values}
    card = properties.get("twitter:card")
    missing = [
        field for field in TWITTER_REQUIRED_FIELDS if not clean_text(properties.get(field))
    ]
    if card in {"summary", "summary_large_image", "player"} and not properties.get(
        "twitter:image"
    ):
        missing.append("twitter:image")

    return {
        "present": bool(all_properties),
        "card": card,
        "properties": properties,
        "all_properties": all_properties,
        "missing": sorted(set(missing)),
        "invalid_card": bool(card and card not in VALID_TWITTER_CARDS),
        "relative_url_fields": sorted(set(relative_url_fields)),
        "image": properties.get("twitter:image"),
        "image_is_https": is_https_url(properties.get("twitter:image")),
    }


def extract_json_ld(soup: BeautifulSoup) -> dict[str, Any]:
    blocks: list[dict[str, Any]] = []
    all_types: set[str] = set()
    scripts = soup.find_all("script", attrs={"type": re.compile("ld\\+json", re.I)})

    for index, script in enumerate(scripts[:MAX_JSON_LD_BLOCKS], start=1):
        content = script.string if script.string is not None else script.get_text()
        raw = (content or "").strip()
        limited_content = raw[:MAX_JSON_LD_BLOCK_CHARS]
        block: dict[str, Any] = {
            "index": index,
            "valid": False,
            "types": [],
            "content": limited_content,
            "content_truncated": len(raw) > MAX_JSON_LD_BLOCK_CHARS,
        }

        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            block["error"] = f"Invalid JSON-LD: {exc.msg}"
        else:
            types = sorted(collect_json_ld_types(parsed))
            block["valid"] = True
            block["types"] = types
            all_types.update(types)

        blocks.append(block)

    invalid_count = sum(1 for block in blocks if not block["valid"])
    return {
        "present": bool(blocks),
        "block_count": len(blocks),
        "returned_block_count": len(blocks),
        "max_blocks": MAX_JSON_LD_BLOCKS,
        "valid_block_count": len(blocks) - invalid_count,
        "invalid_block_count": invalid_count,
        "types": sorted(all_types),
        "blocks": blocks,
        "truncated_block_count": max(0, len(scripts) - MAX_JSON_LD_BLOCKS),
    }


def collect_json_ld_types(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        item_type = value.get("@type")
        if isinstance(item_type, str):
            found.add(item_type)
        elif isinstance(item_type, list):
            found.update(str(item) for item in item_type if item)

        graph = value.get("@graph")
        if graph is not None:
            found.update(collect_json_ld_types(graph))

        for child in value.values():
            if isinstance(child, (dict, list)):
                found.update(collect_json_ld_types(child))
    elif isinstance(value, list):
        for child in value:
            found.update(collect_json_ld_types(child))
    return found


def extract_links(soup: BeautifulSoup, base_url: str) -> dict[str, Any]:
    icons: list[dict[str, Any]] = []
    feeds: list[dict[str, Any]] = []
    hreflang_links: list[dict[str, Any]] = []
    alternate_links: list[dict[str, Any]] = []

    for tag in soup.find_all("link"):
        if not isinstance(tag, Tag):
            continue
        href = clean_text(tag.get("href"))
        rels = rel_values(tag)
        if not href:
            continue

        absolute_href = urljoin(base_url, href)
        link_type = clean_text(tag.get("type"))
        hreflang = clean_text(tag.get("hreflang"))
        title = clean_text(tag.get("title"))

        if "icon" in rels or "shortcut icon" in " ".join(rels):
            icons.append(
                {
                    "rel": rels,
                    "href": absolute_href,
                    "type": link_type,
                    "sizes": clean_text(tag.get("sizes")),
                }
            )

        if "alternate" in rels and link_type in {
            "application/rss+xml",
            "application/atom+xml",
        }:
            feeds.append({"href": absolute_href, "type": link_type, "title": title})

        if "alternate" in rels:
            alternate = {
                "href": absolute_href,
                "hreflang": hreflang,
                "type": link_type,
                "title": title,
            }
            alternate_links.append(alternate)
            if hreflang:
                hreflang_links.append(alternate)

    return {
        "canonical": first_link_href(soup, base_url, "canonical"),
        "manifest": first_link_href(soup, base_url, "manifest"),
        "favicon": first_icon(soup, base_url),
        "apple_touch_icon": first_link_href(soup, base_url, "apple-touch-icon"),
        "icons": icons,
        "alternate_icons": icons[1:],
        "feeds": feeds,
        "hreflang": hreflang_links,
        "alternate": alternate_links,
    }


def extract_relevant_headers(headers: dict[str, str]) -> dict[str, str | None]:
    return {name.replace("-", "_"): get_header(headers, name) for name in TRACKED_HEADER_NAMES}


def add_metadata_findings(
    *,
    findings: list[dict[str, Any]],
    page_metadata: dict[str, Any],
    open_graph: dict[str, Any],
    twitter: dict[str, Any],
    json_ld: dict[str, Any],
    links: dict[str, Any],
    redirects: list[dict[str, Any]],
    initial_url: ValidatedURL,
    final_url: ValidatedURL,
    final_result: FetchResult,
) -> None:
    title = page_metadata.get("title")
    description = page_metadata.get("description")
    canonical = page_metadata.get("canonical")
    robots = " ".join(
        value.lower()
        for value in (page_metadata.get("robots"), page_metadata.get("googlebot"))
        if value
    )

    if not title:
        add_finding(
            findings,
            severity="high",
            code="TITLE_MISSING",
            title="HTML title is missing",
            description="The page does not include a usable title element.",
            recommendation="Add a concise, descriptive title element.",
        )
    elif len(title) < TITLE_MIN_LENGTH:
        add_finding(
            findings,
            severity="low",
            code="TITLE_TOO_SHORT",
            title="HTML title is very short",
            description="The title is shorter than common SEO preview guidance.",
            recommendation="Use a title that clearly describes the page content.",
            evidence={"length": len(title), "minimum": TITLE_MIN_LENGTH},
        )
    elif len(title) > TITLE_MAX_LENGTH:
        add_finding(
            findings,
            severity="low",
            code="TITLE_TOO_LONG",
            title="HTML title is long",
            description="The title may be truncated in search or social previews.",
            recommendation="Keep the title focused and near common preview limits.",
            evidence={"length": len(title), "maximum": TITLE_MAX_LENGTH},
        )

    if not description:
        add_finding(
            findings,
            severity="medium",
            code="DESCRIPTION_MISSING",
            title="Meta description is missing",
            description="The page does not include a meta description.",
            recommendation="Add a clear description for search snippets and link previews.",
        )
    elif len(description) < DESCRIPTION_MIN_LENGTH:
        add_finding(
            findings,
            severity="low",
            code="DESCRIPTION_TOO_SHORT",
            title="Meta description is short",
            description="The meta description may not provide enough preview context.",
            recommendation="Use a descriptive summary of the page content.",
            evidence={"length": len(description), "minimum": DESCRIPTION_MIN_LENGTH},
        )
    elif len(description) > DESCRIPTION_MAX_LENGTH:
        add_finding(
            findings,
            severity="low",
            code="DESCRIPTION_TOO_LONG",
            title="Meta description is long",
            description="The meta description may be truncated in previews.",
            recommendation="Keep the description concise and focused.",
            evidence={"length": len(description), "maximum": DESCRIPTION_MAX_LENGTH},
        )

    if not canonical:
        add_finding(
            findings,
            severity="medium",
            code="CANONICAL_MISSING",
            title="Canonical URL is missing",
            description="The page does not define a canonical URL.",
            recommendation="Add a canonical link to reduce duplicate-content ambiguity.",
        )
    elif not is_valid_http_reference(canonical):
        add_finding(
            findings,
            severity="medium",
            code="CANONICAL_INVALID",
            title="Canonical URL is invalid",
            description="The canonical reference is not a valid http or https URL.",
            recommendation="Use an absolute, valid http or https canonical URL.",
            evidence={"canonical": canonical},
        )
    elif urlsplit(canonical).hostname != final_url.hostname:
        add_finding(
            findings,
            severity="medium",
            code="CANONICAL_CROSS_DOMAIN",
            title="Canonical points to another domain",
            description="The canonical URL uses a different hostname than the final page.",
            recommendation="Verify that the cross-domain canonical is intentional.",
            evidence={"canonical": canonical, "final_hostname": final_url.hostname},
        )

    if "noindex" in robots:
        add_finding(
            findings,
            severity="high",
            code="NOINDEX_PRESENT",
            title="Noindex directive present",
            description="Robots metadata asks crawlers not to index the page.",
            recommendation="Remove noindex if the page should appear in search results.",
            evidence={"robots": robots},
        )

    if "nofollow" in robots:
        add_finding(
            findings,
            severity="medium",
            code="NOFOLLOW_PRESENT",
            title="Nofollow directive present",
            description="Robots metadata asks crawlers not to follow links on the page.",
            recommendation="Remove nofollow if link discovery is desired.",
            evidence={"robots": robots},
        )

    if not page_metadata.get("viewport"):
        add_finding(
            findings,
            severity="medium",
            code="VIEWPORT_MISSING",
            title="Viewport meta tag is missing",
            description="Mobile browsers may not render the page responsively.",
            recommendation="Add a viewport meta tag for responsive layouts.",
        )

    if not page_metadata.get("html_lang"):
        add_finding(
            findings,
            severity="low",
            code="HTML_LANG_MISSING",
            title="HTML language is missing",
            description="The root html element does not define a lang attribute.",
            recommendation="Set the html lang attribute to the page language.",
        )

    if not links.get("favicon"):
        add_finding(
            findings,
            severity="low",
            code="FAVICON_MISSING",
            title="Favicon is missing",
            description="No favicon link was found in the HTML.",
            recommendation="Add a favicon for browser tabs, bookmarks, and previews.",
        )

    if page_metadata.get("generator"):
        add_finding(
            findings,
            severity="info",
            code="GENERATOR_EXPOSED",
            title="Generator metadata exposed",
            description="The page exposes its generator or CMS in metadata.",
            recommendation="Remove generator metadata if technology disclosure is not needed.",
            evidence={"generator": page_metadata["generator"]},
        )

    if open_graph["missing"] or open_graph["empty_fields"]:
        add_finding(
            findings,
            severity="medium",
            code="OPEN_GRAPH_INCOMPLETE",
            title="Open Graph metadata is incomplete",
            description="One or more recommended Open Graph fields are missing or empty.",
            recommendation="Add complete og:title, og:description, og:type, og:url, and og:image fields.",
            evidence={
                "missing": open_graph["missing"],
                "empty_fields": open_graph["empty_fields"],
            },
        )

    if open_graph["duplicates"]:
        add_finding(
            findings,
            severity="info",
            code="OPEN_GRAPH_DUPLICATES",
            title="Duplicate Open Graph fields detected",
            description="Some Open Graph properties appear more than once.",
            recommendation="Keep duplicate fields only when the consuming platform supports them.",
            evidence={"duplicates": open_graph["duplicates"]},
        )

    if open_graph["url_inconsistent"]:
        add_finding(
            findings,
            severity="low",
            code="OPEN_GRAPH_URL_INCONSISTENT",
            title="Open Graph URL differs from final URL",
            description="The og:url value does not match the final fetched URL.",
            recommendation="Set og:url to the canonical public page URL.",
            evidence={"og_url": open_graph["properties"].get("og:url")},
        )

    if open_graph["image_was_relative"]:
        add_finding(
            findings,
            severity="info",
            code="OPEN_GRAPH_IMAGE_RELATIVE",
            title="Open Graph image was relative",
            description="The og:image value was relative and had to be normalized.",
            recommendation="Use an absolute HTTPS URL for social images.",
            evidence={"image": open_graph["image"]},
        )

    if twitter["present"] and (twitter["missing"] or twitter["invalid_card"]):
        add_finding(
            findings,
            severity="medium",
            code="TWITTER_CARD_INCOMPLETE",
            title="Twitter Card metadata is incomplete",
            description="Twitter Card metadata is missing recommended fields or uses an unknown card type.",
            recommendation="Add a valid card type plus title, description, and image where applicable.",
            evidence={"missing": twitter["missing"], "invalid_card": twitter["invalid_card"]},
        )
    elif not twitter["present"]:
        add_finding(
            findings,
            severity="low",
            code="TWITTER_CARD_INCOMPLETE",
            title="Twitter Card metadata is missing",
            description="No Twitter Card metadata was found.",
            recommendation="Add Twitter Card metadata for richer previews.",
        )

    social_image = open_graph.get("image") or twitter.get("image")
    if not social_image:
        add_finding(
            findings,
            severity="medium",
            code="SOCIAL_IMAGE_MISSING",
            title="Social image is missing",
            description="No Open Graph or Twitter social image was found.",
            recommendation="Add an absolute HTTPS social image URL.",
        )
    elif not is_https_url(social_image):
        add_finding(
            findings,
            severity="low",
            code="SOCIAL_IMAGE_NOT_HTTPS",
            title="Social image is not HTTPS",
            description="The primary social image URL does not use HTTPS.",
            recommendation="Serve social preview images over HTTPS.",
            evidence={"image": social_image},
        )

    if json_ld["invalid_block_count"] > 0:
        add_finding(
            findings,
            severity="medium",
            code="JSON_LD_INVALID",
            title="Invalid JSON-LD detected",
            description="One or more JSON-LD blocks could not be parsed as JSON.",
            recommendation="Validate JSON-LD syntax and remove invalid script blocks.",
            evidence={"invalid_block_count": json_ld["invalid_block_count"]},
        )

    add_hreflang_findings(findings, links.get("hreflang", []))

    if any(redirect["changed_domain"] for redirect in redirects):
        add_finding(
            findings,
            severity="medium",
            code="REDIRECT_CROSS_DOMAIN",
            title="Redirect crosses domains",
            description="At least one redirect changes the hostname.",
            recommendation="Confirm that cross-domain redirects are intentional and trusted.",
            evidence={"redirects": redirects},
        )

    if initial_url.normalized_url != final_url.normalized_url:
        add_finding(
            findings,
            severity="info",
            code="FINAL_URL_DIFFERENT",
            title="Final URL differs from requested URL",
            description="The final fetched URL differs from the initially requested URL.",
            recommendation="Link directly to the final canonical destination where possible.",
            evidence={
                "requested_url": initial_url.normalized_url,
                "final_url": final_url.normalized_url,
            },
        )

    if final_result.truncated:
        add_finding(
            findings,
            severity="medium",
            code="CONTENT_TRUNCATED",
            title="HTML content was truncated",
            description="The HTML exceeded the configured analysis byte limit.",
            recommendation="Keep metadata near the top of the document and reduce page weight.",
            evidence={"max_html_bytes": MAX_HTML_BYTES},
        )


def add_hreflang_findings(
    findings: list[dict[str, Any]], hreflang_links: list[dict[str, Any]]
) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    invalid: set[str] = set()

    for link in hreflang_links:
        value = clean_text(link.get("hreflang"))
        if not value:
            continue
        normalized = value.lower()
        if normalized in seen:
            duplicates.add(normalized)
        seen.add(normalized)
        if not HREFLANG_PATTERN.match(value):
            invalid.add(value)

    if duplicates:
        add_finding(
            findings,
            severity="low",
            code="HREFLANG_DUPLICATE",
            title="Duplicate hreflang values detected",
            description="Multiple alternate links use the same hreflang value.",
            recommendation="Keep one alternate URL per hreflang value.",
            evidence={"duplicates": sorted(duplicates)},
        )

    if invalid:
        add_finding(
            findings,
            severity="low",
            code="HREFLANG_INVALID",
            title="Invalid hreflang values detected",
            description="Some hreflang values do not match common language-region syntax.",
            recommendation="Use valid language tags such as en, en-US, es, or x-default.",
            evidence={"invalid": sorted(invalid)},
        )


def add_finding(
    findings: list[dict[str, Any]],
    *,
    severity: str,
    code: str,
    title: str,
    description: str,
    recommendation: str,
    evidence: dict[str, Any] | None = None,
) -> None:
    if any(existing["code"] == code for existing in findings):
        return

    finding: dict[str, Any] = {
        "severity": severity,
        "code": code,
        "title": title,
        "description": description,
        "recommendation": recommendation,
    }
    if evidence is not None:
        finding["evidence"] = evidence
    findings.append(finding)


def calculate_score(findings: list[dict[str, Any]]) -> dict[str, Any]:
    weights = {
        "critical": 40,
        "high": 22,
        "medium": 10,
        "low": 4,
        "info": 1,
    }
    penalty = sum(weights.get(finding["severity"], 0) for finding in findings)
    score = max(0, 100 - penalty)

    if score >= 95:
        grade = "A+"
        quality_level = "excellent"
    elif score >= 90:
        grade = "A"
        quality_level = "strong"
    elif score >= 80:
        grade = "B"
        quality_level = "good"
    elif score >= 70:
        grade = "C"
        quality_level = "fair"
    elif score >= 60:
        grade = "D"
        quality_level = "weak"
    else:
        grade = "F"
        quality_level = "poor"

    return {"score": score, "grade": grade, "quality_level": quality_level}


def count_findings_by_severity(findings: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    for finding in findings:
        counts[finding["severity"]] += 1
    return counts


def summarize_recommendations(findings: list[dict[str, Any]]) -> list[str]:
    recommendations: list[str] = []
    for finding in findings:
        recommendation = finding["recommendation"]
        if recommendation not in recommendations:
            recommendations.append(recommendation)
    return recommendations[:10]


def build_limits() -> dict[str, Any]:
    return {
        "max_redirects": MAX_REDIRECTS,
        "max_total_timeout_seconds": int(TOTAL_TIMEOUT_SECONDS),
        "max_html_bytes": MAX_HTML_BYTES,
        "max_json_ld_blocks": MAX_JSON_LD_BLOCKS,
        "max_json_ld_block_chars": MAX_JSON_LD_BLOCK_CHARS,
        "allowed_schemes": sorted(ALLOWED_SCHEMES),
        "allowed_ports": sorted(ALLOWED_PORTS),
        "follow_redirects": False,
        "javascript_execution": False,
        "external_resource_downloads": False,
    }


def first_meta_content(soup: BeautifulSoup, attribute: str, value: str) -> str | None:
    target = value.lower()
    for tag in soup.find_all("meta"):
        if not isinstance(tag, Tag):
            continue
        attr_value = clean_text(tag.get(attribute))
        if attr_value and attr_value.lower() == target:
            return clean_text(tag.get("content"))
    return None


def first_link_href(soup: BeautifulSoup, base_url: str, rel_name: str) -> str | None:
    target = rel_name.lower()
    for tag in soup.find_all("link"):
        if not isinstance(tag, Tag):
            continue
        if target in rel_values(tag):
            href = clean_text(tag.get("href"))
            if href:
                return urljoin(base_url, href)
    return None


def first_icon(soup: BeautifulSoup, base_url: str) -> str | None:
    for tag in soup.find_all("link"):
        if not isinstance(tag, Tag):
            continue
        rels = rel_values(tag)
        if "icon" in rels or "shortcut icon" in " ".join(rels):
            href = clean_text(tag.get("href"))
            if href:
                return urljoin(base_url, href)
    return None


def rel_values(tag: Tag) -> list[str]:
    rel = tag.get("rel")
    if rel is None:
        return []
    if isinstance(rel, str):
        return [item.lower() for item in rel.split() if item]
    return [str(item).lower() for item in rel if item]


def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def is_url_metadata_field(key: str) -> bool:
    return key in {
        "og:url",
        "og:image",
        "og:image:url",
        "og:image:secure_url",
        "og:video",
        "og:video:url",
        "og:video:secure_url",
        "og:audio",
        "og:audio:url",
        "og:audio:secure_url",
        "twitter:image",
        "twitter:image:src",
        "twitter:player",
    }


def is_relative_reference(value: str) -> bool:
    parsed = urlsplit(value)
    return not parsed.scheme and not parsed.netloc


def is_reference_inconsistent(reference: str | None, base_url: str) -> bool:
    if not reference:
        return False
    return normalize_reference_for_comparison(reference) != normalize_reference_for_comparison(
        base_url
    )


def normalize_reference_for_comparison(value: str) -> str:
    parsed = urlsplit(value)
    path = parsed.path or "/"
    return urlunsplit(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path.rstrip("/") or "/",
            normalize_query(parsed.query),
            "",
        )
    )


def is_valid_http_reference(reference: str) -> bool:
    parsed = safe_urlsplit(reference)
    return parsed.scheme.lower() in ALLOWED_SCHEMES and parsed.hostname is not None


def is_https_url(reference: str | None) -> bool | None:
    if not reference:
        return None
    return urlsplit(reference).scheme.lower() == "https"


def get_header(headers: dict[str, str], name: str) -> str | None:
    return headers.get(name.lower())
