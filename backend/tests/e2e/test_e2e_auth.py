"""
E2E Chromium tests: Authentication flow.
Tests login, registration, logout, and auth state persistence.
"""
import pytest
from playwright.sync_api import Page, expect

from tests.e2e.e2e_config import BASE_URL  # noqa: F401


class TestLogin:
    def test_login_screen_visible(self, page: Page):
        """TC-E2E-AUTH-001: Login screen shows on first visit"""
        page.goto(BASE_URL)
        expect(page.locator("#login-screen")).to_be_visible()
        expect(page.locator("#main-app")).to_be_hidden()

    def test_login_with_valid_credentials(self, page: Page):
        """TC-E2E-AUTH-002: Login with admin passphrase succeeds"""
        page.goto(BASE_URL)
        page.fill("#username", "admin")
        page.fill("#password", "admin secure passphrase here")
        page.click("button[type=submit]")
        page.wait_for_selector("#main-app:not(.hidden)", timeout=5000)
        expect(page.locator("#user-info")).to_have_text("admin")

    def test_login_with_wrong_password(self, page: Page):
        """TC-E2E-AUTH-003: Login with wrong password shows error"""
        page.goto(BASE_URL)
        page.fill("#username", "admin")
        page.fill("#password", "wrong password passphrase")
        page.click("button[type=submit]")
        expect(page.locator("#login-error")).to_be_visible()
        expect(page.locator("#login-error")).to_contain_text("username or password")

    def test_login_with_empty_fields(self, page: Page):
        """TC-E2E-AUTH-004: Empty form submission is blocked by browser"""
        page.goto(BASE_URL)
        # The form has required attributes, so submit should be blocked
        page.click("button[type=submit]")
        expect(page.locator("#login-screen")).to_be_visible()

    def test_login_persists_on_reload(self, logged_in_page: Page):
        """TC-E2E-AUTH-005: Auth persists after page reload"""
        logged_in_page.reload()
        logged_in_page.wait_for_selector("#main-app:not(.hidden)", timeout=5000)
        expect(logged_in_page.locator("#user-info")).to_have_text("admin")


class TestRegister:
    def test_register_screen_toggle(self, page: Page):
        """TC-E2E-AUTH-006: Can toggle to register screen"""
        page.goto(BASE_URL)
        page.click("#show-register")
        expect(page.locator("#register-screen")).to_be_visible()
        expect(page.locator("#login-screen")).to_be_hidden()

    def test_register_and_login(self, page: Page):
        """TC-E2E-AUTH-007: Register new user and auto-login"""
        page.goto(BASE_URL)
        page.click("#show-register")
        page.fill("#reg-username", "e2euser")
        page.fill("#reg-email", "e2e@test.com")
        page.fill("#reg-password", "e2e user passphrase here")
        page.click("#register-form button[type=submit]")
        page.wait_for_selector("#main-app:not(.hidden)", timeout=5000)
        expect(page.locator("#user-info")).to_have_text("e2euser")

    def test_register_duplicate_username(self, page: Page):
        """TC-E2E-AUTH-008: Register with existing username fails"""
        page.goto(BASE_URL)
        page.click("#show-register")
        page.fill("#reg-username", "admin")
        page.fill("#reg-email", "unique@test.com")
        page.fill("#reg-password", "another valid passphrase")
        page.click("#register-form button[type=submit]")
        expect(page.locator("#register-error")).to_be_visible()
        expect(page.locator("#register-error")).to_contain_text("already")

    def test_toggle_back_to_login(self, page: Page):
        """TC-E2E-AUTH-009: Can toggle back to login screen"""
        page.goto(BASE_URL)
        page.click("#show-register")
        expect(page.locator("#register-screen")).to_be_visible()
        page.click("#show-login")
        expect(page.locator("#login-screen")).to_be_visible()
        expect(page.locator("#register-screen")).to_be_hidden()


class TestLogout:
    def test_logout_shows_login_screen(self, logged_in_page: Page):
        """TC-E2E-AUTH-010: Logout returns to login screen"""
        logged_in_page.click("#logout-btn")
        expect(logged_in_page.locator("#login-screen")).to_be_visible()
        expect(logged_in_page.locator("#main-app")).to_be_hidden()

    def test_logout_clears_token(self, logged_in_page: Page):
        """TC-E2E-AUTH-011: Logout clears stored token"""
        logged_in_page.click("#logout-btn")
        token = logged_in_page.evaluate("localStorage.getItem('hmedia_token')")
        assert token is None

    def test_cannot_access_after_logout(self, logged_in_page: Page):
        """TC-E2E-AUTH-012: After logout, navigating to app shows login"""
        logged_in_page.click("#logout-btn")
        logged_in_page.reload()
        expect(logged_in_page.locator("#login-screen")).to_be_visible()
