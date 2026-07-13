from __future__ import annotations

import socket
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as metascope_app


class DummyAsyncClient:
    async def __aenter__(self) -> "DummyAsyncClient":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


def fake_getaddrinfo(host: str, port: int, *args: Any, **kwargs: Any) -> Iterable[Any]:
    blocked_ips = {
        "127.0.0.1": "127.0.0.1",
        "192.168.1.1": "192.168.1.1",
        "::1": "::1",
    }
    ip = blocked_ips.get(host, "93.184.216.34")
    return [
        (
            socket.AF_INET6 if ":" in ip else socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            (ip, port, 0, 0) if ":" in ip else (ip, port),
        )
    ]


def make_result(
    body: str = "",
    *,
    status_code: int = 200,
    content_type: str = "text/html; charset=utf-8",
    location: str | None = None,
    truncated: bool = False,
) -> metascope_app.FetchResult:
    headers = {
        "content-type": content_type,
        "content-language": "en",
        "content-length": str(len(body.encode("utf-8"))),
        "server": "pytest",
    }
    if location is not None:
        headers["location"] = location

    encoded = body.encode("utf-8")
    return metascope_app.FetchResult(
        status_code=status_code,
        http_version="HTTP/2",
        response_time_ms=15,
        headers=headers,
        body=encoded,
        downloaded_bytes=len(encoded),
        truncated=truncated,
    )


def patch_responses(
    monkeypatch: pytest.MonkeyPatch, responses: dict[str, metascope_app.FetchResult]
) -> None:
    async def fake_request(
        client: DummyAsyncClient, url: str
    ) -> metascope_app.FetchResult:
        return responses[url]

    monkeypatch.setattr(metascope_app, "perform_http_request", fake_request)


@pytest.fixture(autouse=True)
def clear_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAPIDAPI_PROXY_SECRET", raising=False)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(metascope_app.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(metascope_app, "create_http_client", lambda: DummyAsyncClient())
    return TestClient(metascope_app.app)


def full_html(extra_head: str = "") -> str:
    return f"""
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>MetaScope Example Page</title>
  <meta name="description" content="A complete metadata example page for validating extraction behavior in tests.">
  <meta name="keywords" content="metadata, seo, social">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="index,follow">
  <meta name="theme-color" content="#ffffff">
  <link rel="canonical" href="/canonical">
  <link rel="icon" href="/favicon.ico">
  <link rel="apple-touch-icon" href="/apple-touch-icon.png">
  <link rel="manifest" href="/site.webmanifest">
  <link rel="alternate" hreflang="en" href="/en">
  <link rel="alternate" hreflang="es" href="/es">
  <link rel="alternate" type="application/rss+xml" title="RSS" href="/feed.xml">
  <meta property="og:title" content="MetaScope Example Page">
  <meta property="og:description" content="A complete metadata example page for social graph extraction.">
  <meta property="og:type" content="website">
  <meta property="og:url" content="https://example.com/page">
  <meta property="og:image" content="/social.png">
  <meta property="og:site_name" content="MetaScope">
  <meta property="og:locale" content="en_US">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="MetaScope Example Page">
  <meta name="twitter:description" content="A complete metadata example page for Twitter Card extraction.">
  <meta name="twitter:image" content="/twitter.png">
  <script type="application/ld+json">
    {{"@context":"https://schema.org","@type":"WebPage","name":"MetaScope Example Page"}}
  </script>
  {extra_head}
</head>
<body>Hello</body>
</html>
"""


def finding_codes(body: dict[str, Any]) -> set[str]:
    return {finding["code"] for finding in body["findings"]}


def test_root(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.json()["service"] == metascope_app.SERVICE_NAME


def test_health(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": metascope_app.VERSION}


def test_valid_html(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_responses(
        monkeypatch,
        {"https://example.com/page": make_result(full_html())},
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "page",
        "summary",
        "metadata",
        "open_graph",
        "twitter",
        "json_ld",
        "links",
        "http_headers",
        "redirects",
        "response_metadata",
        "findings",
        "limits",
        "disclaimer",
    }
    assert body["page"]["hostname"] == "example.com"
    assert body["response_metadata"]["content_type_is_html"] is True


def test_title_and_description(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_responses(
        monkeypatch,
        {"https://example.com/page": make_result(full_html())},
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})
    body = response.json()

    assert response.status_code == 200
    assert body["metadata"]["title"] == "MetaScope Example Page"
    assert "complete metadata example" in body["metadata"]["description"]


def test_open_graph(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_responses(
        monkeypatch,
        {"https://example.com/page": make_result(full_html())},
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})
    body = response.json()

    assert response.status_code == 200
    assert body["open_graph"]["present"] is True
    assert body["open_graph"]["properties"]["og:image"] == "https://example.com/social.png"
    assert "OPEN_GRAPH_IMAGE_RELATIVE" in finding_codes(body)


def test_twitter_cards(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_responses(
        monkeypatch,
        {"https://example.com/page": make_result(full_html())},
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})
    body = response.json()

    assert response.status_code == 200
    assert body["twitter"]["card"] == "summary_large_image"
    assert body["twitter"]["image"] == "https://example.com/twitter.png"


def test_valid_json_ld(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_responses(
        monkeypatch,
        {"https://example.com/page": make_result(full_html())},
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})
    body = response.json()

    assert response.status_code == 200
    assert body["json_ld"]["valid_block_count"] == 1
    assert body["json_ld"]["types"] == ["WebPage"]


def test_invalid_json_ld(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    html = full_html('<script type="application/ld+json">{"@type":</script>')
    patch_responses(monkeypatch, {"https://example.com/page": make_result(html)})

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})
    body = response.json()

    assert response.status_code == 200
    assert body["json_ld"]["invalid_block_count"] == 1
    assert "JSON_LD_INVALID" in finding_codes(body)


def test_relative_canonical(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_responses(
        monkeypatch,
        {"https://example.com/page": make_result(full_html())},
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})

    assert response.status_code == 200
    assert response.json()["metadata"]["canonical"] == "https://example.com/canonical"


def test_relative_image(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_responses(
        monkeypatch,
        {"https://example.com/page": make_result(full_html())},
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})
    body = response.json()

    assert response.status_code == 200
    assert "og:image" in body["open_graph"]["relative_url_fields"]
    assert body["open_graph"]["image_was_relative"] is True


def test_hreflang(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    html = full_html('<link rel="alternate" hreflang="en" href="/duplicate-en">')
    patch_responses(monkeypatch, {"https://example.com/page": make_result(html)})

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})
    body = response.json()

    assert response.status_code == 200
    assert len(body["links"]["hreflang"]) == 3
    assert "HREFLANG_DUPLICATE" in finding_codes(body)


def test_favicon(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_responses(
        monkeypatch,
        {"https://example.com/page": make_result(full_html())},
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})

    assert response.status_code == 200
    assert response.json()["links"]["favicon"] == "https://example.com/favicon.ico"


def test_non_html_content_type(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_responses(
        monkeypatch,
        {
            "https://example.com/data": make_result(
                '{"ok":true}', content_type="application/json"
            )
        },
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/data"})

    assert response.status_code == 415


def test_truncated_html(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_responses(
        monkeypatch,
        {
            "https://example.com/page": make_result(
                full_html(), truncated=True
            )
        },
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})
    body = response.json()

    assert response.status_code == 200
    assert body["response_metadata"]["content_truncated"] is True
    assert "CONTENT_TRUNCATED" in finding_codes(body)


def test_localhost_is_rejected(client: TestClient) -> None:
    response = client.get("/v1/extract", params={"url": "http://localhost/"})

    assert response.status_code == 400


def test_private_ip_is_rejected(client: TestClient) -> None:
    response = client.get("/v1/extract", params={"url": "http://192.168.1.1/"})

    assert response.status_code == 400


def test_disallowed_port_is_rejected(client: TestClient) -> None:
    response = client.get("/v1/extract", params={"url": "https://example.com:8080/"})

    assert response.status_code == 400


def test_embedded_credentials_are_rejected(client: TestClient) -> None:
    response = client.get("/v1/extract", params={"url": "https://user:pass@example.com/"})

    assert response.status_code == 400


def test_redirect_to_private_network_is_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_responses(
        monkeypatch,
        {
            "https://example.com/start": make_result(
                status_code=302, location="http://192.168.1.1/private"
            )
        },
    )

    response = client.get("/v1/extract", params={"url": "https://example.com/start"})

    assert response.status_code == 400


def test_rapidapi_secret_correct(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAPIDAPI_PROXY_SECRET", "expected")
    patch_responses(
        monkeypatch,
        {"https://example.com/page": make_result(full_html())},
    )

    response = client.get(
        "/v1/extract",
        params={"url": "https://example.com/page"},
        headers={"X-RapidAPI-Proxy-Secret": "expected"},
    )

    assert response.status_code == 200


def test_rapidapi_secret_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAPIDAPI_PROXY_SECRET", "expected")

    response = client.get("/v1/extract", params={"url": "https://example.com/page"})

    assert response.status_code == 403


def test_rapidapi_secret_incorrect(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAPIDAPI_PROXY_SECRET", "expected")

    response = client.get(
        "/v1/extract",
        params={"url": "https://example.com/page"},
        headers={"X-RapidAPI-Proxy-Secret": "wrong"},
    )

    assert response.status_code == 403
