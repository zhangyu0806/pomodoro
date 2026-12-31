"""Build the app, then run with Playwright. POMODORO_BROWSER defaults to chromium."""

from base64 import b64encode
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import unittest

from playwright.sync_api import expect, sync_playwright


DIST = Path(__file__).resolve().parents[1] / "dist"
# Isolate mocked assets from loopback services. Real service workers are tested separately.
BASE = "http://pomodoro.test/"


class BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        engine = os.environ.get("POMODORO_BROWSER", "chromium")
        cls.browser = getattr(cls.playwright, engine).launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        context = self.browser.new_context(timezone_id="Asia/Taipei")
        self.addCleanup(context.close)
        self.page = context.new_page()
        self.page.set_default_timeout(3000)
        # Serve only the local build. No dev server or external requests.
        context.route("**/*", lambda route: self.serve(route, BASE))
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.clock = self.page.clock
        self.clock.install(time=start)
        self.clock.pause_at(start + timedelta(seconds=1))
        self.page.goto(BASE)
        self.page.get_by_role("slider").first.press("Home")
        self.check("01:00", 0)

    @staticmethod
    def serve(route, base):
        if not route.request.url.startswith(base):
            route.abort()
            return
        name = route.request.url.removeprefix(base) or "index.html"
        path = (DIST / name).resolve()
        if path.is_relative_to(DIST) and path.is_file():
            route.fulfill(path=path)
        else:
            route.fulfill(status=404)

    def click(self, label):
        self.page.get_by_role("button", name=label, exact=True).click()

    def check(self, display, rounds):
        expect(self.page.locator(".type-display")).to_have_text(display, timeout=1000)
        expect(self.page.get_by_text(f"累计 {rounds} 轮", exact=True)).to_be_visible(timeout=1000)

    def check_today(self, rounds, minutes):
        text = f"今日专注 {rounds} 轮 · {minutes} 分钟"
        expect(self.page.get_by_text(text, exact=True)).to_be_visible(timeout=1000)


class TimerTest(BrowserTest):
    def test_subdirectory_loads_only_available_local_assets(self):
        base = BASE + "pomodoro/"
        requests, errors = [], []
        self.page.route("**/*", lambda route: self.serve(route, base))
        self.page.on("request", lambda request: requests.append(request.url))
        self.page.on("response", lambda response: errors.append(response.url) if response.status >= 400 else None)
        self.page.goto(base)
        self.check("01:00", 0)
        self.page.evaluate("document.fonts.ready")
        self.assertTrue(any(url.endswith(".css") for url in requests))
        self.assertEqual([url for url in requests if not url.startswith(base)], [])
        self.assertEqual(errors, [])
        for url in requests:
            if url.endswith(".woff2"):
                self.assertTrue((DIST / url.removeprefix(base)).is_file())

    def test_credit_only_completed_focus_minutes_at_the_original_duration(self):
        self.check_today(0, 0)
        self.click("开始")
        self.page.get_by_role("slider").first.press("ArrowRight")
        self.clock.fast_forward(60_000)
        self.check_today(1, 1)
        self.click("开始短休")
        self.clock.fast_forward(300_000)
        self.check_today(1, 1)
        self.click("开始专注")
        self.clock.fast_forward(45_000)
        self.click("暂停")
        self.clock.fast_forward(120_000)
        self.check_today(1, 1)
        self.click("继续")
        self.clock.fast_forward(75_000)
        self.check_today(2, 3)
        self.click("重置")
        self.page.reload()
        self.check("02:00", 2)
        self.check_today(2, 3)

    def test_next_callback_sees_the_completed_round_and_new_day_together(self):
        self.clock.set_system_time(datetime(2026, 12, 31, 15, 59, tzinfo=timezone.utc))
        self.click("开始")
        for seconds, status in [(60, "专注已完成"), (300, "短休已结束")]:
            self.clock.fast_forward((seconds - 1) * 1000)
            expect(self.page.get_by_role("timer")).to_have_text("00:01")
            # Queue another observer after the timer's final scheduled tick.
            run = self.page.evaluate("""() => {
                const read = () => JSON.parse(localStorage.getItem('pomodoro:v1'));
                window.atDeadline = null;
                setTimeout(() => {
                    const {timer, completedRun} = read();
                    window.atDeadline = [
                        document.title, document.querySelector('[role=timer]').textContent,
                        document.querySelector('[role=status]').textContent,
                        document.body.innerText.includes('今日专注 1 轮 · 1 分钟'),
                        timer.rounds, timer.daily?.day, timer.deadline, completedRun,
                    ];
                }, 1000);
                return read().timer.runId;
            }""")
            self.clock.fast_forward(1000)
            self.assertEqual(self.page.evaluate("atDeadline"), [
                status + " · 番茄钟", "00:00", status, True, 1, "2027-1-1", None, run,
            ])
            if seconds == 60:
                self.click("开始短休")

    def test_cross_midnight_and_paused_day_rollover(self):
        # 23:58:30 in Taipei. First focus ends today, second ends tomorrow.
        self.clock.set_system_time(datetime(2026, 1, 1, 15, 58, 30, tzinfo=timezone.utc))
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.check_today(1, 1)
        self.click("重来")
        self.clock.fast_forward(30_000)
        self.check("00:30", 1)
        self.check_today(0, 0)
        self.clock.fast_forward(30_000)
        self.check("00:00", 2)
        self.check_today(1, 1)
        self.click("重来")
        self.clock.fast_forward(5_000)
        self.click("暂停")
        self.clock.fast_forward(24 * 60 * 60_000)
        self.check("00:55", 2)
        self.check_today(0, 0)

    def test_opening_week_before_wake_callback_checks_deadline_and_local_day(self):
        evening = datetime(2026, 1, 1, 15, 58, 30, tzinfo=timezone.utc)
        self.clock.set_system_time(evening)
        self.click("开始")
        self.clock.fast_forward(18_000)
        self.check("00:42", 0)
        # Wake after midnight and open history before any queued callback.
        self.clock.set_system_time(evening + timedelta(hours=8))
        self.click("近 7 天")
        self.check("00:00", 1)
        self.check_today(0, 0)
        self.assertEqual(self.week_rows()[:2], [["2026-01-02", 0, 0], ["2026-01-01", 1, 1]])
        self.click("近 7 天")
        self.clock.set_system_time(evening + timedelta(days=8))
        self.click("近 7 天")
        self.assertEqual(self.week_rows()[0], ["2026-01-09", 0, 0])
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 0 轮 · 0 分钟")
        self.clock.fast_forward(89_999)
        self.assertEqual(self.week_rows()[0], ["2026-01-09", 0, 0])
        self.clock.fast_forward(1)
        # React may commit after the timer callback. Keep the clock fixed at midnight.
        expect(self.page.locator("table time").first).to_have_attribute("datetime", "2026-01-10")
        midnight = evening + timedelta(days=8, seconds=90)
        self.assertEqual(self.page.evaluate("Date.now()"), int(midnight.timestamp() * 1000))
        self.assertEqual(self.week_rows()[0], ["2026-01-10", 0, 0])
        self.page.reload()
        self.check("00:00", 1)

    def test_duration_change_before_wake_callback_credits_original_day_and_duration(self):
        evening = datetime(2026, 12, 31, 15, 58, 30, tzinfo=timezone.utc)
        self.clock.set_system_time(evening)
        self.click("开始")
        self.click("近 7 天")
        self.clock.fast_forward(18_000)
        self.clock.set_system_time(evening + timedelta(hours=8))
        self.page.get_by_role("slider", name="专注时长").press("ArrowRight")
        self.check("00:00", 1)
        self.check_today(0, 0)
        self.assertEqual(self.week_rows()[:2], [["2027-01-01", 0, 0], ["2026-12-31", 1, 1]])
        self.page.reload()
        self.check("00:00", 1)
        self.click("重来")
        self.check("02:00", 1)

    def test_idle_actions_update_the_calendar_before_midnight_callbacks(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.check_today(1, 1)
        self.click("近 7 天")
        for day, action in enumerate(("重置", "短休", "恢复默认时长"), start=2):
            self.clock.set_system_time(datetime(2026, 1, day, tzinfo=timezone.utc))
            self.click(action)
            self.check_today(0, 0)
            self.assertEqual(self.week_rows()[0], [f"2026-01-{day:02}", 0, 0])
            self.assertEqual(self.week_rows()[day - 1], ["2026-01-01", 1, 1])

    def test_review_just_before_midnight_reschedules_a_paused_timer_after_sleep(self):
        self.click("开始")
        self.clock.fast_forward(12_250)
        self.click("暂停")
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.clock.set_system_time(datetime(2026, 1, 1, 15, 59, 59, tzinfo=timezone.utc))
        self.click("近 7 天")
        self.clock.fast_forward(999)
        self.assertEqual(self.week_rows()[0], ["2026-01-01", 0, 0])
        self.clock.fast_forward(1)
        expect(self.page.locator("table time").first).to_have_attribute("datetime", "2026-01-02")
        self.assertEqual(self.week_rows()[0], ["2026-01-02", 0, 0])
        self.check("00:48", 0)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.click("继续")
        self.clock.fast_forward(47_750)
        self.check_today(1, 1)

    def test_reopen_after_midnight_credits_yesterdays_deadline_only_once(self):
        self.clock.set_system_time(datetime(2026, 1, 1, 15, 58, 30, tzinfo=timezone.utc))
        self.click("开始")
        self.page.goto("about:blank")
        self.clock.fast_forward(180_000)
        self.page.goto(BASE)
        self.check("00:00", 1)
        self.check_today(0, 0)
        self.page.reload()
        self.check("00:00", 1)
        self.click("重来")
        self.clock.fast_forward(60_000)
        self.check("00:00", 2)
        self.check_today(1, 1)

    def test_old_or_invalid_daily_totals_do_not_erase_lifetime_count(self):
        for daily in [None, {"day": "2026-1-1", "rounds": 5, "minutes": -3}]:
            self.page.evaluate("""daily => {
                const save = JSON.parse(localStorage.getItem('pomodoro:v1'));
                save.timer.rounds = 7;
                if (daily) save.timer.daily = daily;
                else delete save.timer.daily;
                localStorage.setItem('pomodoro:v1', JSON.stringify(save));
            }""", daily)
            self.page.reload()
            self.check("01:00", 7)
            self.check_today(0, 0)
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.check("00:00", 8)
        self.check_today(1, 1)

    def week_rows(self):
        return self.page.get_by_role("table").locator("tbody tr").evaluate_all("""rows => rows.map(row => [
            row.querySelector("time").dateTime, Number(row.cells[1].textContent),
            parseInt(row.cells[2].textContent, 10)
        ])""")

    def test_history_preserves_legacy_day_and_ignores_unknown_lifetime_dates(self):
        self.page.evaluate("""() => {
            const save = JSON.parse(localStorage.getItem("pomodoro:v1"));
            save.timer.rounds = 30;
            save.timer.daily = {day: "2025-12-31", rounds: 2, minutes: 35};
            save.timer.remainingMs = 45000;
            save.timer.paused = true;
            save.durations.short = 9;
            localStorage.setItem("pomodoro:v1", JSON.stringify(save));
        }""")
        self.page.reload()
        self.check("00:45", 30)
        expect(self.page.get_by_role("table")).to_be_hidden()
        self.click("近 7 天")
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 2 轮 · 35 分钟")
        self.assertEqual(self.week_rows()[1], ["2025-12-31", 2, 35])
        self.click("继续")
        self.clock.fast_forward(45_000)
        self.check("00:00", 31)
        self.click("开始短休")
        self.check("09:00", 31)
        self.page.reload()
        self.click("近 7 天")
        self.assertEqual(self.week_rows()[:2], [["2026-01-01", 1, 1], ["2025-12-31", 2, 35]])
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 3 轮 · 36 分钟")
        self.click("近 7 天")
        expect(self.page.get_by_role("table")).to_be_hidden()

    def test_history_groups_by_deadline_across_midnight_and_days_away(self):
        self.clock.set_system_time(datetime(2026, 1, 9, 15, 58, tzinfo=timezone.utc))
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.check("00:00", 1)
        self.click("重来")  # This round ends exactly at midnight on January 10.
        self.page.goto("about:blank")
        self.clock.fast_forward(2 * 86_400_000 + 60_000)
        self.page.goto(BASE)
        self.check("00:00", 2)
        self.check_today(0, 0)
        self.click("近 7 天")
        self.assertEqual(self.week_rows()[:4], [
            ["2026-01-12", 0, 0], ["2026-01-11", 0, 0],
            ["2026-01-10", 1, 1], ["2026-01-09", 1, 1],
        ])
        other = self.page.context.new_page()
        other.goto(BASE)
        other.get_by_role("button", name="重来").click()
        expect(self.page.get_by_role("button", name="暂停")).to_be_visible()
        self.clock.fast_forward(60_000)
        self.check("00:00", 3)
        self.assertEqual(self.week_rows()[0], ["2026-01-12", 1, 1])
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 3 轮 · 3 分钟")

    def test_review_of_sparse_days_keeps_week_totals_separate_and_omits_unknown_minutes(self):
        self.page.evaluate("""() => {
            const saved = JSON.parse(localStorage.getItem("pomodoro:v1"));
            saved.timer.rounds = 12;
            saved.timer.daily = {day: "2026-1-1", rounds: 2, minutes: 40};
            saved.timer.history = [
                {day: "2025-12-26", rounds: 1, minutes: 30},
                {day: "2025-12-18", rounds: 3, minutes: 75},
                {day: "2025-2-9", rounds: 2, minutes: 45},
            ];
            localStorage.setItem("pomodoro:v1", JSON.stringify(saved));
        }""")
        self.page.reload()
        before = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.click("近 7 天")
        panel = self.page.locator("#focus-history")
        outside = panel.get_by_role("list", name="近 7 天以外的记录")
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 3 轮 · 70 分钟")
        self.assertEqual(len(self.week_rows()), 7)
        expect(outside.get_by_role("listitem")).to_have_count(2)
        expect(outside.locator('time[datetime="2025-12-18"]')).to_be_visible()
        expect(outside).to_contain_text("3 轮 · 75 分钟")
        expect(outside.locator('time[datetime="2025-02-09"]')).to_be_visible()
        expect(panel).to_contain_text("4 轮没有日期明细")
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.page.evaluate("document.documentElement.style.fontSize = '200%'")
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), 320)
        self.clock.fast_forward(86_400_000)
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 2 轮 · 40 分钟")
        expect(outside.get_by_role("listitem")).to_have_count(3)
        expect(outside.locator('time[datetime="2025-12-26"]')).to_be_visible()
        expect(panel).to_contain_text("4 轮没有日期明细")
        self.click("近 7 天")
        expect(panel).to_be_hidden()
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), before)

    def test_review_after_clock_rollback_keeps_the_future_record_separate(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.click("近 7 天")
        outside = self.page.get_by_role("list", name="近 7 天以外的记录")
        expect(outside).to_have_count(0)
        self.clock.set_system_time(datetime(2025, 12, 31, 15, 0, tzinfo=timezone.utc))
        self.page.evaluate("dispatchEvent(new Event('focus'))")
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 0 轮 · 0 分钟")
        expect(outside.locator('time[datetime="2026-01-01"]')).to_be_visible()
        expect(outside).to_contain_text("1 轮 · 1 分钟")
        self.clock.fast_forward(3_600_000)
        expect(outside).to_have_count(0)
        self.check_today(1, 1)
        self.check("00:00", 1)

    def test_week_rolls_forward_without_losing_the_lifetime_count(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.click("近 7 天")
        for n in range(1, 10):
            if n > 1:
                self.clock.fast_forward(86_400_000 - 60_000)
            self.click("开始" if n == 1 else "重来")
            self.clock.fast_forward(60_000)
            self.check("00:00", n)
        self.assertEqual(self.week_rows(), [[f"2026-01-{d:02}", 1, 1] for d in range(9, 2, -1)])
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), 320)
        self.page.reload()
        self.check("00:00", 9)
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.history.length"), 6)
        self.click("近 7 天")
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 7 轮 · 7 分钟")

    def test_corrupt_history_entries_do_not_duplicate_or_replace_valid_days(self):
        self.page.evaluate("""() => {
            const save = JSON.parse(localStorage.getItem("pomodoro:v1"));
            save.timer.rounds = 5;
            save.timer.daily = {day:"2026-1-1", rounds:1, minutes:20};
            save.timer.history = [
                null, {day:"2026-1-1", rounds:1, minutes:20},
                {day:"2025-12-32", rounds:1, minutes:4},
                {day:"2025-12-31", rounds:2, minutes:-1},
                {day:"2025-12-30", rounds:3, minutes:35},
                {day:"2025-12-29", rounds:3, minutes:40},
            ];
            localStorage.setItem("pomodoro:v1", JSON.stringify(save));
        }""")
        self.page.reload()
        self.check("01:00", 5)
        self.click("近 7 天")
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 4 轮 · 55 分钟")
        self.assertEqual(self.week_rows()[2], ["2025-12-30", 3, 35])

    def test_date_line_change_refreshes_today_with_the_same_midnight_timestamp(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.click("近 7 天")
        self.assertEqual(self.week_rows()[0], ["2026-01-01", 1, 1])
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        midnight = self.page.evaluate("new Date().setHours(0, 0, 0, 0)")
        # Model two zones exactly one day apart. The local calendar moves
        # forward a day, but the instant of local midnight stays the same.
        self.page.evaluate("""() => {
            const Original = Date;
            window.Date = class extends Original {
                constructor(...args) {
                    super(...args);
                    Object.setPrototypeOf(this, new.target.prototype);  // Playwright returns a native Date.
                    if (args.length < 2) super.setDate(super.getDate() + 1);
                }
                setHours(...args) { return super.setHours(...args) - 86400000; }
            };
            window.dispatchEvent(new Event('focus'));
        }""")
        self.assertEqual(self.page.evaluate("new Date().setHours(0, 0, 0, 0)"), midnight)
        self.check_today(0, 0)
        self.assertEqual(self.week_rows()[:2], [["2026-01-02", 0, 0], ["2026-01-01", 1, 1]])
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_week_uses_calendar_days_across_daylight_saving(self):
        context = self.browser.new_context(timezone_id="America/New_York")
        self.addCleanup(context.close)
        context.route("**/*", lambda route: self.serve(route, BASE))
        page = context.new_page()
        # March 8 has only 23 hours in this time zone.
        page.clock.install(time=datetime(2026, 3, 9, 4, 5, tzinfo=timezone.utc))
        page.goto(BASE)
        page.get_by_role("button", name="近 7 天").click()
        dates = page.locator("#focus-history time").evaluate_all("els => els.map(el => el.dateTime)")
        self.assertEqual(dates, [f"2026-03-{day:02}" for day in range(9, 2, -1)])

    def test_local_finish_time_tracks_midnight_pause_and_the_current_round(self):
        self.clock.set_system_time(datetime(2026, 12, 31, 15, 59, 30, tzinfo=timezone.utc))
        timer = self.page.get_by_role("timer")
        finish = self.page.locator("#finish-time")
        expect(finish).to_have_count(0)
        self.click("开始")
        expect(finish).to_have_text("明天约 00:00 结束")
        expect(finish).to_have_attribute("datetime", "2026-12-31T16:00:30.000Z")
        expect(timer).to_have_accessible_description("明天约 00:00 结束")
        expect(self.page.get_by_role("button", name="暂停")).to_have_accessible_description("明天约 00:00 结束")
        self.page.get_by_role("slider").first.press("End")
        expect(finish).to_have_text("明天约 00:00 结束")
        self.page.reload()
        expect(finish).to_have_text("明天约 00:00 结束")
        self.clock.fast_forward(30_000)
        expect(finish).to_have_text("约 00:00 结束")
        self.click("暂停")
        expect(finish).to_have_count(0)
        expect(timer).to_have_accessible_description("")
        self.clock.fast_forward(100_000)
        self.click("继续")
        expect(finish).to_have_text("约 00:02 结束")
        self.clock.fast_forward(30_000)
        self.check_today(1, 1)
        expect(finish).to_have_count(0)
        self.click("开始短休")
        expect(finish).to_have_text("约 00:07 结束")
        self.click("重置")
        expect(finish).to_have_count(0)

    def test_finish_time_uses_the_corrected_deadline_after_rollback(self):
        self.click("开始")
        expect(self.page.locator("#finish-time")).to_have_text("约 08:01 结束")
        self.clock.fast_forward(12_789)
        self.rewind_clock()
        self.page.evaluate("dispatchEvent(new Event('focus'))")
        self.check("00:48", 0)
        expect(self.page.locator("#finish-time")).to_have_text("约 08:00 结束")
        self.page.reload()
        expect(self.page.locator("#finish-time")).to_have_attribute("datetime", "2026-01-01T00:00:31.000Z")
        self.clock.fast_forward(47_211)
        self.check("00:00", 1)
        expect(self.page.locator("#finish-time")).to_have_count(0)

    def test_finish_time_fits_the_ring_with_large_text_and_short_windows(self):
        self.clock.set_system_time(datetime(2026, 1, 1, 15, 59, 30, tzinfo=timezone.utc))
        self.click("开始")
        finish = self.page.locator("#finish-time")
        for width, height, size in ((320, 568, 200), (480, 260, 100), (568, 320, 100), (640, 360, 125)):
            self.page.set_viewport_size({"width": width, "height": height})
            self.page.evaluate("s => document.documentElement.style.fontSize = s + '%'", size)
            self.page.evaluate("window.scrollTo(0, 0)")
            expect(finish).to_be_in_viewport(ratio=1)
            inside = finish.evaluate("""node => {
                const face = node.parentElement.getBoundingClientRect();
                const text = node.getBoundingClientRect();
                const timer = node.parentElement.querySelector('[role=timer]').getBoundingClientRect();
                const radius = face.width / 2;
                const dy = face.top + radius - text.top;
                return text.bottom <= timer.top && [text.left, text.right].every(x =>
                    Math.hypot(x - face.left - radius, dy) <= radius);
            }""")
            self.assertTrue(inside, (width, height, size))

    def test_title_and_live_status_follow_transitions_only(self):
        status = self.page.get_by_role("status")
        expect(status).to_have_text("专注", timeout=1000)
        expect(status).to_have_attribute("aria-live", "polite")
        expect(status).to_have_attribute("aria-atomic", "true")
        expect(self.page.get_by_role("timer", name="专注剩余时间")).to_have_attribute("aria-live", "off")
        self.click("开始")
        expect(self.page).to_have_title("01:00 专注中 · 番茄钟")
        expect(status).to_have_text("专注中")
        self.clock.run_for(250)
        self.click("暂停")
        expect(self.page).to_have_title("01:00 专注已暂停 · 番茄钟")
        self.clock.fast_forward(90_000)
        self.page.reload()
        expect(status).to_have_text("专注已暂停")
        self.click("继续")
        expect(status).to_have_text("专注中")
        status.evaluate("""node => {
            window.updates = [];
            new MutationObserver(() => updates.push(node.textContent))
                .observe(node, {subtree: true, childList: true, characterData: true});
        }""")
        self.clock.run_for(2_000)
        expect(self.page).to_have_title("00:58 专注中 · 番茄钟")
        self.clock.fast_forward(57_750)
        self.check("00:00", 1)
        expect(self.page).to_have_title("专注已完成 · 番茄钟")
        self.page.evaluate("window.dispatchEvent(new Event('pageshow'))")
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.assertEqual(self.page.evaluate("updates"), ["专注已完成"])
        self.click("重来")
        expect(self.page).to_have_title("01:00 专注中 · 番茄钟")
        self.click("重置")
        expect(status).to_have_text("专注")
        expect(self.page).to_have_title("01:00 专注 · 番茄钟")

    @staticmethod
    def watch_completion(page):
        page.evaluate("""() => {
            window.notices = [];
            window.attend = (visible, focused) => {
                Object.defineProperty(document, "visibilityState", {
                    configurable: true, value: visible ? "visible" : "hidden",
                });
                document.hasFocus = () => focused;
                document.dispatchEvent(new Event("visibilitychange"));
                window.dispatchEvent(new Event(focused ? "focus" : "blur"));
            };
            new MutationObserver(records => {
                const regions = new Set(records.map(({ target }) =>
                    (target.parentElement && target.nodeType === 3 ? target.parentElement : target)
                        .closest('[aria-live]')));
                for (const region of regions) {
                    if (region?.getAttribute('aria-live') === 'polite' &&
                        /专注已完成|短休已结束|长休已结束/.test(region.textContent)) {
                        notices.push(region.textContent);
                    }
                }
            }).observe(document.body, {subtree: true, childList: true, characterData: true});
        }""")

    def test_only_the_foreground_page_announces_each_finished_round(self):
        self.page.get_by_role("slider", name="短休时长").press("Home")
        other = self.page.context.new_page()
        other.goto(BASE)
        for page in (self.page, other):
            self.watch_completion(page)
        self.click("开始")
        expect(other.get_by_role("status")).to_have_text("专注中")
        self.page.evaluate("attend(true, false)")
        other.evaluate("attend(true, true)")
        self.clock.fast_forward(60_000)
        for page in (self.page, other):
            expect(page.get_by_role("status")).to_have_text("专注已完成")
            expect(page).to_have_title("专注已完成 · 番茄钟")
        other.wait_for_function("notices.length === 1", polling=20)
        self.assertIn("短休", other.evaluate("notices[0]"))
        self.page.evaluate("attend(true, true)")
        self.assertEqual(self.page.evaluate("notices"), [])
        self.click("开始短休")
        expect(other.get_by_role("status")).to_have_text("短休中")
        for page in (self.page, other):
            page.evaluate("attend(false, false)")
        self.clock.fast_forward(60_000)
        for page in (self.page, other):
            expect(page.get_by_role("status")).to_have_text("短休已结束")
            expect(page).to_have_title("短休已结束 · 番茄钟")
        self.assertEqual(self.page.evaluate("notices"), [])
        self.assertEqual(len(other.evaluate("notices")), 1)
        self.page.evaluate("attend(true, true)")
        self.page.wait_for_function("notices.length === 1", polling=20)
        self.assertIn("短休已结束", self.page.evaluate("notices[0]"))
        for page in (other, self.page):
            page.evaluate("attend(true, true); dispatchEvent(new Event('pageshow'))")
        self.check_today(1, 1)
        self.assertEqual(len(other.evaluate("notices")), 1)
        self.assertEqual(len(self.page.evaluate("notices")), 1)

    def test_simultaneous_wakeups_claim_one_notice_even_after_a_hidden_reload(self):
        self.watch_completion(self.page)
        self.click("开始")
        self.page.evaluate("attend(false, false)")
        self.clock.fast_forward(60_000)
        self.check("00:00", 1)
        self.assertEqual(self.page.evaluate("notices"), [])
        other = self.page.context.new_page()
        for page in (self.page, other):
            page.add_init_script("document.hasFocus = () => false")
            page.goto(BASE)
            self.watch_completion(page)
            expect(page.get_by_role("status")).to_have_text("专注已完成")
        for page in (self.page, other):
            page.evaluate("attend(true, true)")
        for page in (other, self.page):
            page.wait_for_function("localStorage.getItem('pomodoro:announced') !== null")
            page.evaluate("dispatchEvent(new Event('focus'))")
        notices = self.page.evaluate("notices") + other.evaluate("notices")
        self.assertEqual(notices, ["专注已完成。可以开始短休。"])
        self.check_today(1, 1)

    def hold_notice_database(self, retry=False):
        # A queued upgrade can hold later opens without sending them a blocked event.
        self.page.evaluate("""retry => new Promise((resolve, reject) => {
            const name = 'pomodoro:announced' + (retry ? ':retry' : '');
            const suffix = retry ? 'Retry' : '';
            const first = indexedDB.open(name, 1);
            first.onupgradeneeded = () => first.result.createObjectStore('runs');
            first.onerror = () => reject(first.error);
            first.onsuccess = () => {
                window['releaseNotice' + suffix] = () => first.result.close();
                const upgrade = indexedDB.open(name, 2);
                upgrade.onblocked = () => resolve();
                upgrade.onupgradeneeded = () => upgrade.transaction.abort();
                upgrade.onerror = () => { window['released' + suffix] = true; };
            };
        })""", retry)

    def test_return_to_pending_window_reclaims_notice_when_both_databases_are_waiting(self):
        self.hold_notice_database()
        self.hold_notice_database(retry=True)
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        for page in (self.page, other):
            self.watch_completion(page)
            page.evaluate("attend(false, false)")
        self.clock.fast_forward(60_000)
        for page in (self.page, other):
            expect(page.get_by_role("status")).to_have_text("专注已完成")
            self.assertEqual(page.evaluate("notices"), [])

        self.page.evaluate("attend(true, true)")
        self.clock.run_for(155)
        self.page.evaluate("attend(false, false)")
        other.evaluate("attend(true, true)")
        self.clock.run_for(250)
        other.evaluate("attend(false, false)")
        self.page.evaluate("attend(true, true)")
        self.clock.run_for(3_000)
        # Let the browser paint without advancing its simulated timers.
        expect(self.page.locator('[aria-live=polite]').filter(has_text="专注已完成")).to_have_count(1)
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。"])
        self.assertEqual(other.evaluate("notices"), [])
        self.clock.run_for(12_000)
        self.page.evaluate("releaseNoticeRetry(); releaseNotice()")
        self.page.wait_for_function("window.released && window.releasedRetry")
        other.evaluate("attend(true, true)")
        self.clock.run_for(3_000)
        self.assertEqual(len(self.page.evaluate("notices")), 1)
        self.assertEqual(other.evaluate("notices"), [])
        self.check_today(1, 1)

    def test_reminder_returns_to_a_waiting_foreground_window_after_its_timeout(self):
        self.check_reminder_handoff()

    def test_window_leaving_last_does_not_return_the_notice_to_a_hidden_window(self):
        self.check_reminder_handoff(third=True)

    def test_waiting_window_rechecks_a_missed_handoff_without_another_focus_event(self):
        self.check_reminder_handoff(miss_storage=True)

    def test_waiting_window_can_announce_when_the_released_ticket_no_longer_fits(self):
        self.check_reminder_handoff(quota=True)

    def test_refocused_window_rechecks_a_second_missed_handoff(self):
        self.check_reminder_handoff(miss_storage=True, refocus=True)

    def test_refocused_window_rechecks_a_second_missed_handoff_at_quota(self):
        self.check_reminder_handoff(miss_storage=True, refocus=True, quota=True)

    def check_reminder_handoff(self, third=False, miss_storage=False, quota=False, refocus=False):
        self.hold_notice_database()
        self.hold_notice_database(retry=True)
        self.click("开始")
        pages = [self.page]
        for _ in range(2 if third else 1):
            other = self.page.context.new_page()
            other.goto(BASE)
            pages.append(other)
        for page in pages:
            self.watch_completion(page)
            page.evaluate("""() => {
                Object.defineProperty(navigator, 'locks', { value: undefined });
                attend(false, false);
            }""")
        self.clock.fast_forward(60_000)
        for page in pages:
            expect(page.get_by_role("status")).to_have_text("专注已完成")
        if miss_storage:
            self.page.evaluate("addEventListener('storage', e => e.stopImmediatePropagation(), true)")
        self.page.evaluate("attend(true, true)")
        self.clock.run_for(950 if refocus else 520)
        pages[1].evaluate("attend(true, true)")
        if third:
            self.clock.run_for(150)
            pages[2].evaluate("attend(true, true)")
            self.clock.run_for(170)
            pages[1].evaluate("attend(false, false)")
            self.clock.run_for(370)
        elif refocus:
            # The first standby check ran at 1700 ms. Both tabs lose focus
            # and return, then the second leaves just after the next check.
            self.clock.run_for(760)
            self.page.evaluate("attend(false, false)")
            self.clock.run_for(20)
            pages[1].evaluate("attend(false, false)")
            self.clock.run_for(30)
            self.page.evaluate("attend(true, true)")
            self.clock.run_for(30)
            pages[1].evaluate("attend(true, true)")
            self.clock.run_for(100)
        else:
            self.clock.run_for(690)
        self.assertEqual(self.page.evaluate("notices"), [])
        if quota:
            # The database upgrade is still queued. The short receipt fits
            # after the other tab leaves, but a new nomination does not.
            self.page.evaluate("""() => {
                const put = Storage.prototype.setItem;
                window.denied = 0;
                Storage.prototype.setItem = function(k, v) {
                    if (k === 'pomodoro:announced:pending' && v.includes('/')) {
                        denied++;
                        throw new DOMException('full', 'QuotaExceededError');
                    }
                    put.call(this, k, v);
                };
            }""")
        pages[-1].evaluate("attend(false, false)")
        self.clock.run_for(1_110 if refocus else 1_790)
        if quota:
            self.assertGreater(self.page.evaluate("denied"), 0)
        expect(self.page.locator('[aria-live=polite]').filter(has_text="专注已完成")).to_have_count(1)
        self.clock.run_for(12_000)
        self.page.evaluate("releaseNoticeRetry(); releaseNotice()")
        self.page.wait_for_function("window.released && window.releasedRetry")
        for page in pages[1:]:
            page.evaluate("attend(true, true)")
        self.clock.run_for(3_000)
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。"])
        for page in pages[1:]:
            self.assertEqual(page.evaluate("notices"), [])
        self.check_today(1, 1)

    def test_lock_holders_do_not_both_speak_before_the_announcement_write_propagates(self):
        self.hold_notice_database()
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        pages = (self.page, other)
        for page in pages:
            self.watch_completion(page)
            page.evaluate("""() => {
                // The browser grants the lock before the previous window's
                // last write reaches this process. Both saw the nominations.
                const get = Storage.prototype.getItem;
                Storage.prototype.getItem = function(key) {
                    if (key === 'pomodoro:announced' && !window.synced) return null;
                    return get.call(this, key);
                };
                Object.defineProperty(navigator, 'locks', { value: {
                    request: async (name, options, acquired) => acquired()
                } });
                attend(false, false);
            }""")
        self.clock.fast_forward(60_000)
        for page in pages:
            expect(page.get_by_role("status")).to_have_text("专注已完成")
            page.evaluate("attend(true, true)")
            self.clock.run_for(50)
        self.clock.run_for(2_900)
        for page in pages:
            page.evaluate("window.synced = true")
        self.page.evaluate("releaseNotice()")
        self.page.wait_for_function("window.released")
        self.clock.run_for(2_000)
        self.assertEqual(sum((page.evaluate("notices") for page in pages), []), ["专注已完成。可以开始短休。"])
        self.check_today(1, 1)

    def test_editing_next_duration_does_not_keep_restarting_a_blocked_notice(self):
        self.hold_notice_database()
        self.hold_notice_database(retry=True)
        self.watch_completion(self.page)
        self.page.evaluate("""() => {
            Object.defineProperty(navigator, 'locks', { value: undefined });
            attend(true, true);
        }""")
        self.click("开始")
        self.clock.fast_forward(60_000)
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        slider = self.page.get_by_role("slider", name="短休时长")
        for _ in range(5):
            self.clock.run_for(450)
            slider.press("ArrowRight")
        self.clock.run_for(750)
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。"])
        expect(slider).to_have_value("10")
        self.page.evaluate("releaseNoticeRetry(); releaseNotice()")
        self.page.wait_for_function("window.released && window.releasedRetry")
        self.clock.run_for(12_000)
        self.assertEqual(len(self.page.evaluate("notices")), 1)
        self.check_today(1, 1)

    def test_standby_catches_a_late_missed_release_before_the_second_timeout(self):
        self.check_late_handoff()

    def test_closed_nominee_cannot_keep_a_notice_even_if_pagehide_is_missing(self):
        self.check_late_handoff(close=True)

    def test_known_nominee_closing_allows_an_exclusive_nonblocking_recheck(self):
        self.check_late_handoff(close=True, receive=True)

    def test_closed_nominee_without_web_locks_does_not_silence_the_remaining_window(self):
        self.check_late_handoff(close=True, receive=True, locks="missing")

    def test_denied_lock_does_not_leave_a_notice_in_a_closed_window(self):
        self.check_late_handoff(close=True, receive=True, locks="denied")

    def test_a_slow_queued_lock_does_not_delay_an_abandoned_notice(self):
        self.check_late_handoff(close=True, receive=True, locks="slow")

    def check_late_handoff(self, close=False, receive=False, locks="available"):
        self.hold_notice_database()
        self.hold_notice_database(retry=True)
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        for page in (self.page, other):
            self.watch_completion(page)
            page.evaluate("""locks => {
                Object.defineProperty(navigator, 'locks', { value: locks === 'missing' ? undefined : {
                    request: async (name, options, acquired) => acquired()
                } });
                attend(false, false);
            }""", locks)
        self.clock.fast_forward(60_000)
        for page in (self.page, other):
            expect(page.get_by_role("status")).to_have_text("专注已完成")
        self.page.evaluate("""([receive, locks]) => {
            const slot = 'pomodoro:announced:pending';
            addEventListener('storage', e => {
                if (e.key !== slot) return;
                if (receive) window.sawOwner = true;
                else e.stopImmediatePropagation();
            }, true);
            if (receive && locks !== 'missing') {
                navigator.locks.request = async (name, options, acquired) => {
                    if (options.ifAvailable) {
                        if (options.signal) throw new DOMException('Invalid options', 'NotSupportedError');
                        window.verifiedOwner = true;
                    } else if (locks === 'slow') {
                        await new Promise(resolve => setTimeout(resolve, 900));
                    }
                    if (locks === 'denied') throw new DOMException('Denied', 'SecurityError');
                    return acquired({ name });
                };
            }
            const get = Storage.prototype.getItem;
            window.slotReads = 0;
            Storage.prototype.getItem = function(key) {
                if (key === slot) ++window.slotReads;
                return get.call(this, key);
            };
            attend(true, true);
        }""", [receive, locks])
        self.clock.run_for(950)
        other.evaluate("attend(true, true)")
        if receive:
            self.page.wait_for_function("window.sawOwner")
        self.clock.run_for(955)
        for page in (self.page, other):
            self.assertEqual(page.evaluate("notices"), [])
        if close:
            # Simulate a tab being discarded before it can release its ticket.
            other.evaluate("""() => {
                const set = Storage.prototype.setItem;
                Storage.prototype.setItem = function(key, value) {
                    if (key !== 'pomodoro:announced:pending') set.call(this, key, value);
                };
            }""")
            other.close()
        else:
            other.evaluate("attend(false, false)")
        self.clock.run_for(1_095)
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。"])
        if locks == "missing":
            self.assertTrue(self.page.evaluate("navigator.locks === undefined"))
        elif receive:
            self.assertTrue(self.page.evaluate("window.verifiedOwner"))
        reads = self.page.evaluate("slotReads")
        self.clock.run_for(12_000)
        self.assertEqual(self.page.evaluate("slotReads"), reads)
        self.page.evaluate("releaseNoticeRetry(); releaseNotice()")
        self.page.wait_for_function("window.released && window.releasedRetry")
        self.clock.run_for(3_000)
        self.assertEqual(len(self.page.evaluate("notices")), 1)
        if not close:
            self.assertEqual(other.evaluate("notices"), [])
        self.check_today(1, 1)

    def test_a_stalled_browser_lock_cannot_hold_the_last_notice_indefinitely(self):
        self.hold_notice_database()
        self.hold_notice_database(retry=True)
        self.watch_completion(self.page)
        self.page.evaluate("""() => {
            attend(true, true);
            Object.defineProperty(navigator, 'locks', { value: {
                request(name, { signal }) {
                    window.waitingForLock = name;
                    return new Promise((_, reject) => {
                        signal.addEventListener('abort', () => {
                            window.waitingForLock = null;
                            reject(signal.reason);
                        });
                    });
                }
            } });
        }""")
        self.click("开始")
        self.clock.fast_forward(60_000)
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.clock.run_for(1_200)
        self.assertEqual(self.page.evaluate("window.waitingForLock"), "pomodoro:announced")
        self.clock.run_for(1_800)
        self.assertIsNone(self.page.evaluate("window.waitingForLock"))
        expect(self.page.locator('[aria-live=polite]').filter(has_text="专注已完成")).to_have_count(1)
        self.page.evaluate("releaseNoticeRetry(); releaseNotice()")
        self.page.wait_for_function("window.released && window.releasedRetry")
        self.clock.run_for(3_000)
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。"])
        self.check_today(1, 1)

    def test_waiting_database_does_not_delay_an_offscreen_notice_or_replay_after_release(self):
        self.hold_notice_database()
        self.page.set_viewport_size({"width": 375, "height": 667})
        self.watch_completion(self.page)
        self.page.evaluate("attend(true, true)")
        self.click("开始")
        self.page.locator("summary").click()
        self.click("粘贴备份")
        field = self.page.get_by_role("textbox", name="粘贴备份内容")
        field.fill("draft")
        field.evaluate("el => el.scrollIntoView({block: 'center'})")
        expect(self.page.get_by_role("status")).not_to_be_in_viewport()
        self.clock.fast_forward(60_000)
        # Wait for the completion render to register its fallback before
        # advancing the browser's simulated timers.
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.clock.run_for(2_000)
        self.check_today(1, 1)
        expect(self.page.get_by_role("button", name="专注已完成，回到计时")).to_be_in_viewport(ratio=1)
        expect(field).to_be_focused()
        expect(field).to_have_value("draft")
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。"])
        self.page.evaluate("releaseNotice()")
        self.page.wait_for_function("window.released")
        self.page.evaluate("attend(false, false); attend(true, true)")
        self.clock.run_for(2_000)
        self.assertEqual(len(self.page.evaluate("notices")), 1)
        self.page.reload()
        expect(self.page.locator('[aria-live=polite]').filter(has_text="专注已完成")).to_have_count(0)

    def test_delayed_notice_rechecks_the_foreground_and_the_current_round(self):
        self.hold_notice_database()
        self.watch_completion(self.page)
        self.page.evaluate("attend(true, true)")
        self.click("开始")
        self.clock.fast_forward(60_000)
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.page.evaluate("attend(false, false)")
        self.clock.run_for(2_000)
        self.assertEqual(self.page.evaluate("notices"), [])
        self.page.evaluate("attend(true, true)")
        self.click("开始短休")
        self.clock.run_for(2_000)
        self.page.evaluate("releaseNotice()")
        self.page.wait_for_function("window.released")
        self.assertEqual(self.page.evaluate("notices"), [])
        self.check("04:58", 1)

    def test_failed_completion_cannot_announce_over_a_new_break_after_missed_events(self):
        self.check_failed_completion_notice(next_round=True)

    def test_failed_completion_still_announces_after_another_page_saved_the_same_round(self):
        self.check_failed_completion_notice(next_round=False)

    def check_failed_completion_notice(self, next_round):
        self.hold_notice_database()
        self.hold_notice_database(retry=True)
        self.watch_completion(self.page)
        self.page.evaluate("attend(true, true)")
        self.click("开始")
        self.page.evaluate("""() => {
            for (const event of ['storage', 'focus', 'visibilitychange', 'pageshow']) {
                addEventListener(event, e => e.stopImmediatePropagation(), true);
            }
            const put = Storage.prototype.setItem;
            Storage.prototype.setItem = function(k, v) {
                if (k === 'pomodoro:v1') throw new DOMException('full', 'QuotaExceededError');
                put.call(this, k, v);
            };
        }""")
        self.clock.fast_forward(60_000)
        self.check_today(1, 1)
        expect(self.page.get_by_role("note")).to_be_visible()
        self.assertEqual(self.page.evaluate("notices"), [])
        other = self.page.context.new_page()
        other.add_init_script("document.hasFocus = () => false")
        other.goto(BASE)
        expect(other.get_by_role("status")).to_have_text("专注已完成")
        if next_round:
            other.get_by_role("button", name="开始短休").click()
            expect(other.get_by_role("status")).to_have_text("短休中")
        else:
            other.get_by_role("slider", name="长休时长").press("ArrowRight")
        self.clock.run_for(3_000)
        expected = [] if next_round else ["专注已完成。可以开始短休。"]
        self.assertEqual(self.page.evaluate("notices"), expected)
        expect(self.page.get_by_role("status")).to_have_text("短休中" if next_round else "专注已完成")
        if not next_round:
            expect(self.page.get_by_role("slider", name="长休时长")).to_have_value("16")
        self.page.evaluate("releaseNotice(); releaseNoticeRetry()")
        self.page.wait_for_function("window.released && window.releasedRetry")
        self.clock.run_for(12_000)
        self.assertEqual(self.page.evaluate("notices"), expected)
        self.check_today(1, 1)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"),
                         other.evaluate("localStorage.getItem('pomodoro:v1')"))

    def test_one_of_three_windows_can_leave_while_reminders_are_waiting(self):
        self.hold_notice_database()
        self.click("开始")
        pages = [self.page]
        for _ in range(2):
            other = self.page.context.new_page()
            other.goto(BASE)
            pages.append(other)
        for page in pages:
            expect(page.get_by_role("status")).to_have_text("专注中")
            self.watch_completion(page)
            page.evaluate("attend(true, true)")
        self.clock.fast_forward(60_000)
        for page in pages:
            expect(page.get_by_role("status")).to_have_text("专注已完成")
        pages[1].evaluate("attend(false, false)")
        self.clock.run_for(1_900)
        self.page.wait_for_function("localStorage.getItem('pomodoro:announced') !== null", polling=20)

        def notices():
            return [text for page in pages for text in page.evaluate("notices")]

        self.assertEqual(pages[1].evaluate("notices"), [])
        self.assertEqual(notices(), ["专注已完成。可以开始短休。"])
        self.page.evaluate("releaseNotice()")
        self.page.wait_for_function("window.released")
        for page in pages:
            page.evaluate("attend(true, true)")
        self.clock.run_for(2_000)
        self.assertEqual(len(notices()), 1)
        self.check_today(1, 1)

    def test_full_storage_can_reuse_the_notice_ticket_when_the_database_is_unavailable(self):
        self.check_notice_handoff_at_capacity(full=True)

    def test_database_claim_is_visible_to_a_window_missing_the_last_notice_write(self):
        self.check_notice_handoff_at_capacity(full=False)

    def check_notice_handoff_at_capacity(self, full):
        self.page.get_by_role("slider", name="短休时长").press("Home")
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        for page in (self.page, other):
            self.watch_completion(page)
            page.evaluate("""([full, second]) => {
                // A shorter value fits in the existing ticket even when
                // the separate last-announcement key can't be created.
                if (full || second) indexedDB.open = () => { throw new Error("unavailable"); };
                const key = "pomodoro:announced";
                const get = Storage.prototype.getItem;
                const put = Storage.prototype.setItem;
                Storage.prototype.setItem = function(k, v) {
                    if (full && k === key) throw new DOMException("full", "QuotaExceededError");
                    put.call(this, k, v);
                };
                Storage.prototype.getItem = function(k) {
                    if (second && k === key) return null;
                    return get.call(this, k);
                };
                attend(false, false);
            }""", [full, page is other])
        self.clock.fast_forward(60_000)
        for page in (self.page, other):
            expect(page.get_by_role("status")).to_have_text("专注已完成")
        self.page.evaluate("attend(true, true)")
        self.page.wait_for_function("notices.length === 1", polling=20)
        self.page.evaluate("attend(false, false)")
        other.evaluate("attend(true, true)")
        self.clock.run_for(3_000)
        self.assertEqual(other.evaluate("notices"), [])
        other.get_by_role("button", name="开始短休").click()
        expect(self.page.get_by_role("status")).to_have_text("短休中")
        self.clock.fast_forward(60_000)
        other.wait_for_function("notices.length === 1", polling=20)
        self.assertEqual(other.evaluate("notices"), ["短休已结束。可以开始专注。"])
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。"])
        self.check_today(1, 1)

    def complete_with_retry_receipt(self):
        self.hold_notice_database()
        self.watch_completion(self.page)
        self.page.evaluate("attend(true, true)")
        self.page.get_by_role("slider", name="短休时长").press("Home")
        self.click("开始")
        self.page.evaluate("""() => {
            Storage.prototype.setItem = () => { throw new DOMException("full", "QuotaExceededError"); };
        }""")
        self.clock.fast_forward(60_000)
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.clock.run_for(1_000)
        self.page.wait_for_function("notices.length === 1", polling=20)
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。"])
        self.assertIsNone(self.page.evaluate("localStorage.getItem('pomodoro:announced')"))

    def test_another_window_can_recognize_a_notice_while_the_primary_is_blocked(self):
        self.complete_with_retry_receipt()
        other = self.page.context.new_page()
        other.add_init_script("document.hasFocus = () => false")
        other.goto(BASE)
        expect(other.get_by_role("status")).to_have_text("专注已完成")
        self.watch_completion(other)
        other.evaluate("attend(true, true)")
        other.wait_for_function("localStorage.getItem('pomodoro:announced') !== null", polling=20)
        self.clock.run_for(3_000)
        self.page.evaluate("releaseNotice()")
        self.page.wait_for_function("window.released")
        self.assertEqual(other.evaluate("notices"), [])
        self.assertEqual(len(self.page.evaluate("notices")), 1)
        self.check_today(1, 1)

    def test_reload_recognizes_a_notice_saved_only_in_the_retry_database(self):
        self.complete_with_retry_receipt()
        self.page.evaluate("releaseNotice()")
        self.page.wait_for_function("window.released")

        # Storage works after the reload, but still contains the original deadline.
        self.page.add_init_script("document.hasFocus = () => false")
        self.page.reload()
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.watch_completion(self.page)
        self.page.evaluate("attend(true, true)")
        self.page.wait_for_function("localStorage.getItem('pomodoro:announced') !== null", polling=20)
        self.clock.run_for(3_000)
        self.assertEqual(self.page.evaluate("notices"), [])
        self.click("开始短休")
        self.clock.fast_forward(60_000)
        self.page.wait_for_function("notices.length === 1", polling=20)
        self.assertEqual(self.page.evaluate("notices"), ["短休已结束。可以开始专注。"])
        self.check_today(1, 1)

    def test_background_window_can_recognize_a_receipt_before_both_databases_stall(self):
        self.complete_with_retry_receipt()
        self.page.evaluate("attend(false, false)")
        other = self.page.context.new_page()
        other.add_init_script("document.hasFocus = () => false")
        other.goto(BASE)
        expect(other.get_by_role("status")).to_have_text("专注已完成")
        self.watch_completion(other)

        # The only receipt is readable when this window opens. By the
        # time it gains focus, both databases are waiting for upgrades.
        self.hold_notice_database(retry=True)
        other.evaluate("attend(true, true)")
        self.clock.run_for(3_000)
        self.assertEqual(other.evaluate("notices"), [])
        self.page.evaluate("releaseNoticeRetry(); releaseNotice()")
        self.page.wait_for_function("window.released && window.releasedRetry")
        self.assertEqual(other.evaluate("notices"), [])
        self.assertEqual(len(self.page.evaluate("notices")), 1)
        self.check_today(1, 1)
        other.get_by_role("button", name="开始短休").click()
        self.clock.fast_forward(60_000)
        other.wait_for_function("notices.length === 1", polling=20)
        self.assertEqual(other.evaluate("notices"), ["短休已结束。可以开始专注。"])

    def test_full_store_does_not_replay_when_the_primary_database_later_stalls(self):
        self.check_primary_receipt(reload=False)

    def test_reload_during_a_primary_stall_recognizes_the_latest_notice(self):
        self.check_primary_receipt(reload=True)

    def test_retry_database_catches_up_before_a_primary_stall(self):
        self.check_alternating_stalls(retry_first=True)

    def test_primary_database_catches_up_before_a_retry_stall(self):
        self.check_alternating_stalls(retry_first=False)

    def complete_with_primary_receipt(self):
        self.watch_completion(self.page)
        self.page.evaluate("attend(true, true)")
        self.page.get_by_role("slider", name="短休时长").press("Home")
        self.click("开始")
        self.page.evaluate("""() => {
            const set = Storage.prototype.setItem;
            Storage.prototype.setItem = function (key, value) {
                if (key.startsWith("pomodoro:announced")) throw new DOMException("full", "QuotaExceededError");
                set.call(this, key, value);
            };
        }""")
        self.clock.fast_forward(60_000)
        self.page.wait_for_function("notices.length === 1", polling=20)
        self.check_today(1, 1)

    def check_alternating_stalls(self, retry_first):
        self.complete_with_primary_receipt()
        # Both databases now have the focus receipt. Only one will be
        # available to record the end of the break before we switch windows.
        self.hold_notice_database(retry=retry_first)
        self.click("开始短休")
        self.clock.fast_forward(60_000)
        # Start the fallback interval only once the completed view has mounted.
        expect(self.page.get_by_role("status")).to_have_text("短休已结束", timeout=1000)
        self.clock.run_for(250 if retry_first else 1_000)
        self.page.wait_for_function("notices.length === 2", polling=20)
        self.page.evaluate("attend(false, false)")
        self.page.evaluate("releaseNoticeRetry()" if retry_first else "releaseNotice()")
        self.page.wait_for_function("window.releasedRetry" if retry_first else "window.released")
        self.assertIsNone(self.page.evaluate("localStorage.getItem('pomodoro:announced')"))

        self.hold_notice_database(retry=not retry_first)
        other = self.page.context.new_page()
        other.set_default_timeout(3000)
        other.add_init_script("document.hasFocus = () => false")
        other.goto(BASE)
        expect(other.get_by_role("status")).to_have_text("短休已结束")
        self.watch_completion(other)
        # Let the real database reads and the fallback timer race normally.
        self.clock.resume()
        other.evaluate("attend(true, true)")
        other.wait_for_function("localStorage.getItem('pomodoro:announced') !== null", polling=20)
        self.page.evaluate("releaseNotice()" if retry_first else "releaseNoticeRetry()")
        self.page.wait_for_function("window.released && window.releasedRetry")
        self.clock.fast_forward(3_000)
        self.assertEqual(other.evaluate("notices"), [])
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。", "短休已结束。可以开始专注。"])
        self.check_today(1, 1)

    def check_primary_receipt(self, reload):
        self.complete_with_primary_receipt()
        if reload:
            self.click("开始短休")
            self.clock.fast_forward(60_000)
            self.page.wait_for_function("notices.length === 2", polling=20)
        self.page.evaluate("attend(false, false)")
        self.assertIsNone(self.page.evaluate("localStorage.getItem('pomodoro:announced')"))
        other = self.page.context.new_page()
        other.add_init_script("document.hasFocus = () => false")
        if reload:
            other.goto(BASE)
        self.hold_notice_database()
        if reload:
            other.reload()
        else:
            other.goto(BASE)
        status = "短休已结束" if reload else "专注已完成"
        expect(other.get_by_role("status")).to_have_text(status)
        self.watch_completion(other)
        other.evaluate("attend(true, true)")
        self.clock.run_for(3_000)
        other.wait_for_function("localStorage.getItem('pomodoro:announced') !== null", polling=20)
        self.page.evaluate("releaseNotice()")
        self.page.wait_for_function("window.released")
        self.assertEqual(other.evaluate("notices"), [])
        self.assertEqual(len(self.page.evaluate("notices")), 2 if reload else 1)
        other.get_by_role("button", name="开始专注" if reload else "开始短休").click()
        self.clock.fast_forward(60_000)
        other.wait_for_function("notices.length === 1", polling=20)
        self.assertIn("专注已完成" if reload else "短休已结束", other.evaluate("notices[0]"))
        self.check_today(2 if reload else 1, 2 if reload else 1)

    def test_blocked_retry_lookup_still_allows_a_prompt_primary_claim(self):
        self.hold_notice_database(retry=True)
        self.watch_completion(self.page)
        self.page.evaluate("attend(true, true)")
        self.click("开始")
        self.clock.fast_forward(60_000)
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.clock.run_for(250)
        self.page.wait_for_function("notices.length === 1", polling=20)
        self.page.evaluate("releaseNoticeRetry()")
        self.page.wait_for_function("window.releasedRetry")
        self.clock.run_for(3_000)
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。"])
        self.check_today(1, 1)

    def test_notice_does_not_repeat_after_storage_recovers(self):
        self.watch_completion(self.page)
        self.page.evaluate("attend(true, true)")
        self.click("开始")
        self.page.evaluate("""() => {
            const write = Storage.prototype.setItem;
            window.recover = () => { Storage.prototype.setItem = write; };
            Storage.prototype.setItem = () => { throw new Error("full"); };
            indexedDB.open = () => { throw new Error("unavailable"); };
        }""")
        self.clock.fast_forward(60_000)
        self.check("00:00", 1)
        self.assertEqual(len(self.page.evaluate("notices")), 1)
        expect(self.page.get_by_role("note")).to_be_visible()
        self.page.evaluate("recover(); dispatchEvent(new Event('focus'))")
        expect(self.page.get_by_role("note")).to_have_count(0)
        self.page.reload()
        self.check_today(1, 1)
        expect(self.page.locator('[aria-live=polite]').filter(has_text="专注已完成")).to_have_count(0)

    def test_offscreen_completion_keeps_the_draft_until_returning_to_timer(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.page.evaluate("document.documentElement.style.fontSize = '200%'")
        self.click("开始")
        self.click("近 7 天")
        field = self.page.get_by_role("spinbutton", name="长休分钟数")
        field.fill("18")
        field.evaluate("el => el.scrollIntoView({block:'center'})")
        expect(self.page.get_by_role("status")).not_to_be_in_viewport()
        self.clock.fast_forward(60_000)
        back = self.page.get_by_role("button", name="专注已完成，回到计时")
        expect(back).to_be_in_viewport(ratio=1)
        expect(field).to_be_focused()
        expect(field).to_have_value("18")
        expect(self.page.get_by_role("slider", name="长休时长")).to_have_value("15")
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), 320)
        back.press("Enter")
        expect(back).to_have_count(0)
        start = self.page.get_by_role("button", name="开始短休")
        expect(start).to_be_focused()
        expect(start).to_be_in_viewport(ratio=1)
        expect(self.page.get_by_role("slider", name="长休时长")).to_have_value("18")
        self.check_today(1, 1)
        self.page.keyboard.press("Space")
        expect(self.page.get_by_role("status")).to_have_text("短休中")

    def test_seen_completion_does_not_follow_the_user_down_the_page(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.watch_completion(self.page)
        self.page.evaluate("attend(true, true)")
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.page.wait_for_function("notices.length === 1")
        expect(self.page.get_by_role("status")).to_be_in_viewport()
        self.click("近 7 天")
        self.page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
        expect(self.page.get_by_role("button", name="回到计时")).to_have_count(0)
        self.page.evaluate("attend(false, false); attend(true, true)")
        expect(self.page.get_by_role("button", name="回到计时")).to_have_count(0)

    def test_return_button_avoids_the_focused_field_and_waits_for_keyboard_users(self):
        self.page.set_viewport_size({"width": 320, "height": 340})
        self.click("短休")
        self.click("开始")
        self.page.locator("summary").click()
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        field.focus()
        field.evaluate("el => el.scrollIntoView({block:'start'})")
        self.clock.fast_forward(300_000)
        back = self.page.get_by_role("button", name="短休已结束，回到计时")
        expect(back).to_be_in_viewport(ratio=1)
        expect(field).to_be_focused()
        box = field.bounding_box()
        self.assertGreater(back.bounding_box()["y"], box["y"] + box["height"])
        back.focus()
        self.clock.fast_forward(20_000)
        expect(back).to_be_focused()
        self.page.set_viewport_size({"width": 480, "height": 220})
        self.clock.run_for(300)
        expect(back).to_be_in_viewport(ratio=1)
        expect(back).to_be_focused()
        self.page.keyboard.press("Space")
        expect(self.page.get_by_role("button", name="开始专注")).to_be_focused()
        self.check("00:00", 0)

    def test_completion_leaves_large_text_in_place_in_a_short_backup_editor(self):
        self.page.set_viewport_size({"width": 375, "height": 284})
        self.page.evaluate("document.documentElement.style.fontSize = '200%'")
        self.click("开始")
        self.page.locator("summary").click()
        self.click("粘贴备份")
        field = self.page.get_by_role("textbox", name="粘贴备份内容")
        draft = "备份内容第一行\n第二行\n第三行\n最后一行"
        field.fill(draft)
        field.evaluate("el => el.scrollIntoView({block: 'center'})")
        before = field.bounding_box()
        scroll = self.page.evaluate("scrollY")
        self.clock.fast_forward(60_000)
        back = self.page.get_by_role("button", name="专注已完成，回到计时")
        expect(back).to_be_in_viewport(ratio=1)
        expect(field).to_be_focused()
        self.assertEqual(self.page.evaluate("scrollY"), scroll)
        self.assertAlmostEqual(field.bounding_box()["y"], before["y"], delta=1)
        notice = back.bounding_box()
        self.assertTrue(notice["y"] + notice["height"] <= before["y"] or
                        notice["y"] >= before["y"] + before["height"])
        self.page.keyboard.type("A")
        expect(field).to_have_value(draft + "A")
        self.check_today(1, 1)

    def test_completion_return_expires_without_interrupting_backup_text(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.click("开始")
        self.page.locator("summary").click()
        self.click("粘贴备份")
        draft = self.page.get_by_role("textbox", name="粘贴备份内容")
        draft.fill("保留这段输入")
        self.page.mouse.move(1, 1)
        self.clock.fast_forward(60_000)
        back = self.page.get_by_role("button", name="专注已完成，回到计时")
        expect(back).to_be_in_viewport(ratio=1)
        expect(draft).to_be_focused()
        self.clock.fast_forward(12_000)
        expect(back).to_have_count(0)
        expect(draft).to_be_focused()
        expect(draft).to_have_value("保留这段输入")
        expect(self.page).to_have_title("专注已完成 · 番茄钟")

    def test_remote_start_removes_return_button_without_triggering_a_held_space(self):
        self.page.set_viewport_size({"width": 320, "height": 420})
        self.click("开始")
        self.click("近 7 天")
        self.page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
        self.clock.fast_forward(60_000)
        back = self.page.get_by_role("button", name="专注已完成，回到计时")
        expect(back).to_be_in_viewport(ratio=1)
        other = self.page.context.new_page()
        other.goto(BASE)
        back.focus()
        self.page.keyboard.down("Space")
        other.get_by_role("button", name="开始短休").click()
        expect(back).to_have_count(0)
        self.page.keyboard.up("Space")
        pause = self.page.get_by_role("button", name="暂停")
        expect(pause).to_be_focused()
        expect(pause).to_be_in_viewport(ratio=1)
        self.clock.fast_forward(1_000)
        self.check("04:59", 1)

    def test_forced_colors_draws_the_progress_arc_without_recoloring_timer_text(self):
        self.page.emulate_media(forced_colors="active", reduced_motion="reduce")
        self.page.set_viewport_size({"width": 375, "height": 667})
        timer = self.page.get_by_role("timer")

        def sides():
            # A browser can report the gradient in CSS and still suppress it
            # at paint time. Sample the track on either side of the clock.
            png = timer.locator("../..").screenshot()
            return self.page.evaluate("""async src => {
                const image = new Image();
                image.src = "data:image/png;base64," + src;
                await image.decode();
                const canvas = document.createElement("canvas");
                canvas.width = image.width;
                canvas.height = image.height;
                const ctx = canvas.getContext("2d");
                ctx.drawImage(image, 0, 0);
                return [0.04, 0.96].map(x =>
                    Array.from(ctx.getImageData(image.width * x, image.height / 2, 1, 1).data));
            }""", b64encode(png).decode("ascii"))

        empty = sides()
        self.assertEqual(empty[0], empty[1])
        self.click("开始")
        self.clock.fast_forward(30_000)
        self.check("00:30", 0)
        left, right = sides()
        self.assertEqual(left, empty[0])
        self.assertNotEqual(left, right)
        self.assertNotEqual(timer.evaluate("el => getComputedStyle(el).forcedColorAdjust"), "none")
        self.clock.fast_forward(30_000)
        self.check("00:00", 1)
        self.assertEqual(sides(), [right, right])

    def test_progress_ring_and_controls_on_short_screens(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.page.evaluate("window.scrollTo(0, 0)")
        expect(self.page.get_by_role("button", name="开始")).to_be_in_viewport(ratio=1)
        self.click("开始")
        self.clock.fast_forward(30_000)
        self.check("00:30", 0)
        timer = self.page.get_by_role("timer")
        for theme in ("切到暗色", "切到亮色"):
            ring = timer.evaluate("el => getComputedStyle(el.parentElement.parentElement).backgroundImage")
            self.assertIn("conic-gradient", ring)
            self.assertIn("180deg", ring)
            self.click(theme)
        self.clock.fast_forward(30_000)
        self.check("00:00", 1)
        expect(self.page.get_by_role("button", name="开始短休")).to_be_in_viewport(ratio=1)
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), 320)
        for field in self.page.get_by_role("spinbutton").all():
            box = field.bounding_box()
            self.assertLessEqual(box["x"] + box["width"], 320)

    def test_large_text_keeps_the_ring_and_duration_sliders_usable(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.click("开始")
        self.clock.fast_forward(12_000)
        self.click("暂停")
        self.click("近 7 天")
        self.page.locator("summary").click()
        timer = self.page.get_by_role("timer")
        for screen, height, size in ((640, 360, 20), (568, 320, 32), (320, 568, 24), (320, 568, 32)):
            self.page.set_viewport_size({"width": screen, "height": height})
            self.page.evaluate("size => document.documentElement.style.fontSize = size + 'px'", size)
            self.page.evaluate("window.scrollTo(0, 0)")
            self.check("00:48", 0)
            if height >= 568:
                expect(self.page.get_by_role("button", name="继续")).to_be_in_viewport(ratio=1)
            self.assertGreaterEqual(timer.evaluate("el => parseFloat(getComputedStyle(el).fontSize)"), size * 2.5)
            bounds = timer.evaluate("""el => {
                const face = el.parentElement.getBoundingClientRect();
                const ring = el.parentElement.parentElement.getBoundingClientRect();
                const text = el.getBoundingClientRect();
                return [ring.left, ring.right, ring.width, ring.height, text.left - face.left, face.right - text.right];
            }""")
            left, right, ring_width, ring_height, inset, space = bounds
            self.assertGreaterEqual(left, 0)
            self.assertLessEqual(right, screen)
            self.assertAlmostEqual(ring_width, ring_height, delta=1)
            self.assertGreaterEqual(min(inset, space), 0)
            for slider in self.page.get_by_role("slider").all():
                self.assertGreaterEqual(slider.bounding_box()["width"], 80)
            for item in self.page.locator("button:visible, input:visible, table").all():
                box = item.bounding_box()
                self.assertGreaterEqual(box["x"], 0)
                self.assertLessEqual(box["x"] + box["width"], screen)
            self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), screen)
        slider = self.page.get_by_role("slider", name="专注时长")
        slider.press("End")
        expect(slider).to_have_value("60")
        self.check("00:48", 0)
        self.click("继续")
        self.clock.fast_forward(48_000)
        self.check_today(1, 1)
        self.click("重来")
        self.check("60:00", 1)

    def test_landscape_rotation_keeps_timer_and_actions_together(self):
        self.click("开始")
        self.clock.fast_forward(18_000)
        self.page.set_viewport_size({"width": 568, "height": 320})
        self.page.evaluate("window.scrollTo(0, 0)")
        self.check("00:42", 0)
        expect(self.page.get_by_role("timer")).to_be_in_viewport(ratio=1)
        expect(self.page.get_by_role("button", name="暂停")).to_be_in_viewport(ratio=1)
        self.clock.fast_forward(42_000)
        for label in ("开始短休", "重来", "重置"):
            expect(self.page.get_by_role("button", name=label)).to_be_in_viewport(ratio=1)
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), 568)
        self.click("开始短休")
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.check("05:00", 1)
        expect(self.page.get_by_role("button", name="暂停")).to_be_in_viewport(ratio=1)

    def test_short_window_start_keeps_time_and_focused_pause_in_view(self):
        for width, height, size in ((480, 260, 100), (640, 360, 125)):
            self.page.set_viewport_size({"width": width, "height": height})
            self.page.evaluate("s => document.documentElement.style.fontSize = s + '%'", size)
            for action in ("开始", "继续"):
                self.page.evaluate("window.scrollTo(0, 0)")
                button = self.page.get_by_role("button", name=action, exact=True)
                button.focus()
                button.press("Space")
                pause = self.page.get_by_role("button", name="暂停")
                expect(pause).to_be_focused()
                expect(pause).to_be_in_viewport(ratio=1)
                expect(self.page.get_by_role("timer")).to_be_in_viewport(ratio=1)
                expect(self.page.locator("#finish-time")).to_be_in_viewport(ratio=1)
                pause.press("Space")
            self.click("重置")

    def test_start_from_settings_reveals_the_timer_before_and_after_rotation(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.page.evaluate("window.scrollTo(0, 0)")
        field = self.page.get_by_role("spinbutton", name="长休分钟数")
        field.click()
        field.fill("11")
        field.press("Enter")
        self.click("开始")
        self.clock.fast_forward(12_000)
        self.check("00:48", 0)
        timer = self.page.get_by_role("timer")
        pause = self.page.get_by_role("button", name="暂停")
        expect(timer).to_be_in_viewport(ratio=1)
        expect(pause).to_be_in_viewport(ratio=1)
        self.page.set_viewport_size({"width": 568, "height": 320})
        expect(timer).to_be_in_viewport(ratio=1)
        expect(pause).to_be_in_viewport(ratio=1)
        self.click("暂停")
        self.page.set_viewport_size({"width": 320, "height": 568})
        field.click()
        self.click("继续")
        expect(timer).to_be_in_viewport(ratio=1)
        self.clock.fast_forward(48_000)
        self.check("00:00", 1)
        field.click()
        self.click("重来")
        expect(timer).to_be_in_viewport(ratio=1)
        self.clock.fast_forward(60_000)
        self.check("00:00", 2)
        field.click()
        self.click("开始短休")
        expect(timer).to_be_in_viewport(ratio=1)
        expect(pause).to_be_in_viewport(ratio=1)

    def test_start_in_another_tab_does_not_scroll_away_from_settings(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        other = self.page.context.new_page()
        other.goto(BASE)
        field = self.page.get_by_role("spinbutton", name="长休分钟数")
        field.click()
        expect(field).to_be_in_viewport(ratio=1)
        other.get_by_role("button", name="开始", exact=True).click()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(10_000)
        self.check("00:50", 0)
        expect(field).to_be_in_viewport(ratio=1)

    def test_theme_changes_sync_without_touching_the_shared_timer(self):
        other = self.page.context.new_page()
        other.goto(BASE)
        self.click("开始")
        self.clock.fast_forward(12_000)
        self.check("00:48", 0)
        before = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.click("切到暗色")
        expect(other.locator("html")).to_have_attribute("data-theme", "dark")
        other.reload()
        expect(other.locator("html")).to_have_attribute("data-theme", "dark")
        other.get_by_role("button", name="切到亮色").click()
        expect(self.page.locator("html")).to_have_attribute("data-theme", "light")
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), before)
        self.clock.fast_forward(48_000)
        self.check("00:00", 1)

    def test_refocus_does_not_revert_a_theme_when_writes_are_blocked(self):
        self.page.evaluate("""() => {
            Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); };
        }""")
        self.click("切到暗色")
        self.page.evaluate("""() => {
            window.dispatchEvent(new Event('focus'));
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")

    def test_return_updates_the_clock_title_and_day_before_the_next_paint(self):
        start = datetime(2026, 12, 31, 15, 59, 30, tzinfo=timezone.utc)
        self.clock.set_system_time(start)
        self.click("开始")
        self.click("近 7 天")
        self.watch_completion(self.page)

        def wake(event, seconds):
            self.page.evaluate("attend(false, false)")
            self.clock.set_system_time(start + timedelta(seconds=seconds))
            # Read during the same task. Waiting for a locator would hide a
            # frame showing the new calendar alongside a stale countdown.
            return self.page.evaluate("""event => {
                Object.defineProperty(document, 'visibilityState', {value: 'visible', configurable: true});
                document.hasFocus = () => true;
                const target = event === 'visibilitychange' ? document : window;
                target.dispatchEvent(new Event(event));
                return [document.querySelector('table time').dateTime, document.title,
                        document.querySelector('[role=timer]').textContent,
                        document.querySelector('[role=status]').textContent,
                        JSON.parse(localStorage.getItem('pomodoro:v1')).timer.rounds];
            }""", event)

        self.assertEqual(wake("visibilitychange", 33.789),
                         ["2027-01-01", "00:27 专注中 · 番茄钟", "00:27", "专注中", 0])
        self.assertEqual(wake("focus", 51),
                         ["2027-01-01", "00:09 专注中 · 番茄钟", "00:09", "专注中", 0])
        self.assertEqual(wake("pageshow", 61),
                         ["2027-01-01", "专注已完成 · 番茄钟", "00:00", "专注已完成", 1])
        self.page.wait_for_function("notices.length === 1", polling=20)
        self.page.evaluate("attend(true, true)")
        self.clock.fast_forward(5_000)
        self.assertEqual(self.page.evaluate("notices.length"), 1)
        self.check_today(1, 1)
        self.page.reload()
        self.check("00:00", 1)
        self.check_today(1, 1)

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

    def test_edit_while_paused_or_finished_keeps_progress_and_next_action(self):
        self.click("开始")
        self.clock.fast_forward(20_000)
        self.click("暂停")
        self.page.get_by_role("slider").first.press("ArrowRight")
        self.check("00:40", 0)
        self.page.reload()
        self.check("00:40", 0)
        expect(self.page.get_by_text("下轮专注 2 分钟")).to_be_visible()
        slider = self.page.get_by_role("slider", name="专注时长")
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        for control in (slider, field):
            expect(control).to_have_accessible_description("下轮专注 2 分钟")
        expect(self.page.get_by_role("spinbutton", name="短休分钟数")).to_have_accessible_description("")
        self.click("继续")
        self.clock.fast_forward(40_000)
        self.check("00:00", 1)
        self.page.get_by_role("slider").first.press("ArrowRight")
        expect(self.page.get_by_role("button", name="开始短休")).to_be_visible()
        self.check("00:00", 1)
        self.click("重来")
        self.check("03:00", 1)
        expect(self.page.get_by_text("下轮专注 3 分钟")).to_have_count(0)
        for control in (slider, field):
            expect(control).to_have_accessible_description("")

    def test_held_space_on_defaults_keeps_edits_received_during_the_press(self):
        self.check_held_defaults(pointer=False)

    def test_held_pointer_on_defaults_keeps_edits_received_during_the_press(self):
        self.check_held_defaults(pointer=True)

    def check_held_defaults(self, pointer):
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(15_000)
        defaults = self.page.get_by_role("button", name="恢复默认时长")
        defaults.focus()
        if pointer:
            defaults.hover()
            self.page.mouse.down()
        else:
            self.page.keyboard.down("Space")
        other.get_by_role("slider", name="短休时长").press("ArrowRight")
        short = self.page.get_by_role("slider", name="短休时长")
        expect(short).to_have_value("6")
        if pointer:
            self.page.mouse.up()
        else:
            self.page.keyboard.up("Space")
        expect(short).to_have_value("6")
        expect(other.get_by_role("slider", name="专注时长")).to_have_value("1")
        defaults.press("Enter")
        expect(short).to_have_value("5")
        expect(other.get_by_role("slider", name="专注时长")).to_have_value("25")
        self.check("00:45", 0)

    def test_held_defaults_still_apply_after_a_pause_without_a_settings_change(self):
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(15_000)
        self.page.get_by_role("button", name="恢复默认时长").hover()
        self.page.mouse.down()
        other.get_by_role("button", name="暂停").click()
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.page.mouse.up()
        expect(self.page.get_by_role("slider", name="专注时长")).to_have_value("25")
        self.page.reload()
        self.check("00:45", 0)

    def test_pressing_defaults_commits_and_resets_a_local_minute_draft_in_one_click(self):
        self.page.get_by_role("spinbutton", name="短休分钟数").fill("11")
        self.click("恢复默认时长")
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("5")
        self.check("25:00", 0)

    def test_restore_default_durations_preserves_active_round(self):
        sliders = self.page.get_by_role("slider")
        sliders.nth(1).press("End")
        sliders.nth(2).press("Home")
        self.click("开始")
        self.clock.fast_forward(10_000)
        self.click("恢复默认时长")
        self.page.reload()
        self.check("00:50", 0)
        for i, minutes in enumerate([25, 5, 15]):
            expect(sliders.nth(i)).to_have_value(str(minutes))
            expect(sliders.nth(i)).to_have_attribute("aria-valuetext", f"{minutes} 分钟")
        expect(self.page.get_by_text("下轮专注 25 分钟")).to_be_visible()
        self.clock.fast_forward(50_000)
        self.check("00:00", 1)
        self.click("重置")
        self.check("25:00", 1)
        sliders.first.press("Home")
        self.click("恢复默认时长")
        self.check("25:00", 1)

    def test_first_click_replaces_minutes_and_second_click_can_edit_a_digit(self):
        self.click("恢复默认时长")
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        field.click()
        field.press_sequentially("37")
        self.assertEqual(field.input_value(), "37")
        field.press("Enter")
        self.check("37:00", 0)
        field.click()
        field.press_sequentially("4")
        field.click()
        field.press_sequentially("1")
        # The caret may land on either side of 4. The second click must not
        # reselect the whole field and lose the digit already typed.
        minutes = field.input_value()
        self.assertIn(minutes, ("41", "14"))
        self.click("开始")
        self.check(f"{minutes}:00", 0)

    def test_edit_as_soon_as_the_minute_field_appears_survives_startup(self):
        self.page.add_init_script("""{
            const observer = new MutationObserver(() => {
                const field = document.querySelector('input[aria-label="专注分钟数"]');
                if (!field) return;
                observer.disconnect();
                field.focus();
                // Simulate a browser filling the field immediately on insertion.
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(field, '60');
                field.dispatchEvent(new InputEvent('input', { bubbles: true, data: '60' }));
            });
            observer.observe(document, { childList: true, subtree: true });
        }""")
        self.page.reload()
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        expect(field).to_be_focused()
        self.click("开始")
        self.check("60:00", 0)
        expect(field).to_have_value("60")

    def test_minute_shortcuts_wait_until_composition_finishes(self):
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        slider = self.page.get_by_role("slider", name="专注时长")
        for key, final in (("Escape", "3"), ("Enter", "37")):
            field.fill("32")
            self.assertTrue(field.evaluate("""(el, key) => el.dispatchEvent(new KeyboardEvent("keydown", {
                key, bubbles: true, cancelable: true, isComposing: true,
            }))""", key))
            expect(field).to_be_focused()
            expect(field).to_have_value("32")
            expect(slider).to_have_value("1")
            self.check("01:00", 0)
            field.fill(final)
            field.press(key)
            expected = "1" if key == "Escape" else final
            expect(field).to_have_value(expected)
            expect(slider).to_have_value(expected)
            self.check(f"{int(expected):02}:00", 0)

    def test_exact_minutes_commit_only_on_enter_or_blur(self):
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        slider = self.page.get_by_role("slider", name="专注时长")
        field.fill("37")
        self.check("01:00", 0)
        expect(slider).to_have_value("1")
        field.press("Enter")
        self.check("37:00", 0)
        expect(slider).to_have_value("37")
        field.fill("12")
        field.press("Escape")
        field.blur()
        expect(field).to_have_value("37")
        for invalid in ("", "0", "-1", "61", "2.5"):
            field.fill(invalid)
            field.press("Enter")
            expect(field).to_be_focused()
            field.blur()
            expect(field).to_have_value("37")
            self.check("37:00", 0)
        field.fill("60")
        field.press("Tab")
        self.page.reload()
        self.check("60:00", 0)
        expect(field).to_have_value("60")
        slider.press("Home")
        expect(field).to_have_value("1")

    def test_exact_minutes_sync_without_disturbing_a_running_break(self):
        self.click("短休")
        self.click("开始")
        self.clock.fast_forward(30_000)
        other = self.page.context.new_page()
        other.goto(BASE)
        local = self.page.get_by_role("spinbutton", name="短休分钟数")
        remote = other.get_by_role("spinbutton", name="短休分钟数")
        local.fill("9")
        expect(remote).to_have_value("5")
        remote.fill("7")
        remote.press("Enter")
        expect(local).to_have_value("7")
        local.blur()
        self.check("04:30", 0)
        self.click("重置")
        self.check("07:00", 0)
        self.click("恢复默认时长")
        expect(remote).to_have_value("5")

    def test_near_integer_input_and_damaged_settings_preserve_completed_work(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.check_today(1, 1)
        # Native number fields can consider a tiny fractional step valid.
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        field.fill("3.000000000000001")
        field.blur()
        expect(field).to_have_value("1")
        self.click("重来")
        self.clock.fast_forward(12_000)
        self.page.evaluate("""() => {
            const save = JSON.parse(localStorage.getItem('pomodoro:v1'));
            save.durations.short = -3;
            save.durations.long = 27;
            localStorage.setItem('pomodoro:v1', JSON.stringify(save));
        }""")
        self.page.reload()
        self.check("00:48", 1)
        self.check_today(1, 1)
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("5")
        self.page.evaluate("""() => {
            const save = JSON.parse(localStorage.getItem('pomodoro:v1'));
            save.timer.remainingMs = 0;
            save.timer.deadline = Date.now() - 1;
            localStorage.setItem('pomodoro:v1', JSON.stringify(save));
        }""")
        self.page.reload()
        self.check("01:00", 1)
        self.check_today(1, 1)
        expect(self.page.get_by_role("slider", name="长休时长")).to_have_value("27")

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

    def test_next_step_uses_the_cumulative_round_through_midnight_and_reload(self):
        self.page.get_by_role("slider", name="短休时长").press("Home")
        plan = self.page.locator("#next-step")
        expect(plan).to_have_text("随后可短休 1 分钟")
        self.click("开始")
        for count in range(1, 4):
            expect(plan).to_have_count(0)
            self.clock.fast_forward(60_000)
            self.check("00:00", count)
            expect(plan).to_have_text("建议短休 1 分钟")
            self.click("开始短休")
            self.clock.fast_forward(60_000)
            expect(plan).to_have_text("建议专注 1 分钟")
            if count < 3:
                self.click("开始专注")

        self.clock.set_system_time(datetime(2026, 1, 1, 15, 59, 38, tzinfo=timezone.utc))
        self.click("开始专注")
        self.clock.fast_forward(12_000)
        self.click("暂停")
        self.clock.fast_forward(15_000)
        self.page.reload()
        self.check("00:48", 3)
        self.check_today(0, 0)
        expect(plan).to_have_text("随后可长休 15 分钟")
        other = self.page.context.new_page()
        other.goto(BASE)
        other.get_by_role("slider", name="长休时长").press("End")
        resume = self.page.get_by_role("button", name="继续")
        expect(resume).to_have_accessible_description("随后可长休 60 分钟")
        resume.press("Space")
        expect(plan).to_have_count(0)
        expect(self.page.locator("#finish-time")).to_be_visible()
        self.clock.fast_forward(48_000)
        self.check("00:00", 4)
        self.check_today(1, 1)
        expect(plan).to_have_text("建议长休 60 分钟")
        start_break = self.page.get_by_role("button", name="开始长休")
        other.get_by_role("slider", name="长休时长").press("ArrowLeft")
        expect(start_break).to_have_accessible_description("建议长休 59 分钟")
        start_break.press("Enter")
        self.check("59:00", 4)
        expect(plan).to_have_count(0)
        self.click("暂停")
        expect(plan).to_have_text("随后可专注 1 分钟")

    def test_next_step_tracks_mode_switch_undo_and_default_durations(self):
        self.page.set_viewport_size({"width": 280, "height": 480})
        plan = self.page.locator("#next-step")
        expect(self.page.get_by_role("button", name="开始", exact=True)).to_have_accessible_description("随后可短休 5 分钟")
        self.click("开始")
        self.clock.fast_forward(5_000)
        self.click("长休")
        expect(plan).to_have_text("随后可专注 1 分钟")
        self.click("撤销切换")
        self.check("00:55", 0)
        expect(plan).to_have_text("随后可短休 5 分钟")
        self.page.get_by_role("slider", name="短休时长").press("End")
        expect(plan).to_have_text("随后可短休 60 分钟")
        self.click("恢复默认时长")
        expect(plan).to_have_text("随后可短休 5 分钟")
        self.check("00:55", 0)
        self.click("重置")
        self.check("25:00", 0)
        self.click("短休")
        expect(plan).to_have_text("随后可专注 25 分钟")
        expect(plan).to_be_in_viewport(ratio=1)
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), 280)

    def test_next_step_stays_inside_the_progress_arc_with_large_text(self):
        self.page.get_by_role("slider", name="短休时长").press("End")
        plan = self.page.locator("#next-step")
        expect(plan).to_have_text("随后可短休 60 分钟")
        for width, height, size in ((320, 568, 200), (480, 260, 100), (568, 320, 100), (640, 360, 125)):
            self.page.set_viewport_size({"width": width, "height": height})
            self.page.evaluate("s => document.documentElement.style.fontSize = s + '%'", size)
            inside = plan.evaluate("""node => {
                const face = node.parentElement.getBoundingClientRect();
                const radius = face.width / 2;
                const label = node.getBoundingClientRect();
                const digits = node.parentElement.querySelector('[role=timer]').getBoundingClientRect();
                return label.height <= parseFloat(getComputedStyle(node).lineHeight) + 1 &&
                    label.bottom <= digits.top && [label, digits].every(box =>
                        [box.left, box.right].every(x => [box.top, box.bottom].every(y =>
                            Math.hypot(x - face.left - radius, y - face.top - radius) <= radius)));
            }""")
            self.assertTrue(inside, (width, height, size))

    def test_one_click_cycle_waits_for_user_and_offers_every_fourth_long_break(self):
        self.page.get_by_role("slider").nth(1).press("Home")
        self.page.get_by_role("slider").nth(2).press("Home")
        self.page.get_by_role("slider").nth(2).press("ArrowRight")
        self.click("开始")
        for count in range(1, 6):
            self.check("01:00", count - 1)
            self.clock.fast_forward(60_000)
            self.check("00:00", count)
            if count == 4:
                self.page.reload()
            self.clock.fast_forward(180_000)
            self.check("00:00", count)
            mode, minutes = ("长休", 2) if count == 4 else ("短休", 1)
            self.click(f"开始{mode}")
            self.check(f"0{minutes}:00", count)
            expect(self.page.get_by_role("status")).to_have_text(f"{mode}中")
            self.clock.fast_forward(minutes * 60_000)
            self.check("00:00", count)
            self.click("开始专注")
            expect(self.page.get_by_role("status")).to_have_text("专注中")

    def test_reselecting_active_mode_never_resets_the_timer(self):
        self.click("开始")
        self.clock.fast_forward(15_000)
        self.click("专注")
        self.check("00:45", 0)
        self.clock.fast_forward(5_000)
        self.click("暂停")
        self.click("专注")
        self.check("00:40", 0)
        self.click("继续")
        self.clock.fast_forward(40_000)
        self.click("专注")
        self.check("00:00", 1)
        self.click("开始短休")
        self.clock.fast_forward(5_000)
        self.click("短休")
        self.check("04:55", 1)
        self.click("重置")
        self.check("05:00", 1)

    def test_keyboard_focus_stays_inside_the_rounded_mode_group(self):
        for theme in ("亮", "暗"):
            if theme == "暗":
                self.click("切到暗色")
            self.page.locator("header button").focus()
            for name in ("专注", "短休", "长休"):
                self.page.keyboard.press("Tab")
                mode = self.page.get_by_role("button", name=name, exact=True)
                expect(mode).to_be_focused()
                self.assertTrue(mode.evaluate("""el => {
                    const style = getComputedStyle(el);
                    const width = parseFloat(style.outlineWidth);
                    return el.matches(':focus-visible') && width >= 2 &&
                        parseFloat(style.outlineOffset) <= -width &&
                        style.outlineColor === style.color;
                }"""), name)
            self.page.keyboard.press("Tab")
            expect(self.page.get_by_role("button", name="开始", exact=True)).to_be_focused()
            self.check("01:00", 0)

    @staticmethod
    def label_contrast(button):
        return button.evaluate("""el => {
            const ctx = document.createElement('canvas').getContext('2d');
            const css = getComputedStyle(el);
            const luminance = color => {
                ctx.fillStyle = color;
                ctx.fillRect(0, 0, 1, 1);
                const pixel = ctx.getImageData(0, 0, 1, 1).data;
                const [r, g, b] = Array.from(pixel, value => {
                    const c = value / 255;
                    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
                });
                return 0.2126 * r + 0.7152 * g + 0.0722 * b;
            };
            // A transparent hover label uses its ancestor's background.
            const layers = [];
            for (let node = el; node; node = node.parentElement) {
                layers.unshift(getComputedStyle(node).backgroundColor);
            }
            const bg = layers.map(luminance).pop();
            const fg = luminance(css.color);
            return (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05);
        }""")

    def test_small_mode_and_action_labels_have_contrast_without_a_preference(self):
        self.page.emulate_media(contrast="no-preference", forced_colors="none", reduced_motion="reduce")
        self.page.mouse.move(0, 0)
        for label in ("专注", "开始", "重置"):
            button = self.page.get_by_role("button", name=label, exact=True)
            if label == "重置":
                button.hover()
            self.assertGreaterEqual(self.label_contrast(button), 4.5, label)

    def test_switching_modes_keeps_both_labels_readable_from_the_first_frame(self):
        self.page.mouse.move(0, 0)
        for motion, selected in (("no-preference", "短休"), ("reduce", "专注")):
            self.page.emulate_media(contrast="no-preference", forced_colors="none", reduced_motion=motion)
            target = self.page.get_by_role("button", name=selected, exact=True)
            # Sample the start of any transition before the browser advances it.
            target.evaluate("""async button => {
                button.click();
                await Promise.resolve();
                for (const mode of button.parentElement.children) {
                    for (const animation of mode.getAnimations()) {
                        animation.pause();
                        animation.currentTime = 0;
                    }
                }
            }""")
            expect(target).to_have_attribute("aria-pressed", "true")
            for label in ("专注", "短休"):
                button = self.page.get_by_role("button", name=label, exact=True)
                self.assertGreaterEqual(self.label_contrast(button), 4.5, (motion, label))

    def test_high_contrast_change_keeps_large_completion_controls_on_one_line(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.page.evaluate("document.documentElement.style.fontSize = '200%'")
        self.page.emulate_media(forced_colors="active", reduced_motion="reduce")
        self.click("开始")
        self.clock.fast_forward(60_000)
        start = self.page.get_by_role("button", name="开始短休")
        expect(start).to_be_visible()
        boxes = [self.page.get_by_role("button", name=name, exact=True).bounding_box()
                 for name in ("开始短休", "重来", "重置")]
        self.assertLess(max(box["y"] for box in boxes) - min(box["y"] for box in boxes), 2)
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), 320)
        start.focus()
        self.page.keyboard.press("Tab")
        expect(self.page.get_by_role("button", name="重来")).to_be_focused()
        self.page.keyboard.press("Shift+Tab")
        self.page.keyboard.press("Enter")
        expect(self.page.get_by_role("status")).to_have_text("短休中")
        self.check_today(1, 1)

    def test_mode_selection_survives_forced_colors_and_higher_contrast(self):
        modes = self.page.locator("button[aria-pressed]")
        marks = "els => els.map(el => getComputedStyle(el).textDecorationLine)"
        # Firefox emulation updates matchMedia but not existing stylesheets
        # for contrast alone. Start with that preference, then toggle forced
        # colors on and off on the same document.
        self.page.emulate_media(contrast="more", forced_colors="none")
        self.page.reload()
        for contrast, forced in (("more", "none"), ("no-preference", "active")):
            self.page.emulate_media(contrast=contrast, forced_colors=forced)
            query = "(prefers-contrast: more)" if contrast == "more" else "(forced-colors: active)"
            self.assertTrue(self.page.evaluate("query => matchMedia(query).matches", query))
            for i, name in enumerate(("专注", "短休", "长休")):
                self.click(name)
                self.assertEqual(modes.evaluate_all(marks),
                                 ["underline" if j == i else "none" for j in range(3)])
        self.page.emulate_media(contrast="no-preference", forced_colors="none")
        self.assertEqual(modes.evaluate_all(marks), ["none"] * 3)
        self.check("15:00", 0)

    def test_contrast_can_change_on_refocus_without_reloading_the_timer(self):
        self.click("开始")
        self.clock.fast_forward(7_250)
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        selected = self.page.locator('button[aria-pressed="true"]')
        normal = selected.evaluate("el => getComputedStyle(el).backgroundColor")
        self.page.emulate_media(contrast="more")
        self.page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(selected).to_have_css("text-decoration-line", "underline")
        expect(selected).not_to_have_css("background-color", normal)
        self.page.emulate_media(contrast="no-preference")
        self.page.keyboard.press("Tab")
        expect(selected).to_have_css("text-decoration-line", "none")
        expect(selected).to_have_css("background-color", normal)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.check("00:53", 0)

        # A window which started with higher contrast may miss the opposite change.
        self.page.emulate_media(contrast="more")
        self.page.reload()
        expect(selected).to_have_css("text-decoration-line", "underline")
        self.page.emulate_media(contrast="no-preference")
        self.page.keyboard.press("Tab")
        expect(selected).to_have_css("text-decoration-line", "none")
        expect(selected).to_have_css("background-color", normal)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.check("00:53", 0)

    def test_contrast_uses_native_styles_without_a_media_listener(self):
        self.page.add_init_script("window.matchMedia = undefined")
        self.page.emulate_media(contrast="more")
        self.page.reload()
        expect(self.page.locator('button[aria-pressed="true"]')).to_have_css("text-decoration-line", "underline")
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.check_today(1, 1)

    def test_keyboard_focus_stays_on_the_action_without_stealing_slider_focus(self):
        def button(name):
            return self.page.get_by_role("button", name=name, exact=True)

        button("开始").press("Enter")
        self.clock.fast_forward(60_000)
        expect(button("开始短休")).to_be_focused()
        self.page.keyboard.press("Space")
        expect(button("暂停")).to_be_focused()
        self.page.keyboard.press("Space")
        expect(button("继续")).to_be_focused()
        self.page.keyboard.press("Enter")
        slider = self.page.get_by_role("slider", name="专注时长")
        slider.focus()
        self.clock.fast_forward(300_000)
        self.check("00:00", 1)
        expect(slider).to_be_focused()
        button("重来").press("Enter")
        expect(button("暂停")).to_be_focused()
        button("恢复默认时长").press("Enter")
        expect(slider).to_be_focused()

    def test_keyboard_focus_follows_a_control_removed_by_another_tab(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        other = self.page.context.new_page()
        other.goto(BASE)
        self.page.get_by_role("button", name="开始短休").focus()
        self.page.keyboard.press("Tab")
        replay = self.page.get_by_role("button", name="重来")
        expect(replay).to_be_focused()
        self.page.keyboard.down("Space")
        other.get_by_role("button", name="开始短休").click()
        expect(replay).to_have_count(0)
        self.page.keyboard.up("Space")
        expect(self.page.get_by_role("button", name="暂停")).to_be_focused()
        expect(self.page.get_by_role("status")).to_have_text("短休中")
        self.page.keyboard.press("Space")
        expect(self.page.get_by_role("status")).to_have_text("短休已暂停")
        self.page.get_by_role("button", name="恢复默认时长").focus()
        other.get_by_role("button", name="恢复默认时长").click()
        expect(self.page.get_by_role("slider", name="专注时长")).to_be_focused()
        self.check("05:00", 1)

    def focus_defaults_in_short_window(self):
        self.page.set_viewport_size({"width": 480, "height": 260})
        self.page.evaluate("document.documentElement.style.fontSize = '200%'")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.page.get_by_role("button", name="近 7 天").focus()
        self.page.keyboard.press("Tab")
        defaults = self.page.get_by_role("button", name="恢复默认时长")
        expect(defaults).to_be_focused()
        return defaults, other

    def test_remote_reset_keeps_visible_keyboard_focus_on_a_short_screen(self):
        defaults, other = self.focus_defaults_in_short_window()
        defaults.evaluate("button => button.scrollIntoView({ block: 'end' })")
        expect(defaults).to_be_in_viewport(ratio=1)
        other.get_by_role("button", name="恢复默认时长").click()
        slider = self.page.get_by_role("slider", name="专注时长")
        expect(slider).to_be_focused()
        expect(slider).to_be_in_viewport(ratio=1)
        self.page.keyboard.press("ArrowRight")
        self.check("26:00", 0)

    def test_remote_reset_respects_scrolling_away_from_a_focused_action(self):
        defaults, other = self.focus_defaults_in_short_window()
        self.page.evaluate("window.scrollTo(0, 0)")
        expect(defaults).not_to_be_in_viewport()
        other.get_by_role("button", name="恢复默认时长").click()
        expect(self.page.get_by_role("slider", name="专注时长")).to_be_focused()
        self.assertEqual(self.page.evaluate("window.scrollY"), 0)
        self.check("25:00", 0)

    def test_pause_keeps_subsecond_remainder(self):
        self.click("开始")
        self.clock.run_for(1_750)
        self.click("暂停")
        self.clock.fast_forward(120_000)
        self.check("00:59", 0)
        self.click("继续")
        self.clock.run_for(250)
        self.check("00:58", 0)
        self.clock.fast_forward(58_000)
        self.check("00:00", 1)

    def test_pause_at_start_and_after_deadline(self):
        self.click("开始")
        self.click("暂停")
        self.page.reload()
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.click("继续")
        now = self.page.evaluate("Date.now()")
        self.clock.set_system_time(datetime.fromtimestamp(now / 1000 + 60, timezone.utc))
        self.click("暂停")  # The deadline passed before the timeout ran.
        self.check("00:00", 1)
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.clock.fast_forward(60_000)
        self.page.reload()
        self.check("00:00", 1)

    def test_held_pause_cannot_start_the_next_round_at_the_deadline(self):
        for index, device in enumerate(("keyboard", "pointer")):
            self.click("开始" if index == 0 else "重来")
            self.clock.fast_forward(59_890)
            pause = self.page.get_by_role("button", name="暂停", exact=True)
            if device == "keyboard":
                pause.focus()
                self.page.keyboard.down("Space")
            else:
                pause.hover()
                self.page.mouse.down()
            self.clock.fast_forward(220)
            self.check("00:00", index + 1)
            if device == "keyboard":
                self.page.keyboard.up("Space")
            else:
                self.page.mouse.up()
            self.check("00:00", index + 1)
            expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.click("开始短休")
        self.check("05:00", 2)

    def test_delivered_pause_cannot_turn_held_space_into_resume_before_paint(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        pause = self.page.get_by_role("button", name="暂停")
        pause.focus()
        pause.evaluate("""button => {
            button.dispatchEvent(new KeyboardEvent("keydown", { key: " ", bubbles: true }));
            const current = JSON.parse(localStorage["pomodoro:v1"]);
            Object.assign(current.timer, { deadline: null, paused: true, remainingMs: 47_211 });
            delete current.timer.runId;
            delete current.observedAt;
            localStorage.setItem("pomodoro:v1", JSON.stringify(current));
            document.dispatchEvent(new Event("visibilitychange"));
            button.click();
        }""")
        self.clock.fast_forward(60_000)
        self.check("00:48", 0)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage['pomodoro:v1']).timer.remainingMs"), 47_211)

    def test_held_control_cannot_reset_or_pause_a_new_round_from_another_tab(self):
        self.click("开始")
        self.clock.fast_forward(3_000)
        self.click("重置")
        other = self.page.context.new_page()
        other.goto(BASE)
        for button in ("撤销重置", "暂停", "短休"):
            self.page.get_by_role("button", name=button, exact=True).focus()
            self.page.keyboard.down("Space")
            if button != "撤销重置":
                other.get_by_role("button", name="重置", exact=True).click()
            other.get_by_role("button", name="开始", exact=True).click()
            saved = other.evaluate("localStorage.getItem('pomodoro:v1')")
            expect(self.page.get_by_role("status")).to_have_text("专注中")
            self.clock.fast_forward(2_000)
            self.check("00:58", 0)
            self.page.keyboard.up("Space")
            expect(self.page.get_by_role("status")).to_have_text("专注中")
            self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.click("暂停")
        self.check("00:58", 0)

    def test_holding_enter_or_crossing_a_tick_has_only_one_effect(self):
        start = self.page.get_by_role("button", name="开始", exact=True)
        start.focus()
        self.page.keyboard.down("Enter")
        self.clock.fast_forward(1_250)
        self.page.keyboard.down("Enter")  # Auto-repeat while the same key is held.
        self.page.keyboard.up("Enter")
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.page.keyboard.down("Space")
        self.clock.fast_forward(1_250)
        self.page.keyboard.up("Space")
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.check("00:58", 0)
        self.page.keyboard.press("Enter")
        self.clock.fast_forward(57_500)
        self.check_today(1, 1)

    def test_held_enter_toggles_the_theme_history_and_backup_only_once(self):
        history = self.page.get_by_role("button", name="近 7 天")
        for target in (self.page.locator("header button"), history, self.page.locator("summary")):
            target.focus()
            target.evaluate("el => { window.activations = 0; el.addEventListener('click', () => activations++); }")
            for _ in range(4):
                self.page.keyboard.down("Enter")
            self.page.keyboard.up("Enter")
            self.assertEqual(self.page.evaluate("activations"), 1)
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")
        expect(history).to_have_attribute("aria-expanded", "true")
        expect(self.page.get_by_role("button", name="导出备份")).to_be_visible()
        self.page.keyboard.press("Enter")
        expect(self.page.get_by_role("button", name="导出备份")).to_be_hidden()

    def test_auto_repeat_still_works_in_the_backup_editor_and_duration_slider(self):
        slider = self.page.get_by_role("slider", name="专注时长")
        slider.focus()
        for _ in range(3):
            self.page.keyboard.down("ArrowRight")
        self.page.keyboard.up("ArrowRight")
        expect(slider).to_have_value("4")
        self.page.locator("summary").click()
        self.click("粘贴备份")
        field = self.page.get_by_role("textbox", name="粘贴备份内容")
        field.fill("draft")
        field.press("End")
        for _ in range(3):
            self.page.keyboard.down("Enter")
        self.page.keyboard.up("Enter")
        expect(field).to_have_value("draft\n\n\n")

    def test_old_press_cannot_start_focus_after_missing_a_whole_break(self):
        self.check_repeated_break("开始专注", deliver_last=False)

    def test_receiving_only_the_new_completion_invalidates_held_replay(self):
        self.check_repeated_break("重来", deliver_last=True)

    def check_repeated_break(self, label, deliver_last):
        self.page.get_by_role("slider", name="短休时长").press("Home")
        self.click("短休")
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.page.add_init_script("""{
            window.waiting = true;
            for (const name of ['storage', 'focus', 'visibilitychange', 'pageshow']) {
                window.addEventListener(name, e => { if (window.waiting) e.stopImmediatePropagation(); }, true);
            }
        }""")
        self.page.reload()
        other = self.page.context.new_page()
        other.goto(BASE)
        saved = "JSON.parse(localStorage['pomodoro:v1'])"
        first = self.page.evaluate(saved)
        button = self.page.get_by_role("button", name=label, exact=True)
        if deliver_last:
            button.hover()
            self.page.mouse.down()
        else:
            button.focus()
            self.page.keyboard.down("Space")
        other.get_by_role("button", name="重来").click()
        expect(other.get_by_role("status")).to_have_text("短休中")
        self.clock.fast_forward(60_000)
        expect(other.get_by_role("status")).to_have_text("短休已结束")
        latest = other.evaluate(saved)
        self.assertEqual(first["timer"], latest["timer"])
        self.assertNotEqual(first["completedRun"], latest["completedRun"])
        if deliver_last:
            self.page.evaluate("""() => {
                window.waiting = false;
                window.dispatchEvent(new StorageEvent("storage", {key: "pomodoro:v1"}));
            }""")
            self.page.mouse.up()
        else:
            self.page.keyboard.up("Space")
        self.assertEqual(self.page.evaluate(saved), latest)
        expect(self.page.get_by_role("status")).to_have_text("短休已结束")
        button.click()
        self.check("01:00", 0)
        expect(self.page.get_by_role("status")).to_have_text("短休中" if deliver_last else "专注中")

    def test_held_start_only_accepts_the_duration_selected_at_press(self):
        other = self.page.context.new_page()
        other.goto(BASE)
        start = self.page.get_by_role("button", name="开始", exact=True)
        start.focus()
        self.page.keyboard.down("Space")
        other.get_by_role("slider", name="专注时长").press("ArrowRight")
        self.check("02:00", 0)
        self.page.keyboard.up("Space")
        expect(self.page.get_by_role("status")).to_have_text("专注")
        start.press("Space")
        self.clock.fast_forward(120_000)
        self.check("00:00", 1)

        for label, mode in (("开始短休", "短休"), ("重来", "专注")):
            button = self.page.get_by_role("button", name=label, exact=True)
            button.hover()
            self.page.mouse.down()
            other.get_by_role("slider", name=mode + "时长").press("End")
            expect(self.page.get_by_role("slider", name=mode + "时长")).to_have_value("60")
            self.page.mouse.up()
            expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.click("开始短休")
        self.check("60:00", 1)
        expect(self.page.get_by_role("status")).to_have_text("短休中")

    def test_missed_change_during_a_press_updates_the_plan_before_start_or_replay(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        other = self.delay_tab_events()
        for label, mode in (("重来", "专注"), ("开始短休", "短休")):
            self.page.get_by_role("button", name=label, exact=True).hover()
            self.page.mouse.down()
            other.get_by_role("slider", name=mode + "时长").press("End")
            field = self.page.get_by_role("slider", name=mode + "时长")
            expect(field).not_to_have_value("60")
            self.page.mouse.up()
            expect(field).to_have_value("60")
            for tab in (self.page, other):
                expect(tab.get_by_role("status")).to_have_text("专注已完成")
        expect(self.page.locator("#next-step")).to_have_text("建议短休 60 分钟")
        self.click("重来")
        self.check("60:00", 1)
        expect(self.page.get_by_role("status")).to_have_text("专注中")

    def test_press_refreshes_an_earlier_edit_before_starting_the_proposed_break(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        other = self.delay_tab_events()
        other.get_by_role("slider", name="短休时长").press("ArrowRight")
        plan = self.page.locator("#next-step")
        expect(plan).to_have_text("建议短休 5 分钟")
        self.page.get_by_role("button", name="开始短休").focus()
        self.page.keyboard.down("Space")
        expect(plan).to_have_text("建议短休 6 分钟")
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.page.keyboard.up("Space")
        self.check("06:00", 1)
        expect(other).to_have_title("06:00 短休中 · 番茄钟")

    def test_single_enter_uses_the_edit_made_before_the_press(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        other = self.delay_tab_events()
        # A late completion claim can independently read the new setting.
        # Keep it pending so the Enter handler must pick up the missed edit.
        self.hold_notice_database()
        for label, mode, minutes in (("重来", "专注", 2), ("开始短休", "短休", 6)):
            other.get_by_role("slider", name=mode + "时长").press("ArrowRight")
            expect(self.page.get_by_role("slider", name=mode + "时长")).not_to_have_value(str(minutes))
            self.page.get_by_role("button", name=label, exact=True).press("Enter")
            expect(self.page.get_by_role("status")).to_have_text(mode + "中")
            expect(other).to_have_title(f"0{minutes}:00 {mode}中 · 番茄钟")
            self.clock.fast_forward(minutes * 60_000)
            self.check("00:00", 2)
        self.page.evaluate("releaseNotice()")
        self.page.wait_for_function("window.released")

    def test_single_enter_after_the_notice_has_already_picked_up_the_edit(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        other = self.delay_tab_events()
        self.hold_notice_database()
        self.watch_completion(self.page)
        self.page.evaluate("attend(true, true)")
        other.evaluate("document.hasFocus = () => false")
        self.click("重来")
        self.clock.fast_forward(60_000)
        self.check("00:00", 2)
        other.get_by_role("slider", name="短休时长").press("ArrowRight")
        field = self.page.get_by_role("slider", name="短休时长")
        expect(field).to_have_value("5")
        self.page.evaluate("releaseNotice()")
        self.page.wait_for_function("window.released")
        expect(field).to_have_value("6")
        self.assertEqual(self.page.evaluate("notices"), ["专注已完成。可以开始短休。"])
        self.page.get_by_role("button", name="开始短休").press("Enter")
        self.check("06:00", 2)
        expect(other).to_have_title("06:00 短休中 · 番茄钟")

    def test_local_minute_commit_and_unrelated_edits_still_allow_one_press(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.page.get_by_role("spinbutton", name="短休分钟数").fill("3")
        self.click("开始短休")
        self.check("03:00", 1)
        self.clock.fast_forward(7_200)
        self.click("暂停")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.page.get_by_role("button", name="继续").focus()
        self.page.keyboard.down("Space")
        other.get_by_role("slider", name="短休时长").press("End")
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("60")
        self.page.keyboard.up("Space")
        expect(self.page.get_by_role("status")).to_have_text("短休中")
        self.check("02:53", 1)

    def test_reset_then_type_minutes_and_start_in_one_click(self):
        self.click("开始")
        self.clock.fast_forward(10_000)
        self.click("重置")
        undo = self.page.get_by_role("button", name="撤销重置")
        expect(undo).to_be_visible()
        self.page.get_by_role("spinbutton", name="专注分钟数").fill("3")
        self.click("开始")  # Blur commits the new duration and dismisses Undo.
        expect(undo).to_have_count(0)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(180_000)
        self.check_today(1, 3)

    def test_undo_reset_freezes_progress_without_changing_next_duration(self):
        self.click("开始")
        self.clock.fast_forward(12_250)
        self.page.get_by_role("slider", name="专注时长").press("ArrowRight")
        self.page.get_by_role("button", name="重置", exact=True).press("Enter")
        self.check("02:00", 0)
        undo = self.page.get_by_role("button", name="撤销重置")
        expect(undo).to_be_focused()
        expect(undo).to_have_accessible_description("找回专注 00:48，保持暂停")
        self.clock.fast_forward(120_000)
        self.page.keyboard.press("Space")
        self.check("00:48", 0)
        expect(self.page.get_by_role("button", name="继续")).to_be_focused()
        expect(self.page.get_by_text("下轮专注 2 分钟")).to_be_visible()
        expect(undo).to_have_count(0)
        self.page.reload()
        self.click("继续")
        self.clock.fast_forward(47_749)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.check_today(1, 1)
        self.click("重来")
        self.check("02:00", 1)

    def test_undo_mode_change_recovers_paused_break_but_not_an_expired_focus(self):
        self.click("开始")
        self.clock.set_system_time(datetime(2026, 1, 1, 0, 2, tzinfo=timezone.utc))
        self.click("短休")
        self.check("05:00", 1)
        self.check_today(1, 1)
        undo = self.page.get_by_role("button", name="撤销切换")
        expect(undo).to_have_count(0)
        self.click("开始")
        self.clock.fast_forward(30_400)
        self.click("暂停")
        self.click("长休")
        self.check("15:00", 1)
        self.clock.fast_forward(900_000)
        undo.click()
        self.check("04:30", 1)
        expect(self.page.get_by_role("status")).to_have_text("短休已暂停")
        self.click("继续")
        self.clock.fast_forward(269_600)
        self.check("00:00", 1)
        self.check_today(1, 1)

    def test_reset_undo_is_local_and_cannot_overwrite_a_missed_start(self):
        other = self.delay_tab_events()
        self.click("开始")
        self.clock.fast_forward(15_000)
        self.click("重置")
        undo = self.page.get_by_role("button", name="撤销重置")
        expect(undo).to_be_visible()
        expect(other.get_by_role("button", name="撤销重置")).to_have_count(0)
        other.get_by_role("button", name="开始", exact=True).click()
        self.clock.fast_forward(5_000)
        saved = other.evaluate("localStorage.getItem('pomodoro:v1')")
        undo.click()
        self.check("00:55", 0)
        expect(undo).to_have_count(0)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.clock.fast_forward(55_000)
        self.check_today(1, 1)

    def test_reset_undo_expires_after_an_unseen_start_and_second_reset(self):
        self.check_expired_undo(switch=False)

    def test_switch_undo_expires_after_an_unseen_start_and_reset_of_the_break(self):
        self.check_expired_undo(switch=True)

    def check_expired_undo(self, switch):
        self.click("开始")
        self.clock.fast_forward(12_789)
        if switch:
            self.click("暂停")
        other = self.delay_tab_events()
        self.click("短休" if switch else "重置")
        mode = "短休" if switch else "专注"
        expect(other.get_by_role("status")).to_have_text(mode)
        undo = self.page.get_by_role("button", name="撤销切换" if switch else "撤销重置")
        expect(undo).to_be_visible()
        saved = "localStorage.getItem('pomodoro:v1')"
        before = other.evaluate(saved)
        other.get_by_role("button", name="开始", exact=True).click()
        other.get_by_role("button", name="重置").click()
        self.assertEqual(other.evaluate(saved), before)
        if switch:
            undo.press("Space")
        else:
            undo.click()
        self.assertEqual(other.evaluate(saved), before)
        expect(undo).to_have_count(0)
        expect(self.page.get_by_role("status")).to_have_text(mode)
        self.click("开始")
        expect(self.page.get_by_role("status")).to_have_text(mode + "中")

    def test_reset_undo_ends_on_edit_new_round_or_reload(self):
        undo = self.page.get_by_role("button", name="撤销重置")
        for action in ("edit", "start", "reload"):
            self.click("开始")
            self.clock.fast_forward(3_000)
            self.click("重置")
            expect(undo).to_be_visible()
            if action == "edit":
                self.page.get_by_role("slider", name="短休时长").press("Home")
            elif action == "start":
                self.click("开始")
                expect(undo).to_have_count(0)
                self.clock.fast_forward(60_000)
                self.click("重置")
            else:
                self.page.reload()
            expect(undo).to_have_count(0)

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
            expect(self.page.get_by_role("status")).to_have_text(f"{mode}已结束")
            expect(self.page).to_have_title(f"{mode}已结束 · 番茄钟")

    def test_reload_preserves_running_round_and_next_duration(self):
        self.click("开始")
        self.clock.fast_forward(12_000)
        self.page.get_by_role("slider").first.press("ArrowRight")
        self.page.reload()
        self.check("00:48", 0)
        self.clock.fast_forward(48_000)
        self.check("00:00", 1)
        self.page.reload()
        self.check("00:00", 1)
        self.click("重来")
        self.check("02:00", 1)

    def rewind_clock(self, seconds=30):
        now = self.page.evaluate("Date.now()")
        self.clock.set_system_time(datetime.fromtimestamp(now / 1000 - seconds, timezone.utc))

    def test_running_timer_is_ready_for_clock_changes_at_page_load(self):
        self.click("开始")
        self.clock.fast_forward(8_057)
        self.page.add_init_script("""window.addEventListener('load', () => {
            window.timerAtLoad = document.querySelector('[role=timer]')?.textContent;
        })""")
        self.page.reload()
        self.assertEqual(self.page.evaluate("window.timerAtLoad"), "00:52")
        self.rewind_clock()
        self.page.evaluate("window.dispatchEvent(new Event('focus'))")
        self.clock.fast_forward(4_732)
        self.click("暂停")
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.remainingMs"), 47_211)

    def test_clock_rollback_then_immediate_reload_keeps_remaining_time(self):
        self.click("开始")
        self.clock.fast_forward(10_750)
        self.page.get_by_role("slider").first.press("ArrowRight")
        self.rewind_clock()
        self.page.reload()  # No tick after the clock changed.
        self.check("00:50", 0)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(49_249)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.check("00:00", 1)
        self.page.reload()
        self.check_today(1, 1)
        self.click("重来")
        self.check("02:00", 1)

    def test_clock_rollback_after_halfway_does_not_freeze_or_extend_a_round(self):
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(40_000)
        self.rewind_clock()
        self.clock.fast_forward(1_000)
        self.check("00:19", 0)
        expect(other.get_by_role("timer")).to_have_text("00:19")
        self.page.reload()
        self.check("00:19", 0)
        self.clock.fast_forward(19_000)
        self.check("00:00", 1)
        expect(other.get_by_role("status")).to_have_text("专注已完成")
        self.page.reload()
        self.check_today(1, 1)

    def test_clock_rollback_before_pause_and_during_break(self):
        self.click("开始")
        self.clock.fast_forward(20_000)
        self.clock.run_for(750)
        self.rewind_clock()
        self.click("暂停")
        self.clock.fast_forward(60_000)
        self.page.reload()
        self.check("00:40", 0)
        self.click("继续")
        self.clock.fast_forward(39_250)
        self.click("开始短休")
        self.clock.fast_forward(15_000)
        self.rewind_clock()
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.clock.fast_forward(285_000)
        expect(self.page.get_by_role("status")).to_have_text("短休已结束")
        self.page.reload()
        self.check_today(1, 1)

    def test_clock_rollback_while_away_uses_last_seen_remainder_and_corrected_day(self):
        self.clock.set_system_time(datetime(2026, 1, 1, 15, 59, 15, tzinfo=timezone.utc))
        self.click("开始")  # Original deadline 00:00:15 in Taipei.
        self.clock.fast_forward(10_000)
        self.page.goto("about:blank")
        self.rewind_clock()
        self.page.goto(BASE)
        self.check("00:50", 0)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(50_000)
        self.check_today(1, 1)
        self.clock.fast_forward(30_000)
        self.page.reload()
        self.check("00:00", 1)
        self.check_today(0, 0)
        day = self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.daily.day")
        self.assertEqual(day, "2026-1-1")

    def test_clock_rollback_after_hidden_tab_is_discarded_without_pagehide(self):
        self.click("开始")
        self.clock.fast_forward(18_250)
        # A mobile browser can discard a background tab without sending pagehide.
        left = self.page.evaluate("""() => {
            Object.defineProperty(document, 'visibilityState', {value: 'hidden'});
            document.dispatchEvent(new Event('visibilitychange'));
            const stop = event => event.stopImmediatePropagation();
            document.addEventListener('visibilitychange', stop, true);
            window.addEventListener('pagehide', stop, true);
            const point = JSON.parse(localStorage.getItem('pomodoro:checkpoint'));
            return point.deadline - point.seen;
        }""")
        self.assertEqual(left, 41_750)
        self.page.goto("about:blank")
        self.rewind_clock()
        self.page.goto(BASE)
        self.check("00:42", 0)
        self.clock.fast_forward(41_749)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.check("00:00", 1)
        self.page.reload()
        self.check_today(1, 1)

    def test_hidden_tab_immediately_commits_clock_correction_unless_another_tab_paused(self):
        self.page.add_init_script("""window.addEventListener('storage',
            event => event.stopImmediatePropagation(), true)""")
        self.page.reload()
        self.click("开始")
        self.clock.fast_forward(12_000)
        self.rewind_clock()
        hide = """() => {
            Object.defineProperty(document, 'visibilityState', {value: 'hidden'});
            document.dispatchEvent(new Event('visibilitychange'));
            return JSON.parse(localStorage.getItem('pomodoro:v1')).timer;
        }"""
        timer = self.page.evaluate(hide)
        self.assertEqual(timer["deadline"] - self.page.evaluate("Date.now()"), 48_000)
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(1_000)
        other.get_by_role("button", name="暂停").click()
        self.rewind_clock()
        timer = self.page.evaluate(hide)
        self.assertIsNone(timer["deadline"])
        self.assertEqual(timer["remainingMs"], 47_000)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.page.reload()
        self.check("00:47", 0)

    def test_clock_rollback_on_stale_page_cannot_overwrite_other_tabs_pause(self):
        self.page.add_init_script("""window.addEventListener('storage',
            event => event.stopImmediatePropagation(), true)""")
        self.page.reload()
        self.click("开始")
        self.clock.fast_forward(12_000)
        other = self.page.context.new_page()
        other.goto(BASE)
        other.get_by_role("button", name="暂停").click()
        self.rewind_clock()
        self.page.reload()
        self.check("00:48", 0)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.clock.fast_forward(90_000)
        self.check("00:48", 0)
        self.check_today(0, 0)

    def test_clock_rollback_new_tab_before_the_next_tick_uses_live_progress(self):
        self.click("开始")
        self.clock.fast_forward(10_000)
        self.rewind_clock()
        other = self.page.context.new_page()
        other.goto(BASE)
        expect(other.get_by_role("timer")).to_have_text("00:50")
        self.clock.fast_forward(50_000)
        self.check("00:00", 1)
        expect(other.get_by_text("累计 1 轮", exact=True)).to_be_visible()
        self.page.reload()
        self.check_today(1, 1)

    def miss_setting_then_rewind(self, pause=False):
        self.click("开始")
        other = self.delay_tab_events()
        self.clock.fast_forward(10_000)
        other.get_by_role("slider", name="短休时长").press("ArrowRight")
        if pause:
            other.get_by_role("button", name="暂停", exact=True).click()
        other.close()
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("5")
        self.rewind_clock()

    def test_wake_at_corrected_deadline_with_a_missed_duration_edit(self):
        self.miss_setting_then_rewind()
        self.clock.fast_forward(50_000)  # First callback since the rollback.
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("6")
        self.check("00:00", 1)
        self.check_today(1, 1)
        self.clock.fast_forward(3_600_000)
        self.page.reload()
        self.check_today(1, 1)
        self.click("开始短休")
        self.check("06:00", 1)

    def test_missed_settings_cannot_credit_the_uncorrected_day_after_sleep(self):
        self.clock.set_system_time(datetime(2026, 1, 1, 15, 59, 20, tzinfo=timezone.utc))
        self.miss_setting_then_rewind()
        self.clock.fast_forward(90_000)  # Past both 23:59:50 and the old 00:00:20.
        self.check("00:00", 1)
        self.check_today(0, 0)
        self.page.reload()
        day = self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.daily")
        self.assertEqual(day, {"day": "2026-1-1", "rounds": 1, "minutes": 1})

    def test_clock_correction_after_missed_edit_keeps_a_pause_from_either_tab(self):
        self.miss_setting_then_rewind(pause=True)
        self.clock.fast_forward(50_000)
        self.check("00:50", 0)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.click("重置")
        self.page.get_by_role("slider", name="短休时长").press("ArrowLeft")
        self.miss_setting_then_rewind()
        self.click("暂停")
        self.page.reload()
        self.check("00:50", 0)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")

    def test_stale_pause_cannot_stop_a_new_round_at_the_corrected_deadline(self):
        self.click("开始")
        other = self.delay_tab_events()
        self.rewind_clock()
        other.get_by_role("button", name="重置").click()
        other.get_by_role("button", name="开始", exact=True).click()
        saved = other.evaluate("localStorage.getItem('pomodoro:v1')")
        self.click("暂停")
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.clock.fast_forward(60_000)
        self.check("00:00", 1)

    def test_pause_arriving_between_first_render_and_storage_subscription(self):
        self.click("开始")
        self.clock.fast_forward(10_000)
        other = self.page.context.new_page()
        other.add_init_script("""(() => {
            // Simulate the other tab's pause arriving before listeners are ready.
            window.addEventListener('pageshow', e => e.stopImmediatePropagation(), true);
            const listen = window.addEventListener;
            window.addEventListener = function(type, ...args) {
                if (type === 'storage' && document.querySelector('[role=timer]')) {
                    window.addEventListener = listen;
                    const save = JSON.parse(localStorage.getItem('pomodoro:v1'));
                    save.timer.remainingMs = save.timer.deadline - Date.now();
                    save.timer.deadline = null;
                    save.timer.paused = true;
                    localStorage.setItem('pomodoro:v1', JSON.stringify(save));
                }
                return listen.call(this, type, ...args);
            };
        })()""")
        other.goto(BASE)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        self.clock.fast_forward(60_000)
        expect(other.get_by_role("timer")).to_have_text("00:50")
        self.check("00:50", 0)

    def resume_without_checkpoint(self, mode, rewind):
        self.click(mode)
        self.page.get_by_role("slider", name=mode + "时长").press("Home")
        self.click("开始")
        self.clock.fast_forward(23_456)
        self.click("暂停")
        self.clock.fast_forward(4_100)
        self.page.evaluate("""() => {
            const set = Storage.prototype.setItem;
            Storage.prototype.setItem = function(key, value) {
                if (key === 'pomodoro:checkpoint') throw new DOMException('full', 'QuotaExceededError');
                return set.call(this, key, value);
            };
        }""")
        self.click("继续")
        self.clock.fast_forward(8_978)
        self.page.goto("about:blank")
        self.rewind_clock(rewind)
        self.page.goto(BASE)
        expect(self.page.get_by_role("status")).to_have_text(mode + "中")
        self.check("00:37", 0)
        self.clock.fast_forward(36_543)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.page.reload()
        self.check("00:00", 1 if mode == "专注" else 0)

    def test_missing_checkpoint_does_not_restore_more_than_the_resumed_time(self):
        self.resume_without_checkpoint("专注", 30)

    def test_missing_checkpoint_does_not_reset_a_break_after_large_rollback(self):
        self.resume_without_checkpoint("短休", 60)

    def test_clock_observation_does_not_change_legacy_pause_identity(self):
        self.click("开始")
        before = self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer")
        self.clock.fast_forward(12_789)
        self.rewind_clock()
        self.page.evaluate("window.dispatchEvent(new Event('focus'))")
        corrected = self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer")
        self.assertEqual(corrected["deadline"], before["deadline"] - 30_000)
        # An older window matches a pending pause by reversing only the
        # correction and comparing the serialized running timer.
        corrected["deadline"] = corrected.pop("recoveredFrom")
        self.assertEqual(list(corrected.items()), list(before.items()))

    def test_damaged_checkpoint_after_second_rollback_keeps_last_correction(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.rewind_clock()
        self.page.evaluate("dispatchEvent(new Event('focus'))")
        self.check("00:48", 0)
        self.page.goto("about:blank")
        self.rewind_clock()
        self.page.add_init_script("localStorage.setItem('pomodoro:checkpoint', '{invalid')")
        self.page.goto(BASE)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.click("暂停")
        saved = self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer")
        self.assertEqual(saved["remainingMs"], 47_211)
        self.assertNotIn("observedAt", saved)
        self.assertNotIn("recoveredFrom", saved)
        self.assertNotIn("observedAt", self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1'))"))

    def test_unsaved_break_cannot_overwrite_the_saved_focus_checkpoint(self):
        self.click("开始")
        self.clock.fast_forward(20_345)
        self.page.evaluate("window.dispatchEvent(new Event('pagehide'))")
        original = self.page.evaluate("localStorage.getItem('pomodoro:checkpoint')")
        self.block_timer_writes()
        self.click("短休")
        self.click("开始")
        self.clock.fast_forward(4_321)
        expect(self.page.get_by_role("status")).to_have_text("短休中")
        expect(self.page.get_by_role("note")).to_be_visible()
        self.page.evaluate("window.dispatchEvent(new Event('pagehide'))")
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:checkpoint')"), original)
        self.page.goto("about:blank")
        self.rewind_clock()
        self.page.goto(BASE)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(39_654)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.check_today(1, 1)

    def test_unsaved_settings_still_allow_the_current_round_to_checkpoint(self):
        self.click("开始")
        self.clock.fast_forward(20_345)
        self.block_timer_writes()
        self.page.get_by_role("slider", name="短休时长").press("ArrowRight")
        expect(self.page.get_by_role("note")).to_be_visible()
        self.clock.fast_forward(4_321)
        self.page.goto("about:blank")
        self.rewind_clock()
        self.page.goto(BASE)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.click("暂停")
        saved = self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1'))")
        self.assertEqual(saved["timer"]["remainingMs"], 35_334)
        self.assertEqual(saved["durations"]["short"], 5)

    def test_corrupt_checkpoint_does_not_affect_recovery_or_cause_tick_writes(self):
        self.click("开始")
        self.clock.fast_forward(10_000)
        self.page.goto("about:blank")
        self.page.add_init_script("""(() => {
            localStorage.setItem('pomodoro:checkpoint', '{invalid');
            window.writes = 0;
            const write = Storage.prototype.setItem;
            Storage.prototype.setItem = function(...args) {
                window.writes++;
                return write.apply(this, args);
            };
        })()""")
        self.page.goto(BASE)
        self.check("00:50", 0)
        writes = self.page.evaluate("window.writes")
        self.assertEqual(writes, 1)  # The damaged checkpoint was replaced before first paint.
        self.clock.run_for(20_000)
        self.check("00:30", 0)
        self.assertEqual(self.page.evaluate("window.writes"), writes)

    def test_paused_break_survives_reopening(self):
        self.click("短休")
        self.page.get_by_role("slider").nth(1).press("Home")
        self.click("开始")
        self.clock.fast_forward(1_750)
        self.click("暂停")
        self.page.goto("about:blank")
        self.clock.fast_forward(120_000)
        self.page.goto(BASE)
        self.check("00:59", 0)
        expect(self.page.get_by_role("button", name="短休")).to_have_attribute("aria-pressed", "true")
        self.click("继续")
        self.clock.run_for(250)
        self.check("00:58", 0)
        self.clock.fast_forward(58_000)
        self.check("00:00", 0)

    def test_expiration_while_away_is_counted_once(self):
        self.click("开始")
        self.page.goto("about:blank")
        self.clock.fast_forward(180_000)
        self.page.goto(BASE)
        self.check("00:00", 1)
        expect(self.page).to_have_title("专注已完成 · 番茄钟")
        self.page.reload()
        self.check("00:00", 1)
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.click("重置")
        self.page.reload()
        self.check("01:00", 1)

    def test_tabs_share_pause_and_completion(self):
        other = self.page.context.new_page()
        other.goto(BASE)
        self.click("开始")
        expect(other.get_by_role("button", name="暂停")).to_be_visible()
        self.clock.fast_forward(20_000)
        other.get_by_role("button", name="暂停").click()
        expect(self.page.get_by_role("button", name="继续")).to_be_visible()
        self.clock.fast_forward(60_000)
        self.check("00:40", 0)
        self.click("继续")
        expect(other.get_by_role("button", name="暂停")).to_be_visible()
        self.clock.fast_forward(40_000)
        self.check("00:00", 1)
        expect(other.get_by_text("累计 1 轮", exact=True)).to_be_visible()
        expect(other.get_by_text("今日专注 1 轮 · 1 分钟", exact=True)).to_be_visible()
        expect(other).to_have_title("专注已完成 · 番茄钟")
        self.page.reload()
        self.check("00:00", 1)
        other.get_by_role("button", name="开始短休").click()
        expect(self.page).to_have_title("05:00 短休中 · 番茄钟")
        self.clock.fast_forward(300_000)
        self.check("00:00", 1)
        self.click("开始专注")
        expect(other).to_have_title("01:00 专注中 · 番茄钟")

    def delay_tab_events(self):
        self.page.add_init_script("""for (const name of ['storage', 'focus', 'visibilitychange', 'pageshow']) {
            window.addEventListener(name, e => e.stopImmediatePropagation(), true);
        }""")
        self.page.reload()
        other = self.page.context.new_page()
        other.goto(BASE)
        return other

    def test_delayed_tab_can_pause_and_resume_after_an_independent_duration_edit(self):
        self.click("开始")
        other = self.delay_tab_events()
        self.clock.fast_forward(12_250)
        other.get_by_role("slider", name="专注时长").press("ArrowRight")
        expect(self.page.get_by_role("slider", name="专注时长")).to_have_value("1")
        self.click("暂停")
        for tab in (self.page, other):
            expect(tab.get_by_role("status")).to_have_text("专注已暂停")
            expect(tab.get_by_role("slider", name="专注时长")).to_have_value("2")
        self.clock.fast_forward(60_000)
        self.check("00:48", 0)
        other.get_by_role("slider", name="短休时长").press("Home")
        self.click("继续")
        expect(other.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(47_750)
        self.check("00:00", 1)
        self.check_today(1, 1)
        other.get_by_role("slider", name="短休时长").press("ArrowRight")
        self.click("开始短休")
        expect(other).to_have_title("02:00 短休中 · 番茄钟")
        self.page.reload()
        self.check("02:00", 1)

    def test_delayed_tab_cannot_apply_an_old_button_to_another_round(self):
        self.click("开始")
        other = self.delay_tab_events()
        self.clock.fast_forward(10_000)
        other.get_by_role("button", name="暂停", exact=True).click()
        self.click("暂停")  # Do not resume a round already paused elsewhere.
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        other.get_by_role("button", name="重置", exact=True).click()
        self.click("继续")
        expect(self.page.get_by_role("status")).to_have_text("专注")
        self.check("01:00", 0)
        other.get_by_role("button", name="开始", exact=True).click()
        self.click("开始")
        self.clock.fast_forward(3_000)
        other.get_by_role("button", name="重置", exact=True).click()
        other.get_by_role("button", name="开始", exact=True).click()
        self.click("暂停")  # Same mode and duration, different deadline.
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(60_000)
        self.check_today(1, 1)
        other.reload()
        expect(other.get_by_text("累计 1 轮", exact=True)).to_be_visible()

    def test_delayed_tab_combines_independent_edits_without_reverting_a_pause(self):
        self.click("开始")
        other = self.delay_tab_events()
        self.clock.fast_forward(10_000)
        other.get_by_role("button", name="暂停", exact=True).click()
        other.get_by_role("slider", name="专注时长").press("ArrowRight")
        self.page.get_by_role("slider", name="长休时长").press("Home")
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.check("00:50", 0)
        expect(other.get_by_role("slider", name="长休时长")).to_have_value("1")
        expect(self.page.get_by_role("slider", name="专注时长")).to_have_value("2")
        other.get_by_role("slider", name="短休时长").press("Home")
        self.page.get_by_role("slider", name="短休时长").press("End")
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("1")
        self.page.reload()
        self.check("00:50", 0)

    def test_delayed_tab_resets_settings_only_if_they_are_still_current(self):
        self.click("开始")
        other = self.delay_tab_events()
        self.clock.fast_forward(15_000)
        other.get_by_role("button", name="暂停", exact=True).click()
        self.click("恢复默认时长")
        self.check("00:45", 0)
        expect(other.get_by_role("slider", name="专注时长")).to_have_value("25")
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        other.get_by_role("slider", name="长休时长").press("Home")
        self.click("长休")
        self.check("01:00", 0)
        expect(other.get_by_role("status")).to_have_text("长休")
        other.get_by_role("slider", name="专注时长").press("End")
        self.click("恢复默认时长")
        expect(self.page.get_by_role("slider", name="专注时长")).to_have_value("60")
        self.page.reload()
        self.check("01:00", 0)

    def test_stale_tab_cannot_finish_a_paused_round(self):
        # A suspended tab can miss the storage event and wake at the old deadline.
        self.page.add_init_script("""window.addEventListener('storage',
            event => event.stopImmediatePropagation(), true)""")
        self.page.reload()
        self.click("开始")
        self.clock.fast_forward(20_000)
        other = self.page.context.new_page()
        other.goto(BASE)
        other.get_by_role("button", name="暂停").click()
        expect(self.page.get_by_role("button", name="暂停")).to_be_visible()
        self.clock.fast_forward(40_000)
        self.check("00:40", 0)
        expect(self.page).to_have_title("00:40 专注已暂停 · 番茄钟")
        other.reload()
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        other.get_by_role("button", name="继续").click()
        self.page.evaluate("window.dispatchEvent(new Event('pageshow'))")
        expect(self.page).to_have_title("00:40 专注中 · 番茄钟")
        self.clock.fast_forward(40_000)
        self.check("00:00", 1)
        expect(other.get_by_text("累计 1 轮", exact=True)).to_be_visible()
        self.check_today(1, 1)

    def test_invalid_or_unavailable_storage_does_not_break_timer(self):
        self.page.evaluate("localStorage.setItem('pomodoro:v1', '{broken')")
        self.page.reload()
        self.check("25:00", 0)
        self.page.evaluate("""() => {
            const stored = JSON.parse(localStorage.getItem("pomodoro:v1"));
            stored.durations.focus = -2;
            localStorage.setItem("pomodoro:v1", JSON.stringify(stored));
        }""")
        self.page.reload()
        self.check("25:00", 0)
        self.page.add_init_script("""Object.defineProperty(window, "localStorage", {
            get() { throw new DOMException("Blocked", "SecurityError"); }
        })""")
        self.page.reload()
        expect(self.page.get_by_role("note")).to_contain_text("本地存储不可用")
        self.click("开始")
        self.clock.fast_forward(2_000)
        self.check("24:58", 0)

    def test_reopened_completion_is_saved_at_first_render(self):
        self.click("切到暗色")
        self.click("开始")
        self.page.goto("about:blank")
        self.clock.fast_forward(65_000)
        self.page.add_init_script("""(() => {
            const observer = new MutationObserver(() => {
                if (!document.querySelector('[role="timer"]')) return;
                observer.disconnect();
                window.firstTimer = JSON.parse(localStorage.getItem('pomodoro:v1')).timer;
                window.firstAppearance = [document.title, document.documentElement.dataset.theme];
            });
            observer.observe(document, {childList: true, subtree: true});
        })()""")
        self.page.goto(BASE)
        self.check("00:00", 1)
        first = self.page.evaluate("window.firstTimer")
        self.assertEqual(first["rounds"], 1)
        self.assertIsNone(first["deadline"])
        self.assertEqual(self.page.evaluate("window.firstAppearance"), ["专注已完成 · 番茄钟", "dark"])
        self.page.reload()
        self.check_today(1, 1)

    def test_temporary_read_failure_keeps_progress_and_retries_after_resume(self):
        self.click("开始")
        self.clock.fast_forward(25_000)
        self.page.evaluate("""() => {
            window.originalRead = Storage.prototype.getItem;
            Storage.prototype.getItem = () => { throw new DOMException('blocked', 'SecurityError'); };
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        expect(self.page.get_by_role("note")).to_be_visible()
        self.clock.fast_forward(5_000)
        self.check("00:30", 0)
        self.click("暂停")
        self.page.evaluate("""() => {
            Storage.prototype.getItem = window.originalRead;
            window.dispatchEvent(new Event('pageshow'));
        }""")
        expect(self.page.get_by_role("note")).to_have_count(0)
        self.clock.fast_forward(60_000)
        self.page.reload()
        self.check("00:30", 0)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")

    def block_timer_writes(self, page=None):
        (page or self.page).evaluate("""() => {
            const write = Storage.prototype.setItem;
            window.restoreWrites = () => {
                Storage.prototype.setItem = write;
                window.dispatchEvent(new Event('pageshow'));
            };
            Storage.prototype.setItem = function(key, value) {
                if (key === 'pomodoro:v1') throw new DOMException('full', 'QuotaExceededError');
                return write.call(this, key, value);
            };
        }""")

    def test_keyboard_pause_announces_storage_failure_even_with_backup_closed(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        live = self.page.evaluate_handle("Array.from(document.querySelectorAll('[aria-live=polite]'))")
        self.block_timer_writes()
        self.page.get_by_role("button", name="暂停").press("Space")
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        warning = self.page.get_by_role("note")
        expect(warning).to_contain_text("请导出备份")
        region = self.page.locator("[aria-live=polite][aria-atomic=true]").filter(has=warning)
        expect(region).to_have_count(1)
        self.assertTrue(region.evaluate("(el, previous) => previous.includes(el)", live))
        self.assertEqual(region.text_content(), warning.text_content())
        self.page.evaluate("restoreWrites()")
        expect(warning).to_have_count(0)
        self.page.reload()
        self.check("00:48", 0)

    def test_unsaved_pause_survives_other_tabs_setting_changes_and_retries(self):
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(12_250)
        self.block_timer_writes()
        self.click("暂停")
        self.page.get_by_role("slider", name="长休时长").press("Home")
        other.get_by_role("slider", name="专注时长").press("End")
        expect(self.page.get_by_role("slider", name="专注时长")).to_have_value("60")
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        expect(self.page.get_by_role("note")).to_contain_text("请导出备份")
        self.clock.fast_forward(10_000)
        self.check("00:48", 0)
        other.get_by_role("slider", name="短休时长").press("Home")
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("1")
        self.page.evaluate("restoreWrites()")
        expect(self.page.get_by_role("note")).to_have_count(0)
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        expect(other.get_by_role("slider", name="长休时长")).to_have_value("1")
        self.clock.fast_forward(60_000)
        self.page.reload()
        self.check("00:48", 0)
        self.click("继续")
        self.clock.fast_forward(47_750)
        self.check_today(1, 1)
        self.click("重来")
        self.check("60:00", 1)

    def test_unsaved_pause_is_retried_even_when_the_setting_change_matches(self):
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(5_000)
        self.block_timer_writes()
        self.click("暂停")
        self.page.get_by_role("slider", name="专注时长").press("End")
        other.get_by_role("slider", name="专注时长").press("End")
        self.page.evaluate("restoreWrites()")
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        self.page.reload()
        self.check("00:55", 0)

    def conflicting_pause(self):
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(12_789)
        self.block_timer_writes()
        self.click("暂停")
        for mode in ("短休", "长休"):
            self.page.get_by_role("slider", name=mode + "时长").press("ArrowRight")
        self.page.locator("summary").click()

        def edit(mode, value):
            field = other.get_by_role("spinbutton", name=mode + "分钟数")
            field.fill(value)
            field.press("Enter")
            expect(self.page.get_by_role("slider", name=mode + "时长")).to_have_value(value)

        edit("短休", "7")
        return other, edit

    def exported_session(self, label):
        with self.page.expect_download() as download:
            self.click(label)
        return json.loads(download.value.path().read_bytes())["session"]

    def test_conflicting_settings_preserve_the_original_unsaved_pause_for_export(self):
        other, edit = self.conflicting_pause()
        edit("长休", "17")
        self.page.evaluate("restoreWrites()")
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        self.clock.fast_forward(65_000)
        self.check("00:48", 0)
        expect(self.page.get_by_text("短休 6 分钟", exact=True)).to_be_visible()
        local = self.exported_session("导出未保存进度")
        shared = self.exported_session("导出备份")
        self.assertEqual(local["durations"], {"focus": 1, "short": 6, "long": 16})
        self.assertEqual(shared["durations"], {"focus": 1, "short": 7, "long": 17})
        self.assertEqual(local["timer"], shared["timer"])
        self.assertEqual(shared["timer"]["remainingMs"], 47_211)
        self.assertEqual(other.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1'))"), shared)
        expect(other.locator("summary")).not_to_contain_text("有未保存的进度")
        self.click("忽略")
        expect(self.page.get_by_role("button", name="导出未保存进度")).to_have_count(0)
        self.page.reload()
        self.check("00:48", 0)

    def test_reset_after_a_conflict_preserves_the_local_settings_and_never_restarts_the_timer(self):
        other, edit = self.conflicting_pause()
        edit("长休", "17")
        other.get_by_role("button", name="重置").click()
        expect(self.page.get_by_role("status")).to_have_text("专注")
        self.page.evaluate("restoreWrites()")
        local = self.exported_session("导出未保存进度")
        self.assertEqual(local["durations"], {"focus": 1, "short": 6, "long": 16})
        self.assertEqual(local["timer"]["remainingMs"], 47_211)
        self.clock.fast_forward(65_000)
        self.check("01:00", 0)
        expect(other.get_by_role("status")).to_have_text("专注")

    def prepare_delayed_events(self):
        self.page.add_init_script("""for (const name of ['storage', 'focus', 'visibilitychange', 'pageshow']) {
            window.addEventListener(name, e => { if (window.delayed) e.stopImmediatePropagation(); }, true);
        }""")
        self.page.reload()

    def delay_unsaved_edit(self):
        self.prepare_delayed_events()
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        saved = "JSON.parse(localStorage.getItem('pomodoro:v1')).timer"
        original = other.evaluate(saved)["deadline"]
        self.clock.fast_forward(12_789)
        self.page.evaluate("window.delayed = true")
        self.block_timer_writes()
        return other, original

    def delay_unsaved_pause(self):
        other, original = self.delay_unsaved_edit()
        self.click("暂停")
        self.check("00:48", 0)
        expect(self.page.get_by_role("note")).to_be_visible()
        other.get_by_role("slider", name="短休时长").press("ArrowRight")
        return other, original

    def correct_clock_while_pause_is_unsaved(self):
        other, original = self.delay_unsaved_pause()
        self.rewind_clock()
        other.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(other.get_by_role("timer")).to_have_text("00:48")
        corrected = other.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer")
        self.assertEqual(corrected["deadline"], original - 30_000)
        self.assertEqual(corrected["recoveredFrom"], original)
        return other

    def retry_unsaved_pause(self):
        self.page.evaluate("""() => {
            restoreWrites();
            window.delayed = false;
            window.dispatchEvent(new Event('focus'));
        }""")
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("6")
        expect(self.page.get_by_role("note")).to_have_count(0)

    def unsaved_setting_while_paused(self):
        self.prepare_delayed_events()
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.click("暂停")
        self.page.reload()
        other = self.page.context.new_page()
        other.goto(BASE)
        self.page.evaluate("window.delayed = true")
        self.block_timer_writes()
        self.page.get_by_role("slider", name="短休时长").press("ArrowRight")
        expect(self.page.get_by_role("note")).to_be_visible()
        return other

    def test_independent_durations_merge_on_a_shared_pause_after_reload(self):
        other = self.unsaved_setting_while_paused()
        saved = "JSON.parse(localStorage.getItem('pomodoro:v1'))"
        before = other.evaluate(saved)
        other.get_by_role("slider", name="长休时长").press("ArrowRight")
        self.page.evaluate("window.delayed = false; restoreWrites()")
        self.assertEqual(other.evaluate(saved), {**before, "durations": {"focus": 1, "short": 6, "long": 16}})
        expect(self.page.get_by_role("note")).to_have_count(0)
        self.page.locator("summary").click()
        expect(self.page.get_by_role("button", name="导出未保存进度")).to_have_count(0)
        self.page.reload()
        self.check("00:48", 0)
        self.click("继续")
        self.clock.fast_forward(47_211)
        self.check_today(1, 1)
        self.click("开始短休")
        self.check("06:00", 1)

    def test_paused_duration_conflict_preserves_both_choices_and_other_edits(self):
        other = self.unsaved_setting_while_paused()
        self.page.get_by_role("slider", name="专注时长").press("ArrowRight")
        other.get_by_role("slider", name="短休时长").press("End")
        self.page.evaluate("window.delayed = false; restoreWrites()")
        self.page.locator("summary").click()
        local = self.exported_session("导出未保存进度")
        shared = self.exported_session("导出备份")
        self.assertEqual(local["durations"], {"focus": 2, "short": 6, "long": 15})
        self.assertEqual(shared["durations"], {"focus": 2, "short": 60, "long": 15})
        self.assertEqual(local["timer"], shared["timer"])
        self.assertEqual(shared["timer"]["remainingMs"], 47_211)

    def test_unsaved_setting_cannot_follow_a_new_pause_with_the_same_remainder(self):
        other = self.unsaved_setting_while_paused()
        saved = "localStorage.getItem('pomodoro:v1')"
        before = other.evaluate(saved)
        other.get_by_role("button", name="继续").click()
        other.get_by_role("button", name="暂停").click()
        self.assertEqual(other.evaluate(saved), before)
        self.page.evaluate("window.delayed = false; restoreWrites()")
        self.assertEqual(other.evaluate(saved), before)
        self.page.locator("summary").click()
        self.assertEqual(self.exported_session("导出未保存进度")["durations"]["short"], 6)

    def test_paused_settings_stay_exportable_if_the_checkpoint_disappears(self):
        other = self.unsaved_setting_while_paused()
        other.evaluate("localStorage.removeItem('pomodoro:checkpoint')")
        other.get_by_role("slider", name="长休时长").press("ArrowRight")
        self.page.evaluate("window.delayed = false; restoreWrites()")
        self.page.locator("summary").click()
        self.assertEqual(self.exported_session("导出未保存进度")["durations"], {"focus": 1, "short": 6, "long": 15})
        self.assertEqual(self.exported_session("导出备份")["durations"], {"focus": 1, "short": 5, "long": 16})
        self.check("00:48", 0)

    def unsaved_setting_after_completion(self, after_break=False):
        self.prepare_delayed_events()
        self.click("开始")
        self.clock.fast_forward(60_000)
        if after_break:
            self.click("开始短休")
            self.clock.fast_forward(300_000)
        self.check("00:00", 1)
        other = self.page.context.new_page()
        other.goto(BASE)
        self.page.evaluate("window.delayed = true")
        self.block_timer_writes()
        self.page.get_by_role("slider", name="短休时长").press("ArrowRight")
        expect(self.page.get_by_role("note")).to_be_visible()
        return other

    def test_independent_next_durations_merge_after_the_same_completion(self):
        other = self.unsaved_setting_after_completion()
        saved = "JSON.parse(localStorage.getItem('pomodoro:v1'))"
        before = other.evaluate(saved)
        other.get_by_role("slider", name="长休时长").press("ArrowRight")
        self.page.evaluate("window.delayed = false; restoreWrites()")
        self.assertEqual(other.evaluate(saved), {**before, "durations": {"focus": 1, "short": 6, "long": 16}})
        expect(self.page.get_by_role("note")).to_have_count(0)
        self.page.locator("summary").click()
        expect(self.page.get_by_role("button", name="导出未保存进度")).to_have_count(0)
        self.page.reload()
        self.check_today(1, 1)
        self.click("开始短休")
        self.check("06:00", 1)

    def test_completed_setting_conflict_keeps_both_exports_and_the_independent_edit(self):
        other = self.unsaved_setting_after_completion(after_break=True)
        self.page.get_by_role("slider", name="专注时长").press("ArrowRight")
        other.get_by_role("slider", name="短休时长").press("End")
        self.page.evaluate("window.delayed = false; restoreWrites()")
        self.page.locator("summary").click()
        local = self.exported_session("导出未保存进度")
        shared = self.exported_session("导出备份")
        self.assertEqual(local["durations"], {"focus": 2, "short": 6, "long": 15})
        self.assertEqual(shared["durations"], {"focus": 2, "short": 60, "long": 15})
        self.assertEqual(local["timer"], shared["timer"])
        self.assertEqual(local["timer"]["remainingMs"], 0)
        self.check_today(1, 1)

    def two_unsaved_completions(self, after_break=False):
        self.prepare_delayed_events()
        self.click("开始")
        if after_break:
            self.clock.fast_forward(60_000)
            self.click("开始短休")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.page.evaluate("window.delayed = true")
        saved = "JSON.parse(localStorage.getItem('pomodoro:v1'))"
        before = other.evaluate(saved)
        self.block_timer_writes()
        self.block_timer_writes(other)
        self.clock.fast_forward(300_000 if after_break else 60_000)
        for page in (self.page, other):
            expect(page.get_by_role("status")).to_have_text("短休已结束" if after_break else "专注已完成")
            expect(page.get_by_role("note")).to_contain_text("请导出备份")
        self.page.get_by_role("slider", name="短休时长").press("ArrowRight")
        other.get_by_role("slider", name="长休时长").press("ArrowRight")
        self.assertEqual(other.evaluate(saved), before)
        other.evaluate("restoreWrites()")
        self.assertEqual(other.evaluate(saved)["completedRun"], before["timer"]["runId"])
        return other

    def test_both_windows_can_edit_settings_before_either_saves_the_completion(self):
        other = self.two_unsaved_completions()
        saved = "JSON.parse(localStorage.getItem('pomodoro:v1'))"
        first = other.evaluate(saved)
        self.page.evaluate("window.delayed = false; restoreWrites()")
        self.assertEqual(other.evaluate(saved), {**first, "durations": {"focus": 1, "short": 6, "long": 16}})
        self.check_today(1, 1)
        expect(self.page.get_by_role("note")).to_have_count(0)
        self.page.reload()
        self.click("开始短休")
        self.check("06:00", 1)

    def test_unsaved_completion_cannot_change_settings_after_another_break(self):
        self.check_repeated_break_setting(self.two_unsaved_completions(after_break=True))

    def test_pending_setting_cannot_follow_a_repeated_break_with_the_same_totals(self):
        self.check_repeated_break_setting(self.unsaved_setting_after_completion(after_break=True))

    def check_repeated_break_setting(self, other):
        saved = "JSON.parse(localStorage.getItem('pomodoro:v1'))"
        first = other.evaluate(saved)
        other.get_by_role("button", name="重来").click()
        self.clock.fast_forward(300_000)
        expect(other.get_by_role("status")).to_have_text("短休已结束")
        second = other.evaluate(saved)
        self.assertEqual(first["timer"], second["timer"])
        self.assertNotEqual(first["completedRun"], second["completedRun"])
        self.page.evaluate("window.delayed = false; restoreWrites()")
        self.assertEqual(self.page.evaluate(saved), second)
        self.page.locator("summary").click()
        self.assertEqual(self.exported_session("导出未保存进度")["durations"]["short"], 6)

    def test_running_setting_edits_merge_after_clock_correction_without_changing_progress(self):
        other, original = self.delay_unsaved_edit()
        self.page.get_by_role("slider", name="短休时长").press("ArrowRight")
        expect(self.page.get_by_role("note")).to_be_visible()
        other.get_by_role("slider", name="长休时长").press("ArrowRight")
        self.rewind_clock()
        other.evaluate("dispatchEvent(new Event('focus'))")
        saved = "JSON.parse(localStorage.getItem('pomodoro:v1'))"
        self.assertEqual(other.evaluate(saved)["timer"]["deadline"], original - 30_000)
        self.page.evaluate("window.delayed = false; restoreWrites()")
        expect(self.page.get_by_role("note")).to_have_count(0)
        expect(self.page.locator("summary")).not_to_contain_text("有未保存的进度")
        expect(other.get_by_role("slider", name="短休时长")).to_have_value("6")
        shared = other.evaluate(saved)
        self.assertEqual(shared["durations"], {"focus": 1, "short": 6, "long": 16})
        self.assertEqual(shared["timer"]["deadline"], original - 30_000)
        self.assertEqual(shared["timer"]["recoveredFrom"], original)
        self.check("00:48", 0)
        self.clock.fast_forward(47_210)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.check("00:00", 1)
        self.click("开始短休")
        self.check("06:00", 1)

    def test_running_conflict_keeps_shared_choice_and_exports_exact_local_progress(self):
        other, _ = self.delay_unsaved_edit()
        for mode in ("短休", "长休"):
            self.page.get_by_role("slider", name=mode + "时长").press("ArrowRight")
        field = other.get_by_role("spinbutton", name="短休分钟数")
        field.fill("7")
        field.press("Enter")
        self.page.evaluate("window.delayed = false; restoreWrites()")
        expect(other.get_by_role("slider", name="长休时长")).to_have_value("16")
        self.page.locator("summary").click()
        local = self.exported_session("导出未保存进度")
        shared = self.exported_session("导出备份")
        self.assertEqual(local["durations"], {"focus": 1, "short": 6, "long": 16})
        self.assertEqual(shared["durations"], {"focus": 1, "short": 7, "long": 16})
        self.assertEqual(local["timer"], shared["timer"])
        self.assertEqual(local["timer"]["remainingMs"], 47_211)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(47_211)
        self.check("00:00", 1)

    def test_setting_edit_cannot_follow_a_restarted_round_with_the_same_deadline(self):
        other, original = self.delay_unsaved_edit()
        self.page.get_by_role("slider", name="短休时长").press("ArrowRight")
        other.get_by_role("button", name="重置", exact=True).click()
        self.rewind_clock(12.789)
        other.get_by_role("button", name="开始", exact=True).click()
        saved = "JSON.parse(localStorage.getItem('pomodoro:v1'))"
        replacement = other.evaluate(saved)
        self.assertEqual(replacement["timer"]["deadline"], original)
        self.page.evaluate("window.delayed = false; restoreWrites()")
        self.assertEqual(self.page.evaluate(saved), replacement)
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("5")
        self.page.locator("summary").click()
        self.assertEqual(self.exported_session("导出未保存进度")["durations"]["short"], 6)
        self.check("01:00", 0)

    def test_unsaved_pause_survives_same_round_clock_correction(self):
        other = self.correct_clock_while_pause_is_unsaved()
        self.retry_unsaved_pause()
        for page in (self.page, other):
            expect(page.get_by_role("status")).to_have_text("专注已暂停")
        saved = self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer")
        self.assertIsNone(saved["deadline"])
        self.assertEqual(saved["remainingMs"], 47_211)
        self.page.locator("summary").click()
        expect(self.page.get_by_role("button", name="导出未保存进度")).to_have_count(0)
        self.clock.fast_forward(61_000)
        other.reload()
        self.page.reload()
        self.check("00:48", 0)
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        self.click("继续")
        self.clock.fast_forward(47_210)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.check_today(1, 1)

    def test_unsaved_pause_survives_two_missed_clock_corrections(self):
        other = self.correct_clock_while_pause_is_unsaved()
        self.clock.fast_forward(531)
        self.rewind_clock(15)
        other.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(other.get_by_role("timer")).to_have_text("00:47")
        self.retry_unsaved_pause()
        self.clock.fast_forward(61_000)
        other.reload()
        self.check("00:48", 0)
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        self.assertEqual(other.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.remainingMs"), 47_211)

    def check_pause_after_old_deadline(self, other):
        other.close()  # No window credited the round.
        self.clock.fast_forward(61_000)
        stored = "JSON.parse(localStorage.getItem('pomodoro:v1')).timer"
        self.assertEqual(self.page.evaluate(stored)["rounds"], 0)
        self.assertLess(self.page.evaluate(stored)["deadline"], self.page.evaluate("Date.now()"))
        self.retry_unsaved_pause()
        self.assertEqual(self.page.evaluate(stored)["remainingMs"], 47_211)
        self.page.reload()
        self.check("00:48", 0)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.click("继续")
        self.clock.fast_forward(47_210)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.check_today(1, 1)

    def delay_undo_after_import(self, switch):
        self.prepare_delayed_events()
        self.click("开始")
        self.clock.fast_forward(1_000)
        self.page.locator("summary").click()
        with self.page.expect_download() as info:
            self.click("导出备份")
        self.click("重置")
        self.page.locator('input[type="file"]').set_input_files(info.value.path())
        self.click("确认恢复")
        self.page.locator("summary").click()
        self.check("00:59", 0)
        self.click("继续")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(11_789)
        self.page.evaluate("window.delayed = true")
        self.block_timer_writes()
        self.click("长休" if switch else "重置")
        self.click("撤销切换" if switch else "撤销重置")
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        expect(self.page.get_by_role("note")).to_be_visible()
        other.get_by_role("slider", name="短休时长").press("ArrowRight")
        return other

    def test_restored_round_keeps_unsaved_reset_undo_after_remote_settings(self):
        other = self.delay_undo_after_import(switch=False)
        self.check_pause_after_old_deadline(other)

    def test_restored_round_keeps_unsaved_switch_undo_after_clock_correction(self):
        other = self.delay_undo_after_import(switch=True)
        self.rewind_clock()
        other.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(other.get_by_role("timer")).to_have_text("00:48")
        self.check_pause_after_old_deadline(other)

    def test_unsaved_undo_of_imported_round_cannot_pause_a_new_run(self):
        other = self.delay_undo_after_import(switch=True)
        other.get_by_role("button", name="重置").click()
        other.get_by_role("button", name="开始", exact=True).click()
        self.check_displaced_pause(other)

    def finish_before_local_tick(self, conflict=False, restart=False):
        self.clock.set_system_time(datetime(2026, 12, 31, 15, 59, tzinfo=timezone.utc))
        other, deadline = self.delay_unsaved_edit()
        saved = "JSON.parse(localStorage.getItem('pomodoro:v1'))"
        run = other.evaluate(saved)["timer"]["runId"]
        self.page.get_by_role("slider", name="短休时长").press("ArrowRight")
        if conflict:
            self.page.get_by_role("slider", name="专注时长").press("ArrowRight")
            other.get_by_role("slider", name="短休时长").press("End")
        other.get_by_role("slider", name="长休时长").press("ArrowRight")
        if restart:
            other.get_by_role("button", name="重置", exact=True).click()
            self.rewind_clock(12.789)
            other.get_by_role("button", name="开始", exact=True).click()
            self.assertEqual(other.evaluate(saved)["timer"]["deadline"], deadline)
        # Wake the other window first. The edited tab has missed both its
        # final timer callback and the other window's storage events.
        self.clock.set_system_time(datetime.fromtimestamp(deadline / 1000 + 3, timezone.utc))
        other.evaluate("window.dispatchEvent(new Event('focus'))")
        completed = other.evaluate(saved)
        self.assertEqual(completed["completedRun"] == run, not restart)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.page.evaluate("window.delayed = false; restoreWrites()")
        self.check_today(1, 1)
        self.page.locator("summary").click()
        shared = self.page.evaluate(saved)
        self.assertEqual(shared["timer"], completed["timer"])
        self.assertEqual(shared["completedRun"], completed["completedRun"])
        return shared["durations"]

    def test_shared_completion_merges_settings_before_the_local_tick(self):
        self.assertEqual(self.finish_before_local_tick(), {"focus": 1, "short": 6, "long": 16})
        expect(self.page.get_by_role("button", name="导出未保存进度")).to_have_count(0)
        self.page.reload()
        self.check_today(1, 1)
        self.click("开始短休")
        self.check("06:00", 1)

    def test_shared_completion_keeps_independent_edit_and_exports_a_conflict(self):
        self.assertEqual(self.finish_before_local_tick(conflict=True), {"focus": 2, "short": 60, "long": 16})
        local = self.exported_session("导出未保存进度")
        self.assertEqual(local["durations"], {"focus": 2, "short": 6, "long": 15})
        self.assertEqual(local["timer"], self.exported_session("导出备份")["timer"])

    def test_identical_completion_of_a_new_run_keeps_old_edit_separate(self):
        self.assertEqual(self.finish_before_local_tick(restart=True), {"focus": 1, "short": 5, "long": 16})
        self.assertEqual(self.exported_session("导出未保存进度")["durations"]["short"], 6)

    def test_setting_survives_missed_tick_after_the_deadline_moves_before_midnight(self):
        self.clock.set_system_time(datetime(2026, 12, 31, 15, 59, tzinfo=timezone.utc))
        self.prepare_delayed_events()
        self.page.evaluate("""() => {
            const schedule = window.setTimeout;
            window.setTimeout = (fn, ms, ...args) => schedule.call(window, (...params) => {
                if (!window.delayed) fn(...params);
            }, ms, ...args);
        }""")
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(12_789)
        self.block_timer_writes()
        self.page.get_by_role("slider", name="短休时长").press("ArrowRight")
        self.page.evaluate("window.delayed = true")
        other.get_by_role("slider", name="长休时长").press("ArrowRight")
        self.rewind_clock()
        other.evaluate("window.dispatchEvent(new Event('focus'))")
        self.clock.fast_forward(47_500)
        expect(other.get_by_role("status")).to_have_text("专注已完成")
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.page.evaluate("window.delayed = false; restoreWrites()")
        result = self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1'))")
        self.assertEqual(result["durations"], {"focus": 1, "short": 6, "long": 16})
        self.assertEqual(result["timer"]["daily"], {"day": "2026-12-31", "rounds": 1, "minutes": 1})
        self.page.reload()
        self.click("开始短休")
        self.check("06:00", 1)

    def retry_local_completion(self, edit):
        other, _ = self.delay_unsaved_edit()
        saved = "JSON.parse(localStorage.getItem('pomodoro:v1'))"
        run = other.evaluate(saved)["timer"]["runId"]
        self.page.evaluate("""() => {
            window.originalRead = Storage.prototype.getItem;
            Storage.prototype.getItem = function(key) {
                if (key === 'pomodoro:v1') throw new DOMException('blocked', 'SecurityError');
                return window.originalRead.call(this, key);
            };
        }""")
        other.get_by_role("slider", name="长休时长").press("ArrowRight")
        other.close()
        self.clock.fast_forward(48_000)
        self.check_today(1, 1)
        expect(self.page.get_by_role("note")).to_be_visible()
        if edit:
            self.page.get_by_role("slider", name="短休时长").press("ArrowRight")
        self.page.evaluate("Storage.prototype.getItem = window.originalRead; window.delayed = false; restoreWrites()")
        result = self.page.evaluate(saved)
        self.assertEqual(result["completedRun"], run)
        self.assertEqual(result["durations"], {"focus": 1, "short": 6 if edit else 5, "long": 16})
        self.page.locator("summary").click()
        expect(self.page.get_by_role("button", name="导出未保存进度")).to_have_count(0)
        self.page.reload()
        self.check_today(1, 1)
        self.click("开始短休")
        self.check("06:00" if edit else "05:00", 1)

    def test_locally_finished_timer_merges_edits_with_an_overdue_save(self):
        self.retry_local_completion(edit=True)

    def test_already_credited_local_timer_needs_no_duplicate_recovery_export(self):
        self.retry_local_completion(edit=False)

    def test_late_retry_keeps_pause_after_tab_only_changed_settings_and_closed(self):
        other, _ = self.delay_unsaved_pause()
        self.check_pause_after_old_deadline(other)

    def test_late_retry_keeps_pause_after_tab_corrected_clock_and_closed(self):
        self.check_pause_after_old_deadline(self.correct_clock_while_pause_is_unsaved())

    def test_late_retry_still_credits_an_overdue_replacement_round(self):
        other = self.correct_clock_while_pause_is_unsaved()
        other.get_by_role("button", name="重置").click()
        other.get_by_role("button", name="开始", exact=True).click()
        other.close()
        self.clock.fast_forward(61_000)
        self.retry_unsaved_pause()
        self.check_today(1, 1)
        self.page.locator("summary").click()
        with self.page.expect_download() as info:
            self.click("导出未保存进度")
        timer = json.loads(info.value.path().read_bytes())["session"]["timer"]
        self.assertEqual(timer["remainingMs"], 47_211)
        self.assertEqual(timer["rounds"], 0)
        self.page.reload()
        self.check_today(1, 1)

    def check_displaced_pause(self, other, remaining=47_211):
        current = other.evaluate("localStorage.getItem('pomodoro:v1')")
        self.retry_unsaved_pause()
        self.page.locator("summary").click()
        with self.page.expect_download() as info:
            self.click("导出未保存进度")
        timer = json.loads(info.value.path().read_bytes())["session"]["timer"]
        self.assertTrue(timer["paused"])
        self.assertEqual(timer["remainingMs"], remaining)
        self.assertEqual(timer["rounds"], 0)
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), current)
        self.clock.fast_forward(61_000)
        self.page.reload()
        self.check_today(1, 1)

    def test_restart_after_correction_takes_priority_over_unsaved_pause(self):
        other = self.correct_clock_while_pause_is_unsaved()
        other.get_by_role("button", name="重置").click()
        other.get_by_role("button", name="开始", exact=True).click()
        self.check_displaced_pause(other)

    def test_restart_at_the_original_time_is_still_a_new_round(self):
        other = self.correct_clock_while_pause_is_unsaved()
        original = other.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.recoveredFrom")
        self.clock.fast_forward(17_211)  # The clock once again reads the original start time.
        other.get_by_role("button", name="重置").click()
        other.get_by_role("button", name="开始", exact=True).click()
        self.assertEqual(other.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.deadline"), original)
        self.check_displaced_pause(other)

    def test_unsaved_local_restart_does_not_pause_the_shared_round(self):
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(12_789)
        self.block_timer_writes()
        self.click("重置")
        self.click("开始")
        self.clock.fast_forward(3_437)
        self.click("暂停")
        self.check("00:57", 0)
        other.get_by_role("slider", name="短休时长").press("ArrowRight")
        self.check_displaced_pause(other, 56_563)

    def test_old_pause_action_cannot_stop_a_new_run_with_identical_deadline(self):
        self.click("开始")
        other = self.delay_tab_events()
        original = other.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.deadline")
        # Two clicks within the same browser clock reading can save an identical deadline.
        other.get_by_role("button", name="重置").click()
        other.get_by_role("button", name="开始", exact=True).click()
        self.assertEqual(other.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.deadline"), original)
        self.click("暂停")
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(60_000)
        self.check_today(1, 1)

    def test_held_start_does_not_restart_after_another_tab_started_and_reset(self):
        other = self.delay_tab_events()
        self.page.get_by_role("button", name="开始", exact=True).focus()
        self.page.keyboard.down("Space")
        other.get_by_role("button", name="开始", exact=True).click()
        other.get_by_role("button", name="重置").click()
        self.page.keyboard.up("Space")
        expect(self.page.get_by_role("status")).to_have_text("专注")
        self.click("开始")
        expect(self.page.get_by_role("status")).to_have_text("专注中")

    def test_held_resume_cannot_start_a_new_pause_with_identical_time(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.click("暂停")
        other = self.delay_tab_events()
        saved = "localStorage.getItem('pomodoro:v1')"
        previous = other.evaluate(saved)
        self.page.get_by_role("button", name="继续").focus()
        self.page.keyboard.down("Space")
        other.get_by_role("button", name="重置").click()
        other.get_by_role("button", name="开始", exact=True).click()
        self.clock.fast_forward(12_789)
        other.get_by_role("button", name="暂停").click()
        self.assertEqual(other.evaluate(saved), previous)
        self.page.keyboard.up("Space")
        self.assertEqual(other.evaluate(saved), previous)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.click("继续")
        self.clock.fast_forward(47_210)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.check_today(1, 1)

    def test_held_reset_cannot_clear_an_identical_replacement_pause(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.click("暂停")
        other = self.delay_tab_events()
        self.page.get_by_role("button", name="重置").hover()
        self.page.mouse.down()
        other.get_by_role("button", name="继续").click()
        other.get_by_role("button", name="暂停").click()
        self.page.mouse.up()
        self.check("00:48", 0)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.click("重置")
        self.check("01:00", 0)

    def test_held_resume_keeps_unrelated_settings_and_exact_pause(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.click("暂停")
        other = self.delay_tab_events()
        self.page.get_by_role("button", name="继续").focus()
        self.page.keyboard.down("Space")
        other.get_by_role("slider", name="短休时长").press("ArrowRight")
        self.page.keyboard.up("Space")
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("6")
        self.clock.fast_forward(47_211)
        self.check_today(1, 1)

    def test_checkpoint_from_another_run_with_the_same_deadline_is_ignored(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        point = self.page.evaluate("""() => {
            window.dispatchEvent(new Event('pagehide'));
            return localStorage.getItem('pomodoro:checkpoint');
        }""")
        self.rewind_clock()
        self.clock.fast_forward(17_211)
        self.click("重置")
        self.click("开始")
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.deadline"),
                         json.loads(point)["deadline"])
        self.page.add_init_script(f"localStorage.setItem('pomodoro:checkpoint', {json.dumps(point)})")
        self.page.reload()
        self.check("01:00", 0)
        self.clock.fast_forward(59_999)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.check_today(1, 1)

    def test_legacy_running_round_and_checkpoint_still_recover_without_markers(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.page.goto("about:blank")
        self.rewind_clock()
        self.page.add_init_script("""for (const key of ['pomodoro:v1', 'pomodoro:checkpoint']) {
            const saved = JSON.parse(localStorage.getItem(key));
            delete (saved.timer || saved).runId;
            localStorage.setItem(key, JSON.stringify(saved));
        }""")
        self.page.goto(BASE)
        self.check("00:48", 0)
        self.click("暂停")
        saved = self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer")
        self.assertEqual(saved["remainingMs"], 47_211)
        self.assertNotIn("runId", saved)
        self.page.reload()
        self.click("继续")
        self.clock.fast_forward(47_211)
        self.check_today(1, 1)

    def test_corrected_legacy_timer_keeps_a_later_unsaved_pause_across_reopen(self):
        self.click("开始")
        self.page.goto("about:blank")
        self.page.add_init_script("""for (const key of ['pomodoro:v1', 'pomodoro:checkpoint']) {
            const saved = JSON.parse(localStorage.getItem(key));
            delete saved.observedAt;
            delete (saved.timer || saved).runId;
            localStorage.setItem(key, JSON.stringify(saved));
        }""")
        self.page.goto(BASE)
        self.clock.fast_forward(8_057)
        self.rewind_clock()
        self.page.evaluate("window.dispatchEvent(new Event('focus'))")
        self.clock.fast_forward(4_732)
        corrected = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.block_timer_writes()
        self.click("暂停")
        other = self.page.context.new_page()
        other.goto(BASE)
        expect(other.get_by_role("status")).to_have_text("专注中")
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), corrected)
        other.get_by_role("slider", name="短休时长").press("ArrowRight")
        other.close()
        self.clock.fast_forward(61_000)
        self.page.evaluate("restoreWrites()")
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        stored = self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1'))")
        self.assertEqual(stored["timer"]["remainingMs"], 47_211)
        self.assertEqual(stored["timer"]["rounds"], 0)
        self.assertEqual(stored["durations"]["short"], 6)

    def test_legacy_window_can_checkpoint_a_new_running_round(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.page.goto("about:blank")
        self.rewind_clock()
        # An older window can close last, writing only the deadline and seen time.
        self.page.add_init_script("""{
            const {deadline, seen} = JSON.parse(localStorage.getItem('pomodoro:checkpoint'));
            localStorage.setItem('pomodoro:checkpoint', JSON.stringify({deadline, seen}));
        }""")
        self.page.goto(BASE)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.check("00:48", 0)
        self.clock.fast_forward(47_210)
        self.check("00:01", 0)
        self.clock.fast_forward(1)
        self.check_today(1, 1)

    def test_completion_after_correction_takes_priority_over_unsaved_pause(self):
        other = self.correct_clock_while_pause_is_unsaved()
        self.clock.fast_forward(47_211)
        expect(other.get_by_role("status")).to_have_text("专注已完成")
        self.check_displaced_pause(other)

    def test_unsaved_pause_cannot_replace_a_new_deadline_or_completion(self):
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(10_000)
        self.block_timer_writes()
        self.click("暂停")
        other.get_by_role("button", name="重置", exact=True).click()
        other.get_by_role("button", name="开始", exact=True).click()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(5_000)
        self.click("暂停")
        self.clock.fast_forward(55_000)
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.page.evaluate("restoreWrites()")
        self.page.reload()
        self.check_today(1, 1)

    def test_failed_pause_write_retries_unless_another_tab_changed_the_timer(self):
        self.click("开始")
        for remote_change in (False, True):
            self.clock.fast_forward(10_000)
            self.page.evaluate("""() => {
                window.originalWrite = Storage.prototype.setItem;
                Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); };
            }""")
            self.click("暂停")
            expect(self.page.get_by_role("note")).to_be_visible()
            if remote_change:
                other = self.page.context.new_page()
                other.goto(BASE)
                other.get_by_role("button", name="短休", exact=True).click()
                expect(self.page.get_by_role("status")).to_have_text("短休")
            self.page.evaluate("""() => {
                Storage.prototype.setItem = window.originalWrite;
                document.dispatchEvent(new Event('visibilitychange'));
            }""")
            expect(self.page.get_by_role("note")).to_have_count(0)
            self.clock.fast_forward(60_000)
            self.page.reload()
            if remote_change:
                self.check("05:00", 0)
            else:
                self.check("00:50", 0)
                self.click("继续")


if __name__ == "__main__":
    unittest.main()
