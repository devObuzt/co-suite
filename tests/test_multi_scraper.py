import pytest
from bs4 import BeautifulSoup

from api.services.brand_ai import _apply_source_fallbacks
from api.services import multi_scraper
from api.services.multi_scraper import (
    _extract_catalog_candidates,
    _extract_heading_candidates,
    _extract_service_candidates,
)


def test_extract_service_candidates_prioritizes_service_headings():
    html = """
    <main>
      <h2>השירותים שלנו</h2>
      <h3>חנות אינטרנטית</h3>
      <h3>שיווק דיגטלי</h3>
      <h3>SEO - קידום אורגני</h3>
      <h3>מיתוג וזהות עסקית</h3>
      <h3>אפליקציות לסמארטפונים</h3>
    </main>
    """
    soup = BeautifulSoup(html, "html.parser")
    headings = _extract_heading_candidates(soup)
    candidates = _extract_service_candidates(soup.get_text(" ", strip=True), headings)

    assert "שיווק דיגטלי" in candidates
    assert "SEO - קידום אורגני" in candidates
    assert "מיתוג וזהות עסקית" in candidates
    assert "אפליקציות לסמארטפונים" in candidates


def test_extract_service_candidates_handles_hebrew_ecommerce_catalog_links():
    html = """
    <main>
      <a href="/product-category/strollers">עגלות וטיולונים</a>
      <a href="/product-category/baby-feeding">האכלה והנקה</a>
      <a href="/product-category/car-seats">מושבי בטיחות</a>
      <a href="/product-category/toys">צעצועים</a>
      <a href="/product-category/baby-furniture">ריהוט לתינוקות</a>
      <a href="/cart">עגלת הקניות</a>
      <a href="/coupon">יש לך קוד קופון?</a>
    </main>
    """
    soup = BeautifulSoup(html, "html.parser")
    catalog = _extract_catalog_candidates(soup)
    candidates = _extract_service_candidates(soup.get_text(" ", strip=True), catalog)

    assert "עגלות וטיולונים" in candidates
    assert "האכלה והנקה" in candidates
    assert "מושבי בטיחות" in candidates
    assert "צעצועים" in candidates
    assert "ריהוט לתינוקות" in candidates
    assert "עגלת הקניות" not in candidates
    assert "יש לך קוד קופון?" not in candidates


def test_source_fallback_places_store_candidates_in_products():
    brand = {"research_debug": {"ai_output": {"services_count": 0, "products_count": 0}}}
    intel = {
        "sources": [
            {
                "type": "website",
                "title": "BSBEBE",
                "description": "חנות מוצרי תינוקות וצעצועים",
                "body_text": "קנה עכשיו עגלות וטיולונים צעצועים מוצרי בטיחות לתינוק ₪",
                "service_candidates": ["עגלות וטיולונים", "האכלה והנקה", "מושבי בטיחות"],
            }
        ]
    }

    result = _apply_source_fallbacks(brand, intel)

    assert result["products"] == ["עגלות וטיולונים", "האכלה והנקה", "מושבי בטיחות"]
    assert "services" not in result
    assert "products_from_source_candidates" in result["research_debug"]["fallbacks_applied"]
    assert result["research_debug"]["final_output"]["products_count"] == 3


@pytest.mark.parametrize(
    "url,expected",
    [
        # The path survives: it is what tells you which page failed.
        ("https://afkar.example/shop/services", "https://afkar.example/shop/services"),
        # The query and the fragment do not: that is where a pasted preview
        # link carries a token.
        ("https://afkar.example/p?session=SECRET", "https://afkar.example/p"),
        ("https://afkar.example/p#access_token=SECRET", "https://afkar.example/p"),
        ("https://afkar.example/p;jsessionid=SECRET", "https://afkar.example/p"),
        # Credentials in the netloc go too. `safe_fetch` refuses these, but
        # the refusal is logged by this very line.
        ("https://user:SECRET@afkar.example/p", "https://afkar.example/p"),
        # A non-default port is part of identifying the page.
        ("http://afkar.example:8080/p?x=1", "http://afkar.example:8080/p"),
        # `urlparse` validates the port lazily, on attribute access, not at
        # parse time — so a malformed port parses fine and then raises when
        # the helper reads it. A log helper must never raise.
        # منفذ خربان: الصفحة لسا بتنسمّى، بلا المنفذ. السبب بالكود والـdetail.
        ("https://afkar.example:99999/p", "https://afkar.example/p"),
        ("https://afkar.example:x/p", "https://afkar.example/p"),
        # حرفي IPv6 بأقواس، وإلا `2001:db8::1:8080` ملتبس.
        ("https://[2001:db8::1]:8080/p", "https://[2001:db8::1]:8080/p"),
        ("https://[2001:db8::1]/p?t=secret", "https://[2001:db8::1]/p"),
        ("https://[::1", "?"),
        ("", "?"),
    ],
)
def test_a_logged_url_keeps_the_page_and_drops_the_secrets(url, expected):
    assert multi_scraper._page_for_log(url) == expected


def test_a_truncated_page_is_logged_by_page_not_by_secret(caplog):
    """`safe_get` keeps the first 2 MB instead of discarding the page.

    Nothing in the extracted brand says the page was cut short, so the one
    place that can explain a thin result later is the log — which means the
    line has to name the page, not just the site. It carries scheme, host
    and path; the query and fragment a stranger may have pasted a token
    into are dropped.
    """
    import logging

    from api.core.safe_fetch import Fetched

    resp = Fetched(200, "x" * 10, "https://afkar.example/p?session=SECRET", True)
    with caplog.at_level(logging.WARNING, logger=multi_scraper.log.name):
        multi_scraper._note_truncation("website", resp.url, resp)

    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "truncated" in logged
    assert "https://afkar.example/p" in logged  # the page, not just the host
    assert "SECRET" not in logged


def test_a_whole_page_is_not_logged_as_truncated(caplog):
    import logging

    from api.core.safe_fetch import Fetched

    resp = Fetched(200, "x" * 10, "https://afkar.example/p")
    with caplog.at_level(logging.WARNING, logger=multi_scraper.log.name):
        multi_scraper._note_truncation("website", resp.url, resp)

    assert caplog.records == []


async def test_the_caller_cannot_tell_why_a_source_failed(monkeypatch, caplog):
    """One opaque value for every failure, and the taxonomy in the log.

    `UnsafeUrl.code` travels: source report → `intel["debug"]` →
    `brand["research_debug"]` → the response body of
    `POST /internal/v1/extract-brand`. Thirteen distinguishable codes let a
    caller ask about any hostname and learn whether it resolves
    (`dns_failed`), resolves to something internal (`host_not_public`), or
    resolves publicly and refused the connection (`fetch_failed`) — an
    internal-DNS name-existence oracle, queried by an agent that reads a
    URL out of a stranger's inbox message.
    """
    import json
    import logging

    from api.core.safe_fetch import UnsafeUrl

    async def fake_safe_get(url, **kwargs):
        if "vault.internal" in url:
            raise UnsafeUrl("host_not_public", "vault.internal -> ['10.0.0.5']")
        raise UnsafeUrl("dns_failed", "nosuchhost.example: [Errno 8] nodename nor servname")

    monkeypatch.setattr(multi_scraper, "safe_get", fake_safe_get)

    with caplog.at_level(logging.WARNING, logger=multi_scraper.log.name):
        intel = await multi_scraper.gather_all_sources(
            ["https://vault.internal/", "https://nosuchhost.example/"]
        )

    reports = intel["debug"]["source_reports"]
    assert [r["error"] for r in reports] == ["unavailable", "unavailable"]
    assert [r["status"] for r in reports] == ["failed", "failed"]
    # Nothing anywhere in what the caller receives separates the two.
    visible = json.dumps(intel["debug"])
    assert "host_not_public" not in visible
    assert "dns_failed" not in visible
    assert "10.0.0.5" not in visible

    # The log is where the difference is the point.
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "host_not_public" in logged
    assert "dns_failed" in logged


async def test_a_source_that_works_is_still_reported_as_ok(monkeypatch):
    """The companion: `status` is not collapsed, only the reason is.

    Whether a source failed is not a secret. Why it failed is.
    """
    from api.core.safe_fetch import Fetched

    async def fake_safe_get(url, **kwargs):
        return Fetched(200, "<html><title>Afkar</title><body>hello</body></html>", url)

    monkeypatch.setattr(multi_scraper, "safe_get", fake_safe_get)
    monkeypatch.setattr(multi_scraper, "search_business", _no_search)

    intel = await multi_scraper.gather_all_sources(["https://afkar.example/"])

    report = intel["debug"]["source_reports"][0]
    assert report["status"] == "ok"
    assert report["error"] == ""


async def _no_search(*args, **kwargs):
    return ""


async def test_a_malformed_port_stays_bad_port_and_does_not_become_a_crash():
    """The precise code survives the refusal log.

    `vet_url` refuses a malformed port with `bad_port`, and the line that
    logs that refusal passes the same URL to `_page_for_log`. When the
    helper could raise, the `ValueError` escaped `scrape_website`, the
    aggregator caught it as a bare exception, and a precise `bad_port`
    became a generic `scrape_failed` — the opposite of keeping a closed,
    useful taxonomy in the log. Nothing is fetched here: the port is
    refused before any connection.
    """
    result = await multi_scraper.scrape_website("https://afkar.example:99999/p")

    assert result["error"] == "bad_port"
