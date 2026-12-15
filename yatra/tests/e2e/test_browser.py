"""Browser tests: the whole journey in real Chrome/Chromium, desktop and phone sizes.

Optional (needs Playwright):  pip install playwright  &&  playwright install chromium
Run:                          python -m pytest tests/e2e -q
The server runs in a background thread with recorded API answers, like the other tests.
Photos and map tiles come from the internet; when they can't load the pages must still work.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

playwright = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent))
import conftest  # noqa: E402

PORT = 5077
BASE = f"http://127.0.0.1:{PORT}"


class SlowReplay(conftest.Replay):
    def __call__(self, request):
        time.sleep(0.1)  # long enough to see the agents work one after another
        return super().__call__(request)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    from werkzeug.serving import make_server

    from app import create_app
    from services import http_client, osm_service, weather_service

    osm_service.NOMINATIM_GAP_SECONDS = 0
    http_client.use_transport(httpx.MockTransport(SlowReplay()))
    original_today = weather_service.today
    weather_service.today = lambda: conftest.TODAY
    app = create_app({"DATABASE_PATH": str(tmp_path_factory.mktemp("e2e") / "e2e.db"), "LEGACY_DATABASE_PATH": None})
    httpd = make_server("127.0.0.1", PORT, app, threaded=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield BASE
    httpd.shutdown()
    http_client.use_transport(None)
    weather_service.today = original_today


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        options = {"args": ["--no-sandbox"]}
        if os.environ.get("CHROME_PATH"):
            options["executable_path"] = os.environ["CHROME_PATH"]
        chromium = p.chromium.launch(**options)
        yield chromium
        chromium.close()


def watch_errors(page):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
    return errors


RECORD_STATES = """
document.addEventListener("DOMContentLoaded", () => {
  window.__states = [];
  new MutationObserver((changes) => changes.forEach((c) => window.__states.push(c.target.dataset.state)))
    .observe(document.body, { subtree: true, attributes: true, attributeFilter: ["data-state"] });
});
"""


@pytest.mark.parametrize("width", [1360, 390], ids=["desktop", "phone"])
def test_full_journey(server, browser, width):
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.add_init_script(RECORD_STATES)
    errors = watch_errors(page)

    page.goto(server + "/")
    page.fill("#home-prompt", "3 days in Jaipur from 10 Dec for 2 people from Ahmedabad, budget 60000, heritage")
    page.click(".prompt-box__submit")
    page.wait_for_url("**/plan/progress/**")
    page.wait_for_function("window.__states && window.__states.filter(s => s === 'completed').length >= 6")
    seen = page.evaluate("window.__states")
    # Each agent went from working to completed, in the order the events arrived.
    assert seen.count("working") >= 5 and seen.index("working") < seen.index("completed")
    page.wait_for_url("**/trips/**", timeout=30000)

    page.wait_for_selector("#trip-map .leaflet-marker-icon")
    assert page.locator("#trip-map .map-pin--sight").count() >= 3
    assert page.locator("#trip-map .map-pin--stay").count() >= 1
    assert page.locator("#trip-map .map-pin--meal").count() >= 3
    # Meals are named places, each with a reason and an OpenStreetMap link.
    meal_titles = page.locator(".stop--meal .stop__title").all_inner_texts()
    assert meal_titles and all(" at " in t for t in meal_titles)
    assert page.locator(".stop--meal a[href*='openstreetmap.org']").count() >= len(meal_titles) - 1
    assert page.locator(".place-card__why").count() >= 3
    # Clicking a sight on the map highlights its card in the itinerary.
    page.locator("#trip-map .map-pin--sight").first.click(force=True)
    page.wait_for_selector(".stop.is-highlighted")
    # The PDF link works.
    pdf_url = page.locator("a:has-text('Download PDF')").get_attribute("href")
    assert page.request.get(server + pdf_url).headers["content-type"] == "application/pdf"
    # Sharing: create a link, open it read-only, turn it off.
    page.click("#share-toggle")
    page.click("#share-on")
    page.wait_for_function("document.querySelector('#share-url').value.includes('/shared/')")
    shared_url = page.input_value("#share-url")
    shared = browser.new_page()
    shared.goto(shared_url)
    assert shared.locator("#change-form").count() == 0 and shared.locator("[data-remove-stop]").count() == 0
    shared.close()
    page.click("#share-off")
    page.click("#confirm-ok")
    page.wait_for_selector("#share-on:not([hidden])")
    assert page.request.get(shared_url).status == 404
    assert page.locator("#budget-donut circle").count() >= 6
    assert page.locator(".period__label").count() >= 3

    title = page.locator("[data-remove-stop]").first.get_attribute("data-remove-stop")
    page.locator("[data-remove-stop]").first.click()
    page.wait_for_selector("#confirm-dialog[open]")
    page.click("#confirm-dialog button[value=cancel]")  # cancelling changes nothing
    assert "/trips/" in page.url
    page.locator("[data-remove-stop]").first.click()
    page.click("#confirm-ok")
    page.wait_for_url("**version=2**", timeout=30000)
    assert page.locator(f'[data-remove-stop="{title}"]').count() == 0

    page.click("#compare-form button")
    page.wait_for_selector("#compare-result .compare")
    assert title in page.inner_text("#compare-result")

    page.click(".assistant-launcher")
    page.fill("#assistant-input", "Will it rain in Jaipur this week?")
    page.press("#assistant-input", "Enter")
    page.wait_for_function("document.querySelector('.message--assistant:last-child').innerText.includes('Forecast')")

    page.goto(server + "/destinations")
    page.wait_for_selector("#explorer-grid .destination-card")
    page.fill("#explorer-search", "raj")
    page.wait_for_function("document.querySelector('#explorer-count').innerText.startsWith('4 ')")
    saved = page.locator('[data-fav][aria-pressed="true"]').count()
    page.locator('[data-fav][aria-pressed="false"]').first.click()
    page.wait_for_function("n => document.querySelectorAll('[data-fav][aria-pressed=true]').length === n", arg=saved + 1)

    page.goto(server + "/trips")
    rows = page.locator(".trip-row").count()
    page.locator("[data-delete-trip]").first.click()
    page.click("#confirm-ok")
    page.wait_for_function(f"document.querySelectorAll('.trip-row').length === {rows - 1}")

    assert not errors, errors
    page.close()


def test_keyboard_and_mobile_navigation(server, browser):
    page = browser.new_page(viewport={"width": 390, "height": 800})
    page.goto(server + "/")
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.className") == "skip-link"
    toggle = page.locator("[data-nav-toggle]")
    toggle.focus()
    page.keyboard.press("Enter")
    assert toggle.get_attribute("aria-expanded") == "true" and page.locator("#site-nav").is_visible()
    page.keyboard.press("Escape")
    assert toggle.get_attribute("aria-expanded") == "false"
    # No sideways scrolling on a phone.
    for path in ["/", "/plan", "/destinations", "/trips"]:
        page.goto(server + path)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), path
    page.close()


def test_planner_validates_before_sending(server, browser):
    page = browser.new_page()
    page.goto(server + "/plan")
    page.click("#planner-submit")
    assert "where you'd like to go" in page.inner_text("#planner-error")
    page.fill("#destination", "Jaipur")
    page.fill("#startDate", "2026-12-12")
    page.fill("#endDate", "2026-12-10")
    page.click("#planner-submit")
    assert "before the start date" in page.inner_text("#planner-error")
    assert "/plan" in page.url and "/progress/" not in page.url
    page.close()


def test_destination_suggestions_and_clarification(server, browser):
    """Search suggestions show state and country; an ambiguous name asks which place, and the
    chosen place is the one planned."""
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    errors = watch_errors(page)
    page.goto(server + "/plan")
    page.fill("#destination", "bomb")
    page.wait_for_selector("#destination-suggestions li")
    first = page.locator("#destination-suggestions li").first.inner_text()
    assert "Mumbai" in first and "Maharashtra, India" in first and "Bombay" in first
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    assert page.input_value("#destination") == "Mumbai"
    assert page.get_attribute("#destination", "data-ref") == "catalog:mumbai"

    page.fill("#destination", "Bilaspur")
    page.fill("#startDate", "2026-12-12")
    page.fill("#endDate", "2026-12-13")
    page.click("#planner-submit")
    page.wait_for_selector("#needs-input:not([hidden])", timeout=30000)
    assert "Which location did you mean?" in page.inner_text("#needs-question")
    choice = page.locator("#needs-options button", has_text="Himachal Pradesh")
    assert choice.count() == 1
    choice.click()
    page.wait_for_url("**/trips/**", timeout=60000)
    assert "Bilaspur, Himachal Pradesh, India" in page.inner_text(".trip-hero__eyebrow")
    assert not errors, errors
    page.close()


@pytest.mark.parametrize("width", [1366, 768, 390])
def test_saved_trip_controls(server, browser, width):
    page = browser.new_page(viewport={"width":width,"height":850})
    errors = watch_errors(page)
    job = page.request.post(server+"/api/trips", data=conftest.BASE_REQUEST).json()
    page.goto(server+"/plan/progress/"+job["jobId"])
    page.wait_for_url("**/trips/**", timeout=60000)
    page.select_option("#map-day","2")
    page.click("#map-list")
    assert "Day 1" not in page.inner_text("#map-places")
    assert "Day 2" in page.inner_text("#map-places")
    page.click("#map-list")
    page.locator(".place-card__map:visible").first.click()
    page.wait_for_selector(".leaflet-popup-content")
    page.fill("#stay-filters input[type=search]", "nomatchxyz")
    assert page.locator("[data-stay]:visible").count()==0
    page.locator("#budget details summary").first.click()
    page.fill("#budget-preview input","4")
    page.click("#budget-preview button")
    page.wait_for_function("document.querySelector('#budget-preview output').textContent.includes('per person')")
    page.click(".assistant-launcher")
    page.click('[data-question="Compare hotels"]')
    page.wait_for_selector("#assistant-messages strong")
    page.fill("#assistant-input","Show me day two")
    page.press("#assistant-input","Enter")
    page.locator("#assistant-messages").get_by_text("Day 2",exact=True).first.wait_for()
    assert page.locator("#assistant-messages").evaluate("el=>el.scrollWidth<=el.clientWidth")
    page.press("#assistant-input","Escape")
    page.click('#edit-plan summary')
    page.select_option("#edit-form select[name=action]","rename")
    page.fill("#edit-form input[name=title]","Winter break")
    page.click("#edit-form button")
    page.wait_for_url("**/trips/*?version=2")
    page.reload()
    assert "Winter break" in page.inner_text("h1")
    assert not errors,errors
    page.close()


def test_booking_dashboard(server, browser):
    page = browser.new_page(viewport={"width":390,"height":850})
    page.set_default_timeout(9000)
    errors = watch_errors(page)
    job = page.request.post(server+"/api/trips", data=conftest.BASE_REQUEST).json()
    page.goto(server+"/plan/progress/"+job["jobId"], wait_until="domcontentloaded")
    page.wait_for_url("**/trips/**", timeout=30000, wait_until="domcontentloaded")
    page.locator("#booking-tabs").get_by_text("Flights", exact=True).click()
    page.click("#booking-list summary")
    page.fill("#booking-list input[type=text]:first-of-type", "XYZ")
    page.click("#booking-list button[type=submit]")
    page.wait_for_selector("#booking-list button.chip", state="attached")
    page.reload(wait_until="domcontentloaded")
    page.locator("#booking-tabs").get_by_text("Saved", exact=True).click()
    page.click("#booking-list summary")
    assert page.locator("#booking-list input[type=text]").first.input_value()=="XYZ"
    assert not errors, errors
    page.close()
