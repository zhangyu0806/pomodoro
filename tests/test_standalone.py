"""Exercise the standalone artifact with no website, server or browser profile."""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright


class StandaloneTest(unittest.TestCase):
    @contextmanager
    def file_window(self):
        with TemporaryDirectory(prefix="pomo-") as directory, sync_playwright() as playwright:
            target = Path(directory) / "番茄钟.html"
            target.write_bytes((Path(__file__).resolve().parents[1] / "dist" / "pomodoro.html").read_bytes())
            engine = getattr(playwright, os.environ.get("POMODORO_BROWSER", "chromium"))
            with closing(engine.launch()) as browser, closing(browser.new_context()) as context:
                yield context.new_page(), target.as_uri()

    def test_keyboard_activation_survives_switching_file_windows(self):
        with self.file_window() as (page, url):
            page.goto(url)
            page.get_by_role("button", name="开始", exact=True).click()
            page.evaluate("""() => {
                window.activations = [];
                addEventListener('click', e => activations.push(e.isTrusted), true);
            }""")

            def press_after_switch(control, key, interact=False):
                control.focus()
                other = page.context.new_page()
                other.goto(page.url)
                if interact:
                    other.get_by_role("button", name="近 7 天", exact=True).click()
                page.bring_to_front()
                page.wait_for_function("document.hasFocus()")
                # Refocusing here would mask the lost native activation.
                self.assertTrue(control.evaluate("el => el === document.activeElement"))
                page.keyboard.press(key)
                self.assertEqual(page.evaluate("activations.splice(0)"), [True])
                other.close()

            press_after_switch(page.get_by_role("button", name="暂停"), "Space", interact=True)
            expect(page.get_by_role("status")).to_have_text("专注已暂停")
            press_after_switch(page.get_by_role("button", name="继续"), "Enter")
            expect(page.get_by_role("status")).to_have_text("专注中")
            press_after_switch(page.locator("summary"), "Enter", interact=True)
            expect(page.get_by_role("button", name="导出备份")).to_be_visible()
            press_after_switch(page.locator("summary"), "Space")
            expect(page.get_by_role("button", name="导出备份")).to_be_hidden()

    def test_space_released_after_another_file_pauses_updates_without_resuming(self):
        with self.file_window() as (page, url):
            start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            page.clock.install(time=start)
            page.clock.pause_at(start + timedelta(seconds=1))
            page.add_init_script("""for (const name of ['storage', 'focus', 'visibilitychange', 'pageshow']) {
                addEventListener(name, e => e.stopImmediatePropagation(), true);
            }""")
            page.goto(url)
            page.get_by_role("button", name="开始", exact=True).click()
            page.clock.fast_forward(5000)
            page.get_by_role("button", name="暂停").focus()
            other = page.context.new_page()
            other.goto(page.url)
            page.bring_to_front()
            page.keyboard.down("Space")
            other.get_by_role("button", name="暂停").click()
            expect(other.get_by_role("status")).to_have_text("专注已暂停")
            saved = other.evaluate("localStorage.getItem('pomodoro:v1')")
            expect(page.get_by_role("status")).to_have_text("专注中")
            page.keyboard.up("Space")
            expect(page.get_by_role("status")).to_have_text("专注已暂停")
            self.assertEqual(saved, page.evaluate("localStorage.getItem('pomodoro:v1')"))
            expect(page.get_by_role("timer")).to_have_text("24:55")

    def test_keyboard_focus_after_replay_disappears_in_a_shared_file(self):
        with TemporaryDirectory(prefix="pomo-") as directory, sync_playwright() as playwright:
            target = Path(directory) / "番茄钟.html"
            target.write_bytes((Path(__file__).resolve().parents[1] / "dist" / "pomodoro.html").read_bytes())
            engine = getattr(playwright, os.environ.get("POMODORO_BROWSER", "chromium"))
            with closing(engine.launch()) as browser, closing(browser.new_context()) as context:
                page, other = context.new_page(), context.new_page()
                start = datetime(2026, 1, 1, tzinfo=timezone.utc)
                page.clock.install(time=start)
                page.clock.pause_at(start + timedelta(seconds=1))
                page.goto(target.as_uri())
                page.get_by_role("slider", name="专注时长").press("Home")
                page.get_by_role("button", name="开始", exact=True).click()
                page.clock.fast_forward(60_000)
                other.goto(target.as_uri())
                page.get_by_role("button", name="开始短休").focus()
                page.keyboard.press("Tab")
                expect(page.get_by_role("button", name="重来")).to_be_focused()
                page.keyboard.down("Space")
                other.get_by_role("button", name="开始短休").click()
                page.clock.fast_forward(4_200)
                expect(page.get_by_role("status")).to_have_text("短休中")
                page.keyboard.up("Space")
                expect(page.get_by_role("button", name="暂停")).to_be_focused()
                page.keyboard.press("Space")
                expect(page.get_by_role("status")).to_have_text("短休已暂停")

    @contextmanager
    def hidden_countdown(self):
        with self.file_window() as (page, url):
            start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            page.clock.install(time=start)
            page.clock.pause_at(start + timedelta(seconds=1))
            page.add_init_script("addEventListener('storage', event => event.stopImmediatePropagation(), true)")
            page.goto(url)
            page.get_by_role("button", name="开始", exact=True).click()
            page.clock.fast_forward(12_789)
            other = page.context.new_page()
            other.goto(url)
            page.reload()
            page.evaluate("""() => {
                window.visible = value => {
                    Object.defineProperty(document, 'visibilityState', {value, configurable: true});
                    document.dispatchEvent(new Event('visibilitychange'));
                };
                visible('hidden');
                window.reads = window.writes = 0;
                const get = Storage.prototype.getItem, set = Storage.prototype.setItem;
                Storage.prototype.getItem = function(k) { if (k === 'pomodoro:v1') reads++; return get.call(this, k); };
                Storage.prototype.setItem = function(k, v) { writes++; return set.call(this, k, v); };
            }""")
            yield page, other

    def test_hidden_file_stops_counting_and_reading_after_a_missed_pause(self):
        with self.hidden_countdown() as (page, other):
            other.get_by_role("button", name="暂停").click()
            page.clock.run_for(5_100)
            expect(page).to_have_title("24:48 专注已暂停 · 番茄钟")
            expect(page.get_by_role("timer")).to_have_text("24:48")
            reads = page.evaluate("reads")
            page.clock.run_for(12_000)
            self.assertEqual(page.evaluate("[reads, writes]"), [reads, 0])

    def test_hidden_file_follows_a_new_round_without_replacing_its_checkpoint(self):
        with self.hidden_countdown() as (page, other):
            other.get_by_role("button", name="短休", exact=True).click()
            other.get_by_role("button", name="开始", exact=True).click()
            checkpoint = "localStorage.getItem('pomodoro:checkpoint')"
            saved = other.evaluate(checkpoint)
            page.clock.run_for(5_100)
            expect(page).to_have_title("04:55 短休中 · 番茄钟")
            page.clock.run_for(12_000)
            expect(page.get_by_role("timer")).to_have_text("04:43")
            self.assertLessEqual(page.evaluate("reads"), 7)
            self.assertEqual(page.evaluate("writes"), 0)
            self.assertEqual(other.evaluate(checkpoint), saved)
            page.evaluate("visible('visible'); visible('hidden')")
            self.assertEqual(json.loads(other.evaluate(checkpoint))["seen"], page.evaluate("Date.now()"))

    def test_reloaded_file_follows_a_silent_start_and_pause_in_the_first_second(self):
        with self.file_window() as (page, url):
            start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            page.clock.install(time=start)
            page.clock.pause_at(start + timedelta(seconds=1))
            page.add_init_script("""addEventListener('storage', e => e.stopImmediatePropagation(), true)""")
            page.goto(url)
            other = page.context.new_page()
            other.goto(url)
            page.reload()
            other.get_by_role("button", name="开始", exact=True).click()
            page.clock.run_for(750)
            expect(page).to_have_title("25:00 专注中 · 番茄钟", timeout=1000)
            other.get_by_role("button", name="暂停").click()
            page.clock.run_for(750)
            expect(page).to_have_title("25:00 专注已暂停 · 番茄钟", timeout=1000)
            expect(page.get_by_role("button", name="继续")).to_be_visible()
            page.clock.run_for(10_000)
            self.check_file_idle_reads(page)

    def test_visible_file_follows_a_silent_break_just_after_completion(self):
        with self.file_window() as (page, url):
            start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            page.clock.install(time=start)
            page.clock.pause_at(start + timedelta(seconds=1))
            page.add_init_script("""addEventListener('storage', e => e.stopImmediatePropagation(), true)""")
            page.goto(url)
            page.get_by_role("button", name="开始", exact=True).click()
            page.clock.fast_forward(25 * 60_000)
            expect(page.get_by_role("status")).to_have_text("专注已完成")
            other = page.context.new_page()
            other.goto(url)
            page.clock.run_for(5_100)
            other.get_by_role("button", name="开始短休").click()
            page.clock.run_for(750)
            expect(page).to_have_title("05:00 短休中 · 番茄钟", timeout=1000)
            expect(page.get_by_text("累计 1 轮", exact=True)).to_be_visible()
            page.clock.run_for(10_000)
            self.check_file_idle_reads(page)

    def check_file_idle_reads(self, page):
        page.evaluate("""() => {
            window.reads = window.writes = 0;
            if (window.trackingStorage) return;
            window.trackingStorage = true;
            const get = Storage.prototype.getItem, set = Storage.prototype.setItem;
            Storage.prototype.getItem = function(k) { reads++; return get.call(this, k); };
            Storage.prototype.setItem = function(k, v) { writes++; return set.call(this, k, v); };
        }""")
        page.clock.run_for(12_000)
        self.assertEqual(page.evaluate("writes"), 0)
        self.assertLessEqual(page.evaluate("reads"), 12)

    def test_idle_visible_file_follows_silent_changes_within_two_seconds(self):
        with self.file_window() as (page, url):
            start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            page.clock.install(time=start)
            page.clock.pause_at(start + timedelta(seconds=1))
            page.add_init_script("""for (const name of ['storage', 'focus']) {
                window.addEventListener(name, event => event.stopImmediatePropagation(), true);
            }""")
            page.goto(url)
            other = page.context.new_page()
            other.goto(url)
            page.reload()
            page.clock.run_for(12_000)
            self.check_file_idle_reads(page)
            for label, status, display in [
                ("开始", "专注中", "24:58"),
                ("暂停", "专注已暂停", "24:58"),
                ("继续", "专注中", "24:56"),
                ("重置", "专注", "25:00"),
            ]:
                other.get_by_role("button", name=label, exact=True).click()
                page.clock.run_for(2_000)
                expect(page.get_by_role("status")).to_have_text(status, timeout=1000)
                expect(page.get_by_role("timer")).to_have_text(display, timeout=1000)
                expect(page).to_have_title(f"{display} {status} · 番茄钟", timeout=1000)
                if label == "暂停":
                    self.check_file_idle_reads(page)

            # A single wake-up after several missed ticks still updates the theme.
            other.get_by_role("button", name="切到暗色").click()
            page.clock.fast_forward(5000)
            expect(page.locator("html")).to_have_attribute("data-theme", "dark")

    def test_visible_file_recovers_silent_pause_and_restart_while_idle(self):
        with TemporaryDirectory(prefix="pomo-") as directory, sync_playwright() as playwright:
            root = Path(directory)
            target = root / "番茄钟.html"
            target.write_bytes((Path(__file__).resolve().parents[1] / "dist" / "pomodoro.html").read_bytes())
            engine = getattr(playwright, os.environ.get("POMODORO_BROWSER", "chromium"))
            with closing(engine.launch_persistent_context(root / "profile", headless=True)) as context:
                first, other = context.new_page(), context.new_page()
                start = datetime(2026, 1, 1, tzinfo=timezone.utc)
                first.clock.install(time=start)
                first.clock.pause_at(start + timedelta(seconds=1))
                other.add_init_script("""for (const name of ['storage', 'focus']) {
                    window.addEventListener(name, e => e.stopImmediatePropagation(), true);
                }""")
                first.goto(target.as_uri())
                first.get_by_role("button", name="开始", exact=True).click()
                other.goto(target.as_uri())
                status = other.get_by_role("status")
                expect(status).to_have_text("专注中")
                first.clock.fast_forward(12_000)
                first.get_by_role("button", name="暂停").click()
                first.get_by_role("button", name="切到暗色").click()
                first.clock.fast_forward(5_000)
                expect(status).to_have_text("专注已暂停")
                expect(other.get_by_role("timer")).to_have_text("24:48")
                expect(other.locator("html")).to_have_attribute("data-theme", "dark")

                # A passive check must not continually write even if storage is shared.
                self.check_file_idle_reads(other)
                first.get_by_role("button", name="继续").click()
                first.clock.fast_forward(5_000)
                expect(status).to_have_text("专注中")
                expect(other.get_by_role("timer")).to_have_text("24:43")
                first.get_by_role("button", name="重置").click()
                first.clock.fast_forward(5_000)
                expect(status).to_have_text("专注")
                other.evaluate("""() => {
                    Object.defineProperty(document, 'visibilityState', {value: 'hidden'});
                    document.dispatchEvent(new Event('visibilitychange'));
                    window.reads = 0;
                }""")
                first.clock.run_for(12_000)
                self.assertEqual(other.evaluate("reads"), 0)

    @contextmanager
    def file_with_pending_writes(self):
        with TemporaryDirectory(prefix="pomo-") as directory, sync_playwright() as playwright:
            root = Path(directory)
            target = root / "番茄钟.html"
            target.write_bytes((Path(__file__).resolve().parents[1] / "dist" / "pomodoro.html").read_bytes())
            engine = getattr(playwright, os.environ.get("POMODORO_BROWSER", "chromium"))
            with closing(engine.launch_persistent_context(root / "profile", headless=True)) as context:
                page, other = context.new_page(), context.new_page()
                start = datetime(2026, 1, 1, tzinfo=timezone.utc)
                page.clock.install(time=start)
                page.clock.pause_at(start + timedelta(seconds=1))
                page.add_init_script("""for (const name of ['storage', 'focus']) {
                    window.addEventListener(name, e => e.stopImmediatePropagation(), true);
                }""")
                page.goto(target.as_uri())
                page.get_by_role("button", name="开始", exact=True).click()
                other.goto(target.as_uri())
                page.clock.fast_forward(12_789)
                page.evaluate("""() => {
                    window.attempts = 0;
                    const write = Storage.prototype.setItem;
                    window.allowSave = () => { Storage.prototype.setItem = write; };
                    Storage.prototype.setItem = function(key, value) {
                        if (key === "pomodoro:v1") { attempts++; throw new Error("full"); }
                        return write.call(this, key, value);
                    }
                }""")
                yield page, other

    def test_visible_file_reconciles_a_pending_pause_only_when_the_save_changes(self):
        with self.file_with_pending_writes() as (page, other):
            page.get_by_role("button", name="暂停").click()
            short = page.get_by_role("slider", name="短休时长")
            short.press("ArrowRight")
            remote = other.get_by_role("spinbutton", name="短休分钟数")
            remote.fill("7")
            remote.press("Enter")
            page.clock.run_for(4_200)
            expect(short).to_have_value("7")
            expect(page.locator("summary")).to_contain_text("有未保存的进度")
            count = page.evaluate("attempts")
            page.clock.run_for(12_000)
            self.assertEqual(page.evaluate("attempts"), count)
            page.evaluate("allowSave(); dispatchEvent(new Event('pageshow'))")
            page.clock.run_for(4_200)
            expect(other.get_by_role("status")).to_have_text("专注已暂停")
            shared = other.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1'))")
            self.assertEqual(shared["durations"]["short"], 7)
            self.assertEqual(shared["timer"]["remainingMs"], 1_487_211)

    def test_visible_file_checks_the_next_round_after_a_failed_completion(self):
        with self.file_with_pending_writes() as (page, other):
            other.close()
            page.clock.fast_forward(25 * 60_000 - 12_789)
            expect(page.get_by_role("status")).to_have_text("专注已完成")
            expect(page.get_by_role("note")).to_be_visible()
            attempts = page.evaluate("attempts")
            page.clock.run_for(8_500)
            self.assertEqual(page.evaluate("attempts"), attempts)
            fresh = page.context.new_page()
            fresh.goto(page.url)
            fresh.get_by_role("button", name="开始短休").click()
            expect(fresh.get_by_role("status")).to_have_text("短休中")
            page.clock.run_for(4_200)
            expect(page.get_by_role("status")).to_have_text("短休中")
            expect(page.get_by_text("累计 1 轮", exact=True)).to_be_visible()
            self.assertEqual(page.evaluate("localStorage.getItem('pomodoro:v1')"),
                             fresh.evaluate("localStorage.getItem('pomodoro:v1')"))

    def test_visible_file_catches_a_break_delivered_just_after_its_completion(self):
        self.check_completion_handoff()

    def test_returning_file_catches_a_break_after_receiving_its_completion(self):
        self.check_completion_handoff(on_return=True)

    def check_completion_handoff(self, on_return=False):
        with self.file_with_pending_writes() as (page, other):
            other.close()
            page.clock.fast_forward(25 * 60_000 - 12_789)
            expect(page.get_by_role("status")).to_have_text("专注已完成")
            expect(page.get_by_role("note")).to_be_visible()
            attempts = page.evaluate("attempts")
            page.clock.run_for(8_500)
            fresh = page.context.new_page()
            fresh.goto(page.url)
            completed = fresh.evaluate("localStorage.getItem('pomodoro:v1')")
            self.assertIn("completedRun", json.loads(completed))
            fresh.get_by_role("button", name="开始短休").click()
            expect(fresh.get_by_role("status")).to_have_text("短休中")
            started = fresh.evaluate("localStorage.getItem('pomodoro:v1')")
            # The next idle check is 3.5 seconds away. A returning window
            # reads immediately. Deliver the second write 150 ms after either.
            page.evaluate("""([completed, started, delay]) => {
                const get = Storage.prototype.getItem, now = Date.now();
                window.restoreReads = () => { Storage.prototype.getItem = get; };
                Storage.prototype.getItem = function(key) {
                    if (key !== 'pomodoro:v1') return get.call(this, key);
                    return Date.now() - now < delay ? completed : started;
                };
            }""", [completed, started, 150 if on_return else 3650])
            if on_return:
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                expect(page.get_by_role("status")).to_have_text("专注已完成")
                page.clock.run_for(700)
            else:
                page.clock.run_for(4_200)
            expect(page.get_by_role("status")).to_have_text("短休中")
            page.evaluate("restoreReads()")
            page.clock.run_for(8_500)
            expect(page.get_by_role("status")).to_have_text("短休中")
            expect(page.get_by_text("累计 1 轮", exact=True)).to_be_visible()
            self.assertEqual(page.evaluate("attempts"), attempts)
            self.assertEqual(page.evaluate("localStorage.getItem('pomodoro:v1')"), started)
            self.assertEqual(fresh.evaluate("localStorage.getItem('pomodoro:v1')"), started)

    def test_visible_file_merges_running_edits_without_repeated_write_attempts(self):
        with self.file_with_pending_writes() as (page, other):
            short = page.get_by_role("slider", name="短休时长")
            short.press("ArrowRight")
            other.get_by_role("slider", name="长休时长").press("ArrowRight")
            page.clock.run_for(4_200)
            expect(short).to_have_value("6")
            expect(page.get_by_role("slider", name="长休时长")).to_have_value("16")
            count = page.evaluate("attempts")
            page.clock.run_for(12_000)
            self.assertEqual(page.evaluate("attempts"), count)
            page.evaluate("allowSave(); dispatchEvent(new Event('pageshow'))")
            page.clock.run_for(4_200)
            expect(other.get_by_role("slider", name="短休时长")).to_have_value("6")
            expect(other.get_by_role("timer")).to_have_text("24:27")
            expect(page.locator("summary")).not_to_contain_text("有未保存的进度")

    def test_incomplete_download_explains_recovery_without_changing_progress(self):
        with TemporaryDirectory(prefix="pomo-") as directory, sync_playwright() as playwright:
            engine = getattr(playwright, os.environ.get("POMODORO_BROWSER", "chromium"))
            target = Path(directory) / "番茄钟.html"
            full = (Path(__file__).resolve().parents[1] / "dist" / "pomodoro.html").read_bytes()
            target.write_bytes(full)
            with closing(engine.launch()) as browser:
                page = browser.new_page()
                page.goto(target.as_uri())
                page.get_by_role("button", name="开始", exact=True).click()
                page.get_by_role("button", name="暂停").click()
                saved = page.evaluate("localStorage.getItem('pomodoro:v1')")
                for size in (1024, len(full) // 2, full.index(b"<style>") + 1024):
                    with self.subTest(size=size):
                        target.write_bytes(full[:size])
                        page.goto(target.as_uri())
                        expect(page.get_by_role("alert")).to_contain_text("请重新获取完整的单文件版")
                        expect(page.get_by_role("link")).to_have_count(0)
                        expect(page).to_have_title("加载失败 · 番茄钟")
                        self.assertEqual(page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
                target.write_bytes(full)
                page.goto(target.as_uri())
                expect(page.get_by_role("status")).to_have_text("专注已暂停")
                self.assertEqual(page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_disk_entry_offers_portable_timer_when_site_assets_cannot_load(self):
        with TemporaryDirectory(prefix="pomo-") as directory, sync_playwright() as playwright:
            engine = getattr(playwright, os.environ.get("POMODORO_BROWSER", "chromium"))
            dist = Path(__file__).resolve().parents[1] / "dist"
            root = Path(directory) / "离线 #2"
            root.mkdir()
            # Copy both HTML files without the web server's assets directory.
            entry, portable = root / "index.html", root / "pomodoro.html"
            entry.write_bytes((dist / entry.name).read_bytes())
            portable.write_bytes((dist / portable.name).read_bytes())
            with closing(engine.launch()) as browser:
                page = browser.new_page()
                page.goto(entry.as_uri())
                page.get_by_role("link", name="打开单文件版").click(timeout=5000)
                expect(page.get_by_role("timer")).to_have_text("25:00")
                page.get_by_role("button", name="开始", exact=True).click()
                expect(page.get_by_role("status")).to_have_text("专注中")

                disabled = browser.new_page(java_script_enabled=False)
                disabled.goto(portable.as_uri())
                expect(disabled.locator("noscript")).to_be_visible()
                self.assertIn("需要 JavaScript", disabled.locator("body").inner_text())

                broken = root / "broken.html"
                broken.write_bytes(portable.read_bytes().replace(
                    b'<script type="module">', b'<script type="module">throw new Error();', 1,
                ))
                page.goto(broken.as_uri())
                expect(page.get_by_text("请重新获取完整的单文件版", exact=False)).to_be_visible()
                expect(page.get_by_role("link")).to_have_count(0)

    def test_refocus_after_reload_recovers_missed_changes_without_polling(self):
        with TemporaryDirectory(prefix="pomo-") as directory, sync_playwright() as playwright:
            root = Path(directory)
            target = root / "番茄钟.html"
            target.write_bytes((Path(__file__).resolve().parents[1] / "dist" / "pomodoro.html").read_bytes())
            engine = getattr(playwright, os.environ.get("POMODORO_BROWSER", "chromium"))
            with closing(engine.launch_persistent_context(root / "profile", headless=True)) as context:
                first, second = context.new_page(), context.new_page()
                # WebKit can stop delivering file: storage events after both tabs reload.
                second.add_init_script("""window.addEventListener('storage',
                    e => e.stopImmediatePropagation(), true)""")
                first.goto(target.as_uri())
                first.get_by_role("button", name="开始", exact=True).click()
                first.get_by_role("button", name="暂停").click()
                second.goto(target.as_uri())
                first.reload()
                second.reload()
                expect(second.get_by_role("status")).to_have_text("专注已暂停")
                first.get_by_role("button", name="继续").click()
                first.get_by_role("button", name="切到暗色").click()
                second.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(second.get_by_role("status")).to_have_text("专注中")
                expect(second.locator("html")).to_have_attribute("data-theme", "dark")
                first.get_by_role("button", name="重置").click()
                second.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(second.get_by_role("status")).to_have_text("专注")
                expect(second.get_by_role("timer")).to_have_text("25:00")
                expect(second.get_by_text("累计 0 轮", exact=True)).to_be_visible()

    def test_open_from_disk_restart_and_recover_without_network(self):
        with TemporaryDirectory(prefix="pomo-") as directory, sync_playwright() as playwright:
            browser = getattr(playwright, os.environ.get("POMODORO_BROWSER", "chromium"))
            root = Path(directory)
            source = Path(__file__).resolve().parents[1] / "dist" / "pomodoro.html"
            target = root / "离线 试用 #1" / "番茄钟.html"
            target.parent.mkdir()
            target.write_bytes(source.read_bytes())
            requests, errors = [], []

            def launch():
                return closing(browser.launch_persistent_context(root / "profile", headless=True))

            def open_timer(context):
                def deny(route):
                    requests.append(route.request.url)
                    route.abort()

                context.route(re.compile(r"^https?://"), deny)
                page = context.new_page()
                page.set_default_timeout(5000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(target.as_uri())
                expect(page.get_by_role("timer")).to_be_visible()
                self.assertEqual(page.evaluate("performance.getEntriesByType('resource').map(e => e.name)"), [])
                return page

            with launch() as context:
                page = open_timer(context)
                expect(page.get_by_role("timer")).to_have_text("25:00")
                page.get_by_role("slider", name="专注时长").press("Home")
                page.get_by_role("button", name="切到暗色").click()
                page.get_by_role("button", name="开始", exact=True).click()
                page.get_by_role("button", name="暂停").click()
                expect(page.get_by_role("status")).to_have_text("专注已暂停")
                saved = page.evaluate("localStorage.getItem('pomodoro:v1')")
                page.locator("summary").click()
                expect(page.get_by_text("单文件版可直接离线使用", exact=False)).to_be_visible()
                with page.expect_download() as info:
                    page.get_by_role("button", name="导出备份").click()
                backup = info.value.path().read_bytes()
                self.assertEqual(json.loads(backup)["session"], json.loads(saved))

            with launch() as context:
                page = open_timer(context)
                expect(page.get_by_role("status")).to_have_text("专注已暂停")
                expect(page.locator("html")).to_have_attribute("data-theme", "dark")
                self.assertEqual(page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
                page.get_by_role("button", name="重置").click()
                page.get_by_role("button", name="恢复默认时长").click()
                page.locator("summary").click()
                page.locator('input[type="file"]').set_input_files({
                    "name": "timer.json", "mimeType": "application/json", "buffer": backup,
                })
                page.get_by_role("button", name="确认恢复").click()
                expect(page.get_by_role("status")).to_have_text("专注已暂停")
                page.get_by_role("button", name="继续").click()
                page.reload()
                expect(page.get_by_role("status")).to_have_text("专注中")
            self.assertEqual(requests, [])
            self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
