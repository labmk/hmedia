"""
E2E Chromium tests: Navigation between views.
Tests nav buttons, URL hash routing, and view rendering.
"""
import re
import pytest
from playwright.sync_api import Page, expect

from tests.e2e.e2e_config import BASE_URL  # noqa: F401


class TestNavigation:
    def test_random_view_by_default(self, logged_in_page: Page):
        """TC-E2E-NAV-001: Default view is random"""
        expect(logged_in_page.locator("#random-btn")).to_have_class(re.compile(r"active"))

    def test_click_search_opens_search_view(self, logged_in_page: Page):
        """TC-E2E-NAV-002: Click Search button opens search view"""
        logged_in_page.click("#search-btn")
        expect(logged_in_page.locator("#search-input")).to_be_visible()
        expect(logged_in_page.locator("#search-btn")).to_have_class(re.compile(r"active"))

    def test_click_timeline_opens_timeline(self, logged_in_page: Page):
        """TC-E2E-NAV-003: Click Timeline opens timeline view"""
        logged_in_page.click("#timeline-btn")
        expect(logged_in_page.locator("#timeline-loader")).to_be_visible()

    def test_click_upload_opens_upload_form(self, logged_in_page: Page):
        """TC-E2E-NAV-005: Click Upload opens upload form"""
        logged_in_page.click("#upload-btn")
        expect(logged_in_page.locator("#upload-form")).to_be_visible()

    def test_click_settings_opens_settings(self, logged_in_page: Page):
        """TC-E2E-NAV-006: Click Settings opens settings page"""
        logged_in_page.click("#settings-btn")
        expect(logged_in_page.locator(".settings-page")).to_be_visible()

    def test_url_hash_updates(self, logged_in_page: Page):
        """TC-E2E-NAV-007: URL hash updates when navigating"""
        logged_in_page.click("#search-btn")
        expect(logged_in_page).to_have_url(re.compile(r"#search"))

    def test_browser_back_navigates(self, logged_in_page: Page):
        """TC-E2E-NAV-008: Browser back button navigates correctly"""
        logged_in_page.click("#search-btn")
        logged_in_page.click("#timeline-btn")
        logged_in_page.go_back()
        expect(logged_in_page.locator("#search-input")).to_be_visible()

    def test_nav_buttons_highlight_active(self, logged_in_page: Page):
        """TC-E2E-NAV-009: Active nav button has .active class"""
        logged_in_page.click("#upload-btn")
        expect(logged_in_page.locator("#upload-btn")).to_have_class(re.compile(r"active"))
        expect(logged_in_page.locator("#random-btn")).not_to_have_class(re.compile(r"active"))

    def test_unauthenticated_user_blocked(self, page: Page):
        """TC-E2E-NAV-010: Unauthenticated user sees login, not main app"""
        page.goto(BASE_URL)
        expect(page.locator("#login-screen")).to_be_visible()
        expect(page.locator("#main-app")).to_be_hidden()
