"""Build the app, then run python tests/test_timer.py with Playwright Chromium."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest

from playwright.sync_api import expect, sync_playwright


DIST = Path(__file__).resolve().parents[1] / "dist"


class TimerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(3000)
        # Serve only the local build. No dev server or external requests.
        self.page.route("**/*", self.serve)
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.clock = self.page.clock
        self.clock.install(time=start)
        self.clock.pause_at(start + timedelta(seconds=1))
        self.page.goto("http://localhost/")
        self.page.get_by_role("slider").first.press("Home")
        self.check("01:00", 0)

    @staticmethod
    def serve(route):
        name = route.request.url.removeprefix("http://localhost/") or "index.html"
        path = (DIST / name).resolve()
        if path.is_relative_to(DIST) and path.is_file():
            route.fulfill(path=path)
        else:
            route.fulfill(status=404)

    def click(self, label):
        self.page.get_by_role("button", name=label, exact=True).click()

    def check(self, display, rounds):
        expect(self.page.locator(".type-display")).to_have_text(display, timeout=1000)
        expect(self.page.get_by_text(f"已完成 {rounds} 个专注", exact=True)).to_be_visible(timeout=1000)

    def test_delayed_tick_and_visibility_restore(self):
        self.click("开始")
        self.clock.fast_forward(45_000)  # Background throttling: just one timer callback.
        self.check("00:15", 0)
        # A suspended page may get a visibility event before any pending timeout.
        now = self.page.evaluate("Date.now()")
        self.clock.set_system_time(datetime.fromtimestamp(now / 1000 + 25, timezone.utc))
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.page.evaluate("window.dispatchEvent(new Event('pageshow'))")
        self.check("00:00", 1)
        self.clock.fast_forward(60_000)
        self.check("00:00", 1)

    def test_edit_while_running_only_changes_next_round(self):
        self.click("开始")
        self.clock.run_for(2_000)
        self.page.get_by_role("slider").first.press("ArrowRight")
        self.check("00:58", 0)
        self.clock.fast_forward(58_000)
        self.check("00:00", 1)
        self.click("重来")
        self.check("02:00", 1)

    def test_restart_creates_a_full_round(self):
        self.click("开始")
        self.clock.run_for(60_000)
        self.check("00:00", 1)
        self.click("重来")
        self.check("01:00", 1)
        self.clock.run_for(1_000)
        self.check("00:59", 1)
        self.clock.fast_forward(59_000)
        self.check("00:00", 2)

    def test_pause_keeps_subsecond_remainder(self):
        self.click("开始")
        self.clock.run_for(1_750)
        self.click("暂停")
        self.clock.fast_forward(120_000)
        self.check("00:59", 0)
        self.click("开始")
        self.clock.run_for(250)
        self.check("00:58", 0)
        self.clock.fast_forward(58_000)
        self.check("00:00", 1)

    def test_reset_and_breaks_do_not_credit_focus(self):
        self.click("开始")
        self.clock.run_for(1_000)
        self.click("重置")
        self.clock.fast_forward(60_000)
        self.check("01:00", 0)
        self.click("开始")
        for mode, minutes in [("短休", 5), ("长休", 15)]:
            self.click(mode)
            self.click("开始")
            self.clock.fast_forward(minutes * 60_000)
            self.check("00:00", 0)


if __name__ == "__main__":
    unittest.main()
