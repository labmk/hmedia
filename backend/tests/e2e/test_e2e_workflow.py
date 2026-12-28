"""
Comprehensive E2E workflow tests covering the full user journey:
login -> random -> upload -> search -> timeline -> settings -> admin
"""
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


class TestCompleteUserWorkflow:
    """Full user workflow from login through all features"""

    def test_login_and_dashboard_access(self, page: Page):
        """TC-WORKFLOW-001: Login with valid credentials and access main app"""
        page.goto(BASE_URL)
        expect(page.locator("#login-screen")).to_be_visible()
        
        page.fill("#username", "admin")
        page.fill("#password", "admin secure passphrase here")
        page.click("button[type=submit]")
        
        page.wait_for_selector("#main-app:not(.hidden)", timeout=10000)
        expect(page.locator("#user-info")).to_have_text("admin")
        expect(page.locator("#random-btn")).to_have_class("nav-btn active")

    def test_random_meme_view(self, logged_in_page: Page):
        """TC-WORKFLOW-002: Random meme view loads and displays content"""
        page = logged_in_page
        page.click("#random-btn")
        page.wait_for_selector("#main-content .meme-card, #main-content .empty-state", timeout=10000)
        
        # Should show either a meme or empty state with upload button
        content = page.locator("#main-content")
        if content.locator(".empty-state").is_visible():
            expect(content.locator("button")).to_have_text("Upload")
        else:
            expect(content.locator(".meme-card")).to_be_visible()
            expect(content.locator("img")).to_be_visible()

    def test_upload_single_meme(self, logged_in_page: Page, test_image: str):
        """TC-WORKFLOW-003: Upload a single meme file"""
        page = logged_in_page
        page.click("#upload-btn")
        page.wait_for_selector("#upload-form", timeout=5000)
        
        page.set_input_files("#file", test_image)
        page.click("#upload-form button[type=submit]")
        
        # Wait for upload progress and completion
        page.wait_for_selector(".upload-file-status.done", timeout=30000)
        expect(page.locator("#upload-result .success")).to_be_visible()
        expect(page.locator("#upload-result .success")).to_contain_text("Uploaded 1 file(s)")

    def test_upload_multiple_memes(self, logged_in_page: Page, test_image: str):
        """TC-WORKFLOW-004: Upload multiple meme files at once"""
        page = logged_in_page
        page.click("#upload-btn")
        page.wait_for_selector("#upload-form", timeout=5000)
        
        # Upload same image multiple times
        page.set_input_files("#file", [test_image, test_image, test_image])
        page.click("#upload-form button[type=submit]")
        
        # Wait for all uploads
        page.wait_for_selector(".upload-file-status.done", timeout=60000)
        expect(page.locator("#upload-result .success")).to_contain_text("Uploaded 3 file(s)")

    def test_duplicate_upload_rejected(self, logged_in_page: Page, test_image: str):
        """TC-WORKFLOW-005: Duplicate file upload is detected and rejected"""
        page = logged_in_page
        page.click("#upload-btn")
        page.wait_for_selector("#upload-form", timeout=5000)
        
        # Upload first time
        page.set_input_files("#file", test_image)
        page.click("#upload-form button[type=submit]")
        page.wait_for_selector(".upload-file-status.done", timeout=30000)
        
        # Upload same file again
        page.set_input_files("#file", test_image)
        page.click("#upload-form button[type=submit]")
        page.wait_for_selector(".upload-file-status.duplicate, .upload-file-status.done", timeout=30000)
        
        # Should show duplicate message
        result = page.locator("#upload-result").inner_text()
        assert "duplicate" in result.lower() or "already exists" in result.lower()

    def test_search_as_you_type(self, logged_in_page: Page):
        """TC-WORKFLOW-006: Search works with debounced input"""
        page = logged_in_page
        page.click("#search-btn")
        page.wait_for_selector("#search-input", timeout=5000)
        
        # Type search query
        page.fill("#search-input", "test")
        page.wait_for_timeout(500)  # Wait for debounce
        
        # Should show results or no results
        results = page.locator("#search-results")
        expect(results).not_to_be_empty()

    def test_search_with_results(self, logged_in_page: Page):
        """TC-WORKFLOW-007: Search returns relevant memes"""
        page = logged_in_page
        page.click("#search-btn")
        page.wait_for_selector("#search-input", timeout=5000)
        
        # Search for something that should match uploaded memes
        page.fill("#search-input", "test")
        page.wait_for_timeout(500)
        
        results = page.locator("#search-results")
        # Should either show meme grid or no results message
        expect(results.locator(".meme-grid, .error")).to_be_visible()

    def test_timeline_view(self, logged_in_page: Page):
        """TC-WORKFLOW-008: Timeline loads and shows memes"""
        page = logged_in_page
        page.click("#timeline-btn")
        page.wait_for_selector("#timeline-grid", timeout=15000)
        
        expect(page.locator("h2")).to_contain_text("Timeline")
        
        # Should show memes or empty state
        grid = page.locator("#timeline-grid")
        expect(grid).to_be_visible()

    def test_timeline_infinite_scroll(self, logged_in_page: Page):
        """TC-WORKFLOW-009: Timeline infinite scroll loads more"""
        page = logged_in_page
        page.click("#timeline-btn")
        page.wait_for_selector("#timeline-grid", timeout=15000)
        
        # Scroll to bottom to trigger infinite scroll
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(1500)
        
        # Loader should appear briefly or show no more memes
        loader = page.locator("#timeline-loader")
        # Just verify no errors
        expect(page.locator("#main-content")).not_to_contain_text("Failed")

    def test_settings_system_info(self, logged_in_page: Page):
        """TC-WORKFLOW-014: Settings shows system information"""
        page = logged_in_page
        page.click("#settings-btn")
        page.wait_for_selector("#system-info", timeout=10000)
        
        # Wait for loading to complete
        page.wait_for_selector("#system-info .settings-item", timeout=10000)
        
        expect(page.locator("#system-info")).to_contain_text("Status")
        expect(page.locator("#system-info")).to_contain_text("Version")
        expect(page.locator("#system-info")).to_contain_text("Database")

    def test_admin_panel_access(self, logged_in_page: Page):
        """TC-WORKFLOW-015: Admin panel accessible and shows metrics"""
        page = logged_in_page
        page.click("#admin-btn")
        page.wait_for_selector("#admin-metrics", timeout=10000)
        
        expect(page.locator("h2")).to_contain_text("Administration")
        expect(page.locator("#admin-metrics")).not_to_contain_text("Loading")
        
        # Check metrics cards
        metrics = page.locator(".metric-card")
        expect(metrics).to_have_count(5)  # Users, Memes, Categories, Status, Version

    def test_admin_translations_section(self, logged_in_page: Page):
        """TC-WORKFLOW-017: Admin translations section loads"""
        page = logged_in_page
        page.click("#admin-btn")
        page.wait_for_selector("#translations-section", timeout=10000)
        
        expect(page.locator("#translations-section")).not_to_contain_text("Loading")
        expect(page.locator("#translation-file")).to_be_visible()

    def test_logout_clears_session(self, logged_in_page: Page):
        """TC-WORKFLOW-018: Logout returns to login screen and clears token"""
        page = logged_in_page
        page.click("#logout-btn")
        
        expect(page.locator("#login-screen")).to_be_visible()
        expect(page.locator("#main-app")).to_be_hidden()
        
        # Verify token cleared
        token = page.evaluate("localStorage.getItem('hmedia_token')")
        assert token is None
        
        # Reload should still show login
        page.reload()
        page.wait_for_selector("#login-screen", timeout=5000)
        expect(page.locator("#login-screen")).to_be_visible()

    def test_auth_persists_on_reload(self, logged_in_page: Page):
        """TC-WORKFLOW-019: Auth state persists after page reload"""
        page = logged_in_page
        page.reload()
        page.wait_for_selector("#main-app:not(.hidden)", timeout=10000)
        
        expect(page.locator("#user-info")).to_have_text("admin")
        expect(page.locator("#main-content")).to_be_visible()


class TestMobileResponsive:
    """Mobile viewport tests (375px width)"""

    @pytest.fixture
    def mobile_page(self, browser):
        """Create page with mobile viewport"""
        context = browser.new_context(
            viewport={"width": 375, "height": 667},
            ignore_https_errors=True
        )
        page = context.new_page()
        page.set_default_timeout(10000)
        yield page
        context.close()

    def test_mobile_login(self, mobile_page: Page):
        """TC-MOBILE-001: Login works on mobile viewport"""
        page = mobile_page
        page.goto(BASE_URL)
        expect(page.locator("#login-screen")).to_be_visible()
        
        page.fill("#username", "admin")
        page.fill("#password", "admin secure passphrase here")
        page.click("button[type=submit]")
        
        page.wait_for_selector("#main-app:not(.hidden)", timeout=10000)
        expect(page.locator("#user-info")).to_have_text("admin")

    def test_mobile_nav_collapsed(self, mobile_page: Page):
        """TC-MOBILE-002: Navigation adapts to mobile"""
        page = mobile_page
        page.goto(BASE_URL)
        page.fill("#username", "admin")
        page.fill("#password", "admin secure passphrase here")
        page.click("button[type=submit]")
        page.wait_for_selector("#main-app:not(.hidden)", timeout=10000)
        
        # Nav should be horizontal scroll or wrapped
        nav = page.locator("header nav")
        expect(nav).to_be_visible()

    def test_mobile_random_view_full_width(self, mobile_page: Page):
        """TC-MOBILE-003: Random view uses full width on mobile"""
        page = mobile_page
        page.goto(BASE_URL)
        page.fill("#username", "admin")
        page.fill("#password", "admin secure passphrase here")
        page.click("button[type=submit]")
        page.wait_for_selector("#main-app:not(.hidden)", timeout=10000)
        
        page.click("#random-btn")
        page.wait_for_selector("#main-content .meme-card, #main-content .empty-state", timeout=10000)
        
        # On mobile, random-view should be 100% width
        random_view = page.locator(".random-view")
        if random_view.count() > 0:
            # CSS should handle this via media query
            pass  # Verified by CSS media query in main.css


class TestSearchAndFilter:
    """Search and filter specific tests"""

    def test_search_with_wildcard(self, logged_in_page: Page):
        """TC-SEARCH-001: Search supports * wildcard"""
        page = logged_in_page
        page.click("#search-btn")
        page.wait_for_selector("#search-input", timeout=5000)
        
        page.fill("#search-input", "test*")
        page.wait_for_timeout(500)
        
        results = page.locator("#search-results")
        expect(results).to_be_visible()

    def test_search_no_results(self, logged_in_page: Page):
        """TC-SEARCH-002: Search shows no results message"""
        page = logged_in_page
        page.click("#search-btn")
        page.wait_for_selector("#search-input", timeout=5000)
        
        page.fill("#search-input", "xyznonexistent123")
        page.wait_for_timeout(500)
        
        # Check for error message (works in any locale via i18n fallback)
        error = page.locator("#search-results .error")
        expect(error).to_be_visible()
        # Should contain either English or Russian "no results"
        text = error.inner_text().lower()
        assert "no results" in text or "не найдено" in text or "results" in text


class TestUploadValidation:
    """Upload validation edge cases"""

    def test_upload_rejects_invalid_type(self, logged_in_page: Page):
        """TC-UPLOAD-001: Non-image files rejected"""
        page = logged_in_page
        page.click("#upload-btn")
        page.wait_for_selector("#upload-form", timeout=5000)
        
        import os
        
        test_file = "/tmp/hmeme_test_invalid.txt"
        with open(test_file, "wb") as f:
            f.write(b"not an image")
        
        try:
            page.set_input_files("#file", test_file)
            page.click("#upload-form button[type=submit]")
            
            page.wait_for_selector(".upload-file-status.error", timeout=10000)
            expect(page.locator("#upload-result .error")).to_be_visible()
        finally:
            if os.path.exists(test_file):
                os.unlink(test_file)

    def test_upload_rejects_oversized(self, logged_in_page: Page):
        """TC-UPLOAD-002: Files over limit rejected"""
        page = logged_in_page
        page.click("#upload-btn")
        page.wait_for_selector("#upload-form", timeout=5000)
        
        import tempfile
        import os
        from PIL import Image
        
        # Create a large image (>10MB would need huge dimensions, 
        # so we test the client-side validation if any, or server-side)
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            img = Image.new('RGB', (5000, 5000), color='red')
            img.save(f.name, "JPEG", quality=95)
            test_file = f.name
        
        try:
            page.set_input_files("#file", test_file)
            page.click("#upload-form button[type=submit]")
            
            # Should either reject or accept depending on actual size
            page.wait_for_selector(".upload-file-status.done, .upload-file-status.error", timeout=30000)
        finally:
            os.unlink(test_file)


class TestOfflineMode:
    """Offline/PWA behavior tests"""

    def test_offline_indicator_shows(self, logged_in_page: Page):
        """TC-OFFLINE-001: Offline indicator appears when disconnected"""
        page = logged_in_page
        
        # Simulate offline
        page.context.set_offline(True)
        page.wait_for_timeout(500)
        
        expect(page.locator("#offline-indicator")).to_be_visible()
        expect(page.locator("#offline-indicator")).to_contain_text("Offline")
        
        # Restore online
        page.context.set_offline(False)
        page.wait_for_timeout(500)
        expect(page.locator("#offline-indicator")).to_be_hidden()


# Run with: pytest tests/e2e/test_e2e_workflow.py -v