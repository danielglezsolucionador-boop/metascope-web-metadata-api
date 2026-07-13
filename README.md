# MetaScope Web Metadata API

MetaScope Web Metadata API is a production-ready FastAPI service that extracts structured metadata from public web pages. It is designed for SEO tooling, social preview generation, SaaS enrichment workflows, content systems, monitoring, catalogs, and link intelligence products.

The API downloads a limited amount of HTML, follows redirects manually, applies SSRF protections before each connection, parses the page with BeautifulSoup using Python's standard `html.parser`, and returns a stable JSON report for commercial API consumers.

Version: `1.0.0`

## Commercial Endpoint

```text
GET /v1/extract?url=https://example.com
```

Query parameter:

| Name | Required | Description |
| --- | --- | --- |
| `url` | yes | Public `http` or `https` URL to analyze |

Example:

```bash
curl "https://your-domain.vercel.app/v1/extract?url=https://example.com"
```

RapidAPI example:

```bash
curl "https://your-rapidapi-host/v1/extract?url=https://example.com" \
  -H "X-RapidAPI-Proxy-Secret: your-secret"
```

## Public Endpoints

```text
GET /
GET /health
```

The root endpoint returns service metadata. The health endpoint returns status and version.

## Example Response

```json
{
  "page": {
    "requested_url": "https://example.com",
    "final_url": "https://example.com/",
    "hostname": "example.com",
    "status_code": 200,
    "http_version": "HTTP/2",
    "response_time_ms": 120,
    "content_type": "text/html; charset=utf-8",
    "content_language": "en",
    "charset": "utf-8",
    "html_lang": "en",
    "title": "Example Domain",
    "fetched_at": "2026-07-13T00:00:00+00:00"
  },
  "summary": {
    "completion_score": 92,
    "grade": "A",
    "quality_level": "strong",
    "total_findings": 1,
    "findings_by_severity": {
      "critical": 0,
      "high": 0,
      "medium": 0,
      "low": 1,
      "info": 0
    },
    "recommendations": ["Add Twitter Card metadata for richer previews."],
    "redirect_count": 0,
    "final_url_different": false,
    "has_open_graph": true,
    "has_twitter_card": false,
    "has_json_ld": true,
    "html_truncated": false
  },
  "metadata": {
    "title": "Example Domain",
    "description": "Example description for search and preview snippets.",
    "keywords": "example, metadata",
    "canonical": "https://example.com/",
    "robots": "index,follow",
    "googlebot": null,
    "viewport": "width=device-width, initial-scale=1",
    "author": null,
    "generator": null,
    "application_name": null,
    "theme_color": "#ffffff",
    "manifest": "https://example.com/site.webmanifest",
    "favicon": "https://example.com/favicon.ico",
    "apple_touch_icon": "https://example.com/apple-touch-icon.png",
    "html_lang": "en",
    "charset": "utf-8"
  },
  "open_graph": {
    "present": true,
    "properties": {
      "og:title": "Example Domain",
      "og:description": "Example description for social previews.",
      "og:type": "website",
      "og:url": "https://example.com/",
      "og:image": "https://example.com/social.png"
    },
    "all_properties": {
      "og:title": ["Example Domain"]
    },
    "missing": [],
    "duplicates": [],
    "empty_fields": [],
    "relative_url_fields": [],
    "url_inconsistent": false,
    "image": "https://example.com/social.png",
    "image_was_relative": false,
    "image_is_https": true
  },
  "twitter": {
    "present": true,
    "card": "summary_large_image",
    "properties": {
      "twitter:card": "summary_large_image",
      "twitter:title": "Example Domain",
      "twitter:description": "Example description for social previews.",
      "twitter:image": "https://example.com/social.png"
    },
    "all_properties": {
      "twitter:card": ["summary_large_image"]
    },
    "missing": [],
    "invalid_card": false,
    "relative_url_fields": [],
    "image": "https://example.com/social.png",
    "image_is_https": true
  },
  "json_ld": {
    "present": true,
    "block_count": 1,
    "returned_block_count": 1,
    "max_blocks": 20,
    "valid_block_count": 1,
    "invalid_block_count": 0,
    "types": ["WebSite"],
    "blocks": [
      {
        "index": 1,
        "valid": true,
        "types": ["WebSite"],
        "content": "{\"@context\":\"https://schema.org\",\"@type\":\"WebSite\"}",
        "content_truncated": false
      }
    ],
    "truncated_block_count": 0
  },
  "links": {
    "canonical": "https://example.com/",
    "manifest": "https://example.com/site.webmanifest",
    "favicon": "https://example.com/favicon.ico",
    "apple_touch_icon": "https://example.com/apple-touch-icon.png",
    "icons": [],
    "alternate_icons": [],
    "feeds": [],
    "hreflang": [],
    "alternate": []
  },
  "http_headers": {
    "content_type": "text/html; charset=utf-8",
    "content_language": "en",
    "content_length": "2048",
    "cache_control": "max-age=600",
    "etag": null,
    "last_modified": null,
    "server": null,
    "x_robots_tag": null,
    "strict_transport_security": "max-age=31536000",
    "vary": null
  },
  "redirects": [],
  "response_metadata": {
    "status_code": 200,
    "http_version": "HTTP/2",
    "response_time_ms": 120,
    "total_time_ms": 130,
    "downloaded_bytes": 2048,
    "html_bytes_analyzed": 2048,
    "content_truncated": false,
    "content_type_is_html": true,
    "redirects_followed": 0
  },
  "findings": [],
  "limits": {
    "max_redirects": 5,
    "max_total_timeout_seconds": 10,
    "max_html_bytes": 768000,
    "max_json_ld_blocks": 20,
    "max_json_ld_block_chars": 4000,
    "allowed_schemes": ["http", "https"],
    "allowed_ports": [80, 443],
    "follow_redirects": false,
    "javascript_execution": false,
    "external_resource_downloads": false
  },
  "disclaimer": "MetaScope Web Metadata API performs a best-effort static HTML metadata analysis from the API runtime. It does not execute JavaScript, download subresources, or claim absolute SEO/social optimization. Results can vary by CDN, geography, headers, redirects, and target availability."
}
```

## Extracted Fields

MetaScope extracts and normalizes:

- Requested URL, final URL, hostname, status code, HTTP version, response time, redirects
- Content-Type, Content-Language, charset, relevant HTTP headers
- HTML `lang`, title, meta description, keywords, robots, googlebot, viewport
- Canonical URL, author, generator, application-name, theme-color, manifest
- Favicon, apple-touch-icon, alternate icons
- RSS and Atom feeds
- `hreflang` and alternate links
- Open Graph metadata
- Twitter Card metadata
- JSON-LD blocks and `@type` values
- Primary social image
- HTML bytes analyzed and truncation status

## Open Graph

All `og:*` fields are extracted. URL-like fields are normalized with `urljoin`.

The API detects:

- Missing recommended fields
- Duplicate fields
- Empty fields
- Inconsistent `og:url`
- Relative `og:image`
- Non-HTTPS social images

Recommended Open Graph fields checked by default:

- `og:title`
- `og:description`
- `og:type`
- `og:url`
- `og:image`

## Twitter Cards

The API extracts:

- `twitter:card`
- `twitter:title`
- `twitter:description`
- `twitter:image`
- `twitter:site`
- `twitter:creator`

It detects incomplete cards, missing images, missing descriptions, unknown card types, and relative URLs.

## JSON-LD

The API extracts `application/ld+json` scripts without executing JavaScript or downloading external resources.

Behavior:

- Parses JSON objects and arrays
- Recognizes `@graph`
- Extracts `@type` values
- Marks invalid JSON-LD blocks
- Returns at most 20 blocks
- Limits returned block content to 4000 characters per block

## Findings

Each finding contains:

- `severity`: `critical`, `high`, `medium`, `low`, or `info`
- `code`: stable machine-readable code
- `title`: short finding title
- `description`: what was detected
- `recommendation`: suggested improvement
- `evidence`: optional structured evidence

Example finding codes:

- `TITLE_MISSING`
- `TITLE_TOO_LONG`
- `DESCRIPTION_MISSING`
- `CANONICAL_MISSING`
- `CANONICAL_CROSS_DOMAIN`
- `OPEN_GRAPH_INCOMPLETE`
- `TWITTER_CARD_INCOMPLETE`
- `SOCIAL_IMAGE_MISSING`
- `JSON_LD_INVALID`
- `HTML_LANG_MISSING`
- `FAVICON_MISSING`
- `NOINDEX_PRESENT`
- `CONTENT_NOT_HTML`
- `CONTENT_TRUNCATED`

## HTTP Status Codes

| Code | Meaning |
| --- | --- |
| `200` | Extraction completed |
| `400` | URL is invalid, blocked, or redirect validation failed |
| `403` | RapidAPI proxy secret is missing or invalid |
| `415` | Final response is not HTML or XHTML |
| `422` | Required query parameter validation failed |
| `502` | Destination connection failed |
| `504` | Extraction or destination request timed out |

## SSRF Protection

Before connecting to the initial URL and before following every redirect, MetaScope:

- Allows only `http` and `https`
- Allows only ports `80` and `443`
- Rejects embedded credentials
- Rejects `localhost`, `.local`, `.internal`, `.localhost`, `metadata`, and `metadata.google.internal`
- Resolves hostnames with `socket.getaddrinfo`
- Blocks non-global IPv4 and IPv6 addresses
- Blocks private, loopback, link-local, reserved, multicast, unspecified, documentation, and cloud metadata IPs
- Revalidates every redirect target before connecting
- Limits redirects to 5
- Enforces a total timeout of 10 seconds
- Downloads at most 750 KB of HTML
- Does not download images, scripts, CSS, fonts, or other subresources
- Does not execute JavaScript
- Uses a dedicated User-Agent

This reduces DNS rebinding risk by validating DNS immediately before each outbound request and requiring all resolved addresses to be public. Serverless runtimes still resolve connections independently, so this API should not be used as an internal network scanner.

## Limits

- Maximum redirects: `5`
- Maximum total timeout: `10` seconds
- Maximum HTML bytes: `750 KB`
- Maximum JSON-LD blocks returned: `20`
- Maximum returned JSON-LD characters per block: `4000`
- Browser automation: none
- JavaScript execution: none
- External resource downloads: none

## Local Development

Use Python 3.12 or newer.

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app:app --reload
```

Open:

- API: `http://127.0.0.1:8000`
- Docs: `http://127.0.0.1:8000/docs`
- Health: `http://127.0.0.1:8000/health`

Run tests:

```bash
pytest
```

## RapidAPI Publishing

Set a production secret:

```bash
RAPIDAPI_PROXY_SECRET=your-secret-value
```

Configure RapidAPI to send:

```text
X-RapidAPI-Proxy-Secret: your-secret-value
```

When `RAPIDAPI_PROXY_SECRET` is not set, `/v1/extract` remains open for local development. When it is set, `/v1/extract` requires the matching header. `/` and `/health` remain public.

## Vercel Deployment

This project uses a Vercel-compatible Python ASGI entrypoint:

```python
app = FastAPI(...)
```

Deploy steps:

1. Push the repository to GitHub.
2. Import the repository in Vercel.
3. Use Python 3.12 or newer.
4. Add `RAPIDAPI_PROXY_SECRET` in Vercel environment variables.
5. Deploy.

No `vercel.json` is required for this single FastAPI app layout.

Vercel Python runtime reference: <https://vercel.com/docs/functions/runtimes/python>

## Privacy

MetaScope does not store requests, responses, or extracted metadata. It does not use a database, Redis, paid APIs, AI services, browser automation, or persistent caches.

## Responsible Use

Use this API only for public URLs you own, manage, monitor, or are authorized to inspect. Results are best-effort static HTML observations and should not be represented as absolute SEO, social, or compliance conclusions.
