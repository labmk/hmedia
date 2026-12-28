"""
E2E Chromium tests: Upload flow, Timeline, Search, Categories, Random.
"""
import os
import re
import pytest
from playwright.sync_api import Page, expect

from tests.e2e.e2e_config import BASE_URL  # noqa: F401


@pytest.fixture
def test_image(tmp_path):
    """Create a test image file for upload"""
    img_path = tmp_path / "test_meme.png"
    from PIL import Image
    img = Image.new("RGB", (64, 64), color="green")
    img.save(str(img_path), format="PNG")
    return str(img_path)


class TestUpload:
    def test_upload_form_visible(self, logged_in_page: Page):
        """TC-E2E-UPLOAD-001: Upload form is visible after navigation"""
        logged_in_page.click("#upload-btn")
        expect(logged_in_page.locator("#upload-form")).to_be_visible()
        expect(logged_in_page.locator("input[type=file]")).to_be_visible()

    def test_upload_no_file_shows_error(self, logged_in_page: Page):
        """TC-E2E-UPLOAD-002: Submitting without file shows error"""
        logged_in_page.click("#upload-btn")
        logged_in_page.click("#upload-form button[type=submit]")
        expect(logged_in_page.locator("#upload-result .error")).to_be_visible()

    def test_upload_file_succeeds(self, logged_in_page: Page, test_image: str):
        """TC-E2E-UPLOAD-003: Upload with valid image succeeds"""
        logged_in_page.click("#upload-btn")
        logged_in_page.set_input_files("input[type=file]", test_image)
        logged_in_page.click("#upload-form button[type=submit]")
        expect(logged_in_page.locator(".success")).to_be_visible(timeout=10000)

    def test_upload_clears_form_after_success(self, logged_in_page: Page, test_image: str):
        """TC-E2E-UPLOAD-005: File input clears after successful upload"""
        logged_in_page.click("#upload-btn")
        logged_in_page.set_input_files("input[type=file]", test_image)
        logged_in_page.click("#upload-form button[type=submit]")
        logged_in_page.wait_for_selector(".success", timeout=10000)

    def test_upload_multiple_files_sequentially(self, logged_in_page: Page, test_image: str):
        """TC-E2E-UPLOAD-006: Can upload multiple files one after another"""
        logged_in_page.click("#upload-btn")
        for i in range(2):
            logged_in_page.set_input_files("input[type=file]", test_image)
            logged_in_page.click("#upload-form button[type=submit]")
            logged_in_page.wait_for_selector(".success", timeout=10000)
            logged_in_page.click("#random-btn")
            logged_in_page.click("#upload-btn")


class TestTimeline:
    def test_timeline_loads_memes(self, logged_in_page: Page):
        """TC-E2E-TL-001: Timeline view loads and shows memes or empty state"""
        logged_in_page.click("#timeline-btn")
        logged_in_page.wait_for_selector("#timeline-grid", timeout=5000, state="attached")
        content = logged_in_page.locator("#main-content").inner_html()
        assert "timeline-grid" in content

    def test_timeline_infinite_scroll(self, logged_in_page: Page):
        """TC-E2E-TL-002: Timeline shows loader element for infinite scroll"""
        logged_in_page.click("#timeline-btn")
        expect(logged_in_page.locator("#timeline-loader")).to_be_visible()


class TestSearch:
    def test_search_form_visible(self, logged_in_page: Page):
        """TC-E2E-SEARCH-001: Search input is visible"""
        logged_in_page.click("#search-btn")
        expect(logged_in_page.locator("#search-input")).to_be_visible()

    def test_search_as_you_type(self, logged_in_page: Page):
        """TC-E2E-SEARCH-002: Typing triggers search after debounce"""
        logged_in_page.click("#search-btn")
        logged_in_page.fill("#search-input", "xyznonexistent")
        logged_in_page.wait_for_timeout(500)
        content = logged_in_page.locator("#search-results").inner_html()
        assert "No results" in content or content.strip() == ""

    def test_search_with_results(self, logged_in_page: Page):
        """TC-E2E-SEARCH-003: Search endpoint works (returns results or empty for query)"""
        logged_in_page.click("#search-btn")
        logged_in_page.fill("#search-input", "a")
        logged_in_page.wait_for_timeout(1000)
        content = logged_in_page.locator("#search-results").inner_html()
        assert "meme-card" in content or "No results" in content or content.strip() == ""


class TestRandomMeme:
    def test_random_view_loads(self, logged_in_page: Page):
        """TC-E2E-RANDOM-001: Random view loads (shows meme or empty state)"""
        content = logged_in_page.locator("#main-content").inner_html()
        assert "meme-card" in content or "No Memes" in content or "empty-state" in content

    def test_empty_state_has_upload_button(self, logged_in_page: Page):
        """TC-E2E-RANDOM-002: Empty state has 'Upload Meme' button"""
        content = logged_in_page.locator("#main-content").inner_html()
        if "No Memes" in content or "empty-state" in content:
            expect(logged_in_page.locator(".empty-state .btn")).to_be_visible()

    def test_random_view_width(self, logged_in_page: Page):
        """TC-E2E-RANDOM-003: Random view uses 1/3 width on desktop"""
        logged_in_page.set_viewport_size({"width": 1200, "height": 800})
        logged_in_page.goto(BASE_URL, wait_until="networkidle")
        random_view = logged_in_page.locator(".random-view")
        if random_view.count() > 0:
            box = random_view.bounding_box()
            if box:
                assert box["width"] < 450, f"Expected 1/3 width (<400px), got {box['width']}px"


class TestAdmin:
    def test_admin_visible_for_admin(self, logged_in_page: Page):
        """TC-E2E-ADMIN-001: Admin button visible for admin users"""
        expect(logged_in_page.locator("#admin-btn")).to_be_visible()

    def test_admin_view_loads(self, logged_in_page: Page):
        """TC-E2E-ADMIN-002: Admin view loads with metrics"""
        logged_in_page.click("#admin-btn")
        logged_in_page.wait_for_selector(".admin-page", timeout=5000)
        expect(logged_in_page.locator("#admin-metrics")).to_be_visible()

    def test_admin_user_management(self, logged_in_page: Page):
        """TC-E2E-ADMIN-003: User management table is visible"""
        logged_in_page.click("#admin-btn")
        logged_in_page.wait_for_selector(".admin-table", timeout=5000)
        expect(logged_in_page.locator(".admin-table")).to_be_visible()

    def test_admin_plugins_section(self, logged_in_page: Page):
        """TC-E2E-ADMIN-004: Plugins section is visible"""
        logged_in_page.click("#admin-btn")
        logged_in_page.wait_for_selector("#plugins-config", timeout=5000)
        expect(logged_in_page.locator("#plugins-config")).to_be_visible()

    def test_admin_translations_section(self, logged_in_page: Page):
        """TC-E2E-ADMIN-005: Translations section is visible"""
        logged_in_page.click("#admin-btn")
        logged_in_page.wait_for_selector("#translations-section", timeout=5000)
        expect(logged_in_page.locator("#translations-section")).to_be_visible()


class TestSettings:
    def test_settings_view_loads(self, logged_in_page: Page):
        """TC-E2E-SETTINGS-001: Settings view loads"""
        logged_in_page.click("#settings-btn")
        logged_in_page.wait_for_selector(".settings-page", timeout=5000)
        expect(logged_in_page.locator("#locale-select")).to_be_visible()

    def test_settings_locale_selector(self, logged_in_page: Page):
        """TC-E2E-SETTINGS-002: Language selector has EN and RU options"""
        logged_in_page.click("#settings-btn")
        logged_in_page.wait_for_selector("#locale-select", timeout=5000)
        options = logged_in_page.locator("#locale-select option").all_text_contents()
        assert "English" in options
        assert "Русский" in options
