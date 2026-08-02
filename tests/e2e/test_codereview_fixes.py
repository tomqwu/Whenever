"""E2E tests for the codereview fixes: CSV formula-injection neutralization,
share links opened mid-stream taking over the in-flight search, null-stops
card meta, and the booking-link scheme guard."""

import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import app as appmod


def _post(url, body):
    """HTTP POST with JSON body; returns (status_code, response_bytes)."""
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


# ---------------------------------------------------------------------------
# CSV formula injection (CWE-1236): a client-controlled city name that starts
# with a formula trigger must arrive neutralized in the downloaded CSV.
# ---------------------------------------------------------------------------

def test_csv_export_neutralizes_formula_city_end_to_end(live_server):
    payload = {
        "origin": "YYZ",
        "destinations": [{"city": '=HYPERLINK("http://evil.example","x")',
                          "iata": "PVG"}],
        "dep_dates": ["2026-12-12"], "ret_dates": ["2027-01-04"],
    }
    status, body = _post(f"{live_server}/api/export/csv", payload)
    assert status == 200
    text = body.decode("utf-8")
    # Neutralized with the standard leading quote; the raw formula must not
    # appear at the start of any CSV field.
    assert "'=HYPERLINK(" in text
    assert '\n=HYPERLINK(' not in text
    assert not text.startswith("=")


def test_csv_export_plain_city_not_prefixed(live_server):
    payload = {
        "origin": "YYZ",
        "destinations": [{"city": "Shanghai", "iata": "PVG"}],
        "dep_dates": ["2026-12-12"], "ret_dates": ["2027-01-04"],
    }
    status, body = _post(f"{live_server}/api/export/csv", payload)
    assert status == 200
    assert "Shanghai" in body.decode("utf-8")
    assert "'Shanghai" not in body.decode("utf-8")


# ---------------------------------------------------------------------------
# Malformed request bodies must 400 end-to-end (not 500).
# ---------------------------------------------------------------------------

def test_search_malformed_body_400_end_to_end(live_server):
    status, body = _post(f"{live_server}/api/search", {
        "origin": "YYZ",
        "destinations": ["PVG"],  # bare string, not an object
        "dep_dates": ["2026-12-12"], "ret_dates": ["2027-01-04"],
    })
    assert status == 400
    assert b"error" in body


# ---------------------------------------------------------------------------
# Share link opened while a search is streaming: the incoming share must take
# over (abort the stream, run the shared search) instead of being silently
# dropped and having its URL overwritten by the old search's done handler.
# ---------------------------------------------------------------------------

def test_share_link_mid_stream_takes_over(live_server, page, monkeypatch):
    release = threading.Event()

    def gated_fare(*a, **k):
        # Block every cell until the test releases, keeping search A's stream
        # in flight while the share link for search B arrives.
        release.wait(timeout=10)
        return {"cheapest_cad": 8000, "stops": 1, "nonstop_cad": None,
                "source": "test", "book": "https://example.com/book",
                "duration_min": 875}

    monkeypatch.setattr(appmod, "get_fare", gated_fare)

    page.goto(live_server)
    page.wait_for_selector("#depCode")

    # Start search A (Toronto -> China seed city) — cells now blocked on the gate.
    page.click("#loadCities")
    page.wait_for_selector(".chip")
    chip = page.query_selector(".chip:not(.hint):not(.on)")
    chip.click()
    page.wait_for_selector(".chip.on")
    page.click("#run")
    page.wait_for_function("() => document.getElementById('run').disabled")

    # While A is streaming, open a share link for search B (Vancouver -> Tokyo).
    share_b = {
        "depCity": "Vancouver", "depCode": "YVR", "country": "Japan",
        "cities": [{"city": "Tokyo", "iata": "NRT"}],
        "adults": 2, "child_ages": [], "families": 1,
        "dep_start": "2026-12-12", "dep_span": 2,
        "ret_start": "2027-01-04", "ret_span": 2,
        "nonstop_threshold": 25,
    }
    hash_b = "#s=" + urllib.parse.quote(json.dumps(share_b))
    page.evaluate("h => { location.hash = h; }", hash_b)

    # B's restore must have taken over the form even while A streamed.
    page.wait_for_function("() => document.getElementById('depCode').value === 'YVR'")

    # Let all (A's abandoned + B's) fare calls finish.
    release.set()

    # B's search completes: its summary card renders and the URL hash encodes
    # B's state — NOT rewritten back to A's by A's stale done handler.
    page.wait_for_selector("#summary .card")
    page.wait_for_selector("#copyLink:not([disabled])")
    summary_text = page.inner_text("#summary")
    assert "Tokyo" in summary_text
    final_hash = page.evaluate("() => decodeURIComponent(location.hash)")
    assert '"depCode": "YVR"' in final_hash or '"depCode":"YVR"' in final_hash
    assert "NRT" in final_hash
    # The takeover search's finally re-enabled the run button.
    page.wait_for_function("() => !document.getElementById('run').disabled")


# ---------------------------------------------------------------------------
# Priced fare with unknown stop count: the summary card must omit the stops
# segment, never render the literal "null stop(s)".
# ---------------------------------------------------------------------------

def test_card_meta_omits_null_stops(live_server, page, monkeypatch):
    monkeypatch.setattr(appmod, "get_fare", lambda *a, **k: {
        "cheapest_cad": 8000, "stops": None, "nonstop_cad": None,
        "source": "test", "book": "https://example.com/book",
        "duration_min": 875,
    })

    page.goto(live_server)
    page.click("#loadCities")
    page.wait_for_selector(".chip")
    page.query_selector(".chip:not(.hint):not(.on)").click()
    page.wait_for_selector(".chip.on")
    page.click("#run")

    page.wait_for_selector("#summary .card")
    page.wait_for_function(
        "() => document.getElementById('card-meta-0') && "
        "document.getElementById('card-meta-0').textContent.includes('→')"
    )
    meta_text = page.inner_text("#card-meta-0")
    assert "null" not in meta_text
    assert "→" in meta_text  # the date segment still renders


# ---------------------------------------------------------------------------
# Booking-link scheme guard: a non-http(s) book URL renders the price as plain
# text, never as a clickable javascript: link.
# ---------------------------------------------------------------------------

def test_cell_price_not_linked_for_bad_book_scheme(live_server, page, monkeypatch):
    monkeypatch.setattr(appmod, "get_fare", lambda *a, **k: {
        "cheapest_cad": 8000, "stops": 1, "nonstop_cad": None,
        "source": "test", "book": "javascript:alert(1)",
        "duration_min": 875,
    })

    page.goto(live_server)
    page.click("#loadCities")
    page.wait_for_selector(".chip")
    page.query_selector(".chip:not(.hint):not(.on)").click()
    page.wait_for_selector(".chip.on")
    page.click("#run")

    page.wait_for_selector("#summary .card")
    page.wait_for_function("() => document.querySelector('td .price') !== null")
    # The price renders, but never as an anchor with a javascript: href.
    assert page.query_selector("td a.price") is None
    assert page.query_selector("td span.price") is not None
    price_text = page.inner_text("td span.price")
    assert "8,000" in price_text
