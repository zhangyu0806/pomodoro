"""Exercise the production worker against a disposable loopback site."""

import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import errno
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import re
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


DIST = Path(__file__).resolve().parents[1] / "dist"
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css",
         ".webmanifest": "application/manifest+json", ".svg": "image/svg+xml",
         ".js": "text/javascript", ".woff2": "font/woff2"}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if getattr(self.server, "disconnected", False):
            self.close_connection = True
            return
        path = urlsplit(self.path).path
        if hasattr(self.server, "requests"):
            self.server.requests.append(path)
        delay = getattr(self.server, "delays", {}).get(path)
        if delay:
            requested, release = delay
            requested.set()
            release.wait(timeout=20)
        if path == getattr(self.server, "slow_style", None):
            self.server.style_requested.set()
            self.server.style_ready.wait(timeout=20)
        if path == getattr(self.server, "blocked_path", None):
            if self.server.prefix_size:
                body = self.server.files[path + "index.html"]
                self.send_response(200)
                self.send_header("Content-Type", TYPES[".html"])
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[:self.server.prefix_size])
                self.wfile.flush()
            self.server.gate.wait(timeout=20)
            self.close_connection = True
            return
        if path == "/pomodoro/" and getattr(self.server, "home_failure", None):
            self.send_response(self.server.home_failure)
            self.send_header("Content-Type", TYPES[".html"])
            if self.server.home_failure != 200:
                self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if path.endswith("/"):
            path += "index.html"
        if path == getattr(self.server, "html_fallback", None):
            path = "/pomodoro/index.html"
        body = self.server.files.get(path)
        if body is None:
            self.send_error(404)
            return
        self.send_response(200)
        types = getattr(self.server, "content_types", {})
        self.send_header("Content-Type", types.get(path, TYPES[Path(path).suffix]))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class LoopbackSite(ThreadingHTTPServer):
    allow_reuse_address = False


def loopback_site():
    # Port 0 can select browser-blocked ports (e.g. 1719 and 1720 on Windows).
    # Bind directly in the dynamic range so another process cannot take the
    # port between selection and startup.
    for port in random.sample(range(49152, 65536), 20):
        try:
            return LoopbackSite(("127.0.0.1", port), Handler)
        except OSError as error:
            if error.errno not in (errno.EADDRINUSE, errno.EACCES):
                raise
    raise OSError("Could not bind a loopback port for the offline tests")


class OfflineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        engine = os.environ.get("POMODORO_BROWSER", "chromium")
        cls.browser = getattr(cls.playwright, engine).launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.site = loopback_site()
        self.site.requests = []
        self.site.files = {
            "/pomodoro/" + path.relative_to(DIST).as_posix(): path.read_bytes()
            for path in DIST.rglob("*") if path.is_file() and path.suffix in TYPES
        }
        self.site.files["/other/index.html"] = b"Other app"
        self.thread = Thread(target=self.site.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_site)
        self.origin = f"http://127.0.0.1:{self.site.server_port}"
        self.base = self.origin + "/pomodoro/"
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)

    def stop_site(self):
        if self.thread.is_alive():
            self.site.shutdown()
            self.site.server_close()
            self.thread.join()

    def load(self):
        self.page.goto(self.base)
        expect(self.page.get_by_role("timer")).to_have_text("25:00")
        self.page.wait_for_function("!!navigator.serviceWorker.controller")
        self.assertEqual(self.page.evaluate("navigator.serviceWorker.controller.scriptURL"), self.base + "sw.js")

    def wait_for_async_check(self, page, check, arg=None, timeout=5):
        # wait_for_function can stop on a truthy Promise that resolves to false.
        # evaluate awaits the boolean. Use a real deadline even with a frozen page clock.
        end = time.monotonic() + timeout
        while not page.evaluate(check, arg):
            if time.monotonic() >= end:
                self.fail(f"Timed out waiting for {check}")
            time.sleep(0.05)

    def check_offline_status(self, ready):
        self.page.locator("summary").click()
        text = "离线缓存已就绪" if ready else "离线缓存尚未就绪"
        expect(self.page.get_by_text(text, exact=False)).to_be_visible()
        if ready:
            expect(self.page.get_by_role("button", name="下载单文件版")).to_have_count(0)
        self.page.locator("summary").click()

    def test_open_backup_rechecks_cache_on_window_focus(self):
        self.check_open_cache_status("focus")

    def test_open_backup_rechecks_cache_on_page_restore(self):
        self.check_open_cache_status("pageshow")

    def test_open_backup_rechecks_cache_after_reconnecting(self):
        self.check_open_cache_status("online")

    def check_open_cache_status(self, event):
        self.load()
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.page.get_by_role("button", name="暂停", exact=True).click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.page.locator("summary").click()
        ready = self.page.get_by_text("离线缓存已就绪", exact=False)
        download = self.page.get_by_role("button", name="下载单文件版")
        expect(ready).to_be_visible()
        # No visibilitychange or controllerchange accompanies this return.
        script = self.remove_cached_script()
        self.page.evaluate("name => window.dispatchEvent(new Event(name))", event)
        expect(self.page.get_by_text("离线缓存尚未就绪", exact=False)).to_be_visible(timeout=3000)
        download.focus()
        self.assertTrue(self.page.evaluate("url => fetch(url).then(r => r.ok)", script))
        self.wait_for_async_check(self.page, "async url => !!await caches.match(url)", script)
        self.page.evaluate("name => window.dispatchEvent(new Event(name))", event)
        expect(ready).to_be_visible(timeout=3000)
        expect(download).to_be_focused()
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_install_metadata_works_offline_under_the_timer_directory(self):
        self.load()
        for rel, filename in (("manifest", "manifest.webmanifest"), ("icon", "timer.svg")):
            link = self.page.locator(f'link[rel="{rel}"]')
            self.assertEqual(link.evaluate("el => el.href"), self.base + filename)
        self.assertNotIn("/favicon.ico", self.site.requests)
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("timer")).to_have_text("25:00")
        fetch = "path => fetch(path).then(r => r.text())"
        data = self.page.evaluate(fetch, "./manifest.webmanifest")
        self.assertEqual(data, (DIST / "manifest.webmanifest").read_text(encoding="utf-8"))
        manifest = json.loads(data)
        self.assertEqual(manifest["name"], "番茄钟")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["scope"], "./")
        self.assertEqual(manifest["start_url"], "./")
        self.assertNotIn("id", manifest)  # Use the start URL, including the subdirectory.
        self.assertEqual(manifest["icons"][0]["src"], "./timer.svg")
        icon = self.page.evaluate(fetch, manifest["icons"][0]["src"])
        self.assertEqual(icon, (DIST / "timer.svg").read_text(encoding="utf-8"))
        self.assertTrue(self.page.evaluate("""async () => {
            const image = new Image();
            image.src = './timer.svg';
            await image.decode();
            return image.naturalWidth > 0;
        }"""))

    def test_install_metadata_is_optional_for_the_offline_timer(self):
        for name in ("manifest.webmanifest", "timer.svg"):
            del self.site.files["/pomodoro/" + name]
        self.load()
        self.check_offline_status(True)
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("status")).to_have_text("专注中")

    def test_stalled_install_metadata_cannot_hold_up_offline_readiness(self):
        self.site.blocked_path = "/pomodoro/manifest.webmanifest"
        self.site.prefix_size = 0
        self.site.gate = Event()
        self.addCleanup(self.site.gate.set)
        self.page.goto(self.base, wait_until="domcontentloaded")
        self.page.wait_for_function("!!navigator.serviceWorker.controller", timeout=6500)
        self.assertIn(self.site.blocked_path, self.site.requests)
        self.check_offline_status(True)
        self.page.get_by_role("button", name="开始", exact=True).click()
        expect(self.page.get_by_role("status")).to_have_text("专注中")

    def test_offline_reopen_preserves_settings_and_pause(self):
        self.page.goto(self.origin + "/other/")
        self.page.evaluate("caches.open('pomodoro:' + location.origin + '/other/:test').then(() => true)")
        self.load()
        self.assertTrue(self.page.evaluate("caches.has('pomodoro:' + location.origin + '/other/:test')"))
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.page.close()
        other = self.context.new_page()
        other.goto(self.base + "index.html?reopen=1")
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        other.get_by_role("button", name="继续").click()
        expect(other.get_by_role("status")).to_have_text("专注中")
        other.get_by_role("button", name="重置").click()
        expect(other.get_by_role("timer")).to_have_text("01:00")

    def test_offline_browser_restart_credits_midnight_deadline_once(self):
        profile = TemporaryDirectory(prefix="pomo-")
        self.addCleanup(profile.cleanup)

        def launch():
            return closing(self.browser.browser_type.launch_persistent_context(
                profile.name, headless=True, timezone_id="Asia/Taipei",
            ))

        # Start just before midnight on Jan 1. The one-minute round ends on Jan 2.
        start = datetime(2026, 1, 1, 15, 59, 15, tzinfo=timezone.utc)
        with launch() as browser:
            page = browser.new_page()
            page.set_default_timeout(5000)
            page.clock.install(time=start)
            page.clock.pause_at(start + timedelta(seconds=1))
            page.goto(self.base)
            page.wait_for_function("!!navigator.serviceWorker.controller")
            page.get_by_role("button", name="切到暗色").click()
            focus = page.get_by_role("slider", name="专注时长")
            focus.press("Home")
            page.get_by_role("button", name="开始", exact=True).click()
            focus.press("ArrowRight")
            expect(page.get_by_text("下轮专注 2 分钟", exact=True)).to_be_visible()

        self.stop_site()
        with launch() as browser:
            page = browser.new_page()
            page.set_default_timeout(5000)
            # Reopen on Jan 3 with neither a running server nor the old browser process.
            page.clock.install(time=start + timedelta(days=1, minutes=2))
            page.goto(self.base)
            expect(page.get_by_role("status")).to_have_text("专注已完成")
            expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            expect(page.get_by_role("slider", name="专注时长")).to_have_value("2")
            page.reload()
            expect(page.get_by_text("今日专注 0 轮 · 0 分钟", exact=True)).to_be_visible()
            expect(page.get_by_text("累计 1 轮", exact=True)).to_be_visible()
            page.get_by_role("button", name="近 7 天").click()
            expect(page.get_by_role("table")).to_have_accessible_name("近 7 天共 1 轮 · 1 分钟")
            day = page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.daily")
            self.assertEqual(day, {"day": "2026-1-2", "rounds": 1, "minutes": 1})

    def test_reconnect_after_failed_registration_preserves_the_running_deadline(self):
        worker = self.site.files.pop("/pomodoro/sw.js")
        self.page.add_init_script("""
            const workers = navigator.serviceWorker;
            const register = workers.register.bind(workers);
            workers.register = (...args) => register(...args).catch(error => {
                window.registrationFailed = true;
                throw error;
            });
        """)
        self.page.goto(self.base)
        self.page.wait_for_function("window.registrationFailed")
        self.page.get_by_role("button", name="开始", exact=True).click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.page.locator("summary").click()
        download = self.page.get_by_role("button", name="下载单文件版")
        download.focus()
        expect(self.page.get_by_text("刷新前先导出备份", exact=False)).to_be_visible()
        self.context.set_offline(True)
        self.page.wait_for_function("!navigator.onLine", timeout=3000)
        self.site.files["/pomodoro/sw.js"] = worker
        self.context.set_offline(False)
        self.page.wait_for_function("!!navigator.serviceWorker.controller", timeout=3000)
        expect(self.page.get_by_text("离线缓存已就绪", exact=False)).to_be_visible()
        expect(download).to_be_focused()
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.site.disconnected = True
        self.page.reload(timeout=3000)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_reconnect_waits_for_an_interrupted_install_and_retries_once(self):
        worker = "/pomodoro/sw.js"
        original = self.site.files[worker]
        self.site.files[worker] += b"""
            self.addEventListener("install", event => event.waitUntil(Promise.reject(Error("interrupted"))));
        """
        self.page.add_init_script("""
            window.attempts = 0;
            const workers = navigator.serviceWorker;
            const register = workers.register.bind(workers);
            workers.register = async (...args) => {
                window.attempts++;
                const result = await register(...args);
                if (window.attempts === 1) {
                    const next = result.installing;
                    if (next && next.state === 'installing') {
                        await new Promise(resolve => next.addEventListener('statechange', resolve, {once: true}));
                    }
                    await new Promise(resolve => { window.release = resolve; });
                }
                return result;
            };
        """)
        self.page.goto(self.base)
        self.page.wait_for_function("!!window.release")
        self.site.files[worker] = original
        self.page.evaluate("""() => {
            for (let i = 0; i < 4; i++) window.dispatchEvent(new Event("online"));
            window.release();
        }""")
        self.page.wait_for_function("!!navigator.serviceWorker.controller", timeout=3000)
        self.page.evaluate("window.dispatchEvent(new Event('online'))")
        self.check_offline_status(True)
        self.assertEqual(self.page.evaluate("window.attempts"), 2)

    def test_connection_returns_during_a_failed_offline_retry(self):
        worker = "/pomodoro/sw.js"
        original = self.site.files.pop(worker)
        self.page.add_init_script("""
            const workers = navigator.serviceWorker;
            const register = workers.register.bind(workers);
            window.attempts = 0;
            window.failures = 0;
            workers.register = async (...args) => {
                ++window.attempts;
                try {
                    return await register(...args);
                } catch (error) {
                    if (++window.failures === 2) await new Promise(resolve => { window.release = resolve; });
                    throw error;
                }
            };
        """)
        self.page.goto(self.base)
        self.page.wait_for_function("window.failures === 1", timeout=3000)
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.page.get_by_role("button", name="暂停", exact=True).click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.page.evaluate("window.dispatchEvent(new Event('online'))")
        self.page.wait_for_function("!!window.release", timeout=3000)
        self.site.files[worker] = original
        self.page.evaluate("""() => {
            for (let i = 0; i < 4; i++) window.dispatchEvent(new Event("online"));
            window.release();
        }""")
        self.page.wait_for_function("!!navigator.serviceWorker.controller", timeout=3000)
        self.assertEqual(self.page.evaluate("window.attempts"), 3)
        self.check_offline_status(True)
        self.site.disconnected = True
        self.page.reload(timeout=3000)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_unavailable_worker_does_not_block_online_timer(self):
        self.page.add_init_script("""Object.defineProperty(navigator, 'serviceWorker', {
            value: Object.assign(new EventTarget(), {
                register: () => Promise.reject(new Error('registration disabled'))
            })
        })""")
        self.page.goto(self.base)
        self.check_offline_status(False)
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.page.reload()
        expect(self.page.get_by_role("status")).to_have_text("专注中")

    def test_denied_worker_access_does_not_throw_on_startup(self):
        errors = []
        self.page.on("pageerror", lambda error: errors.append(str(error)))
        self.page.add_init_script("""Object.defineProperty(navigator, 'serviceWorker', {
            get() { throw new DOMException('worker blocked', 'SecurityError'); }
        })""")
        self.page.goto(self.base)
        self.check_offline_status(False)
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.page.reload()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.assertEqual(errors, [])

    def prepare_download(self):
        # Let the timer load immediately but delay the worker's separate
        # index.html fetch and the user-requested portable file independently.
        entry, file = "/pomodoro/index.html", "/pomodoro/pomodoro.html"
        self.site.delays = {path: (Event(), Event()) for path in (entry, file)}
        for _, release in self.site.delays.values():
            self.addCleanup(release.set)
        self.page.goto(self.base)
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.page.locator("summary").click()
        button = self.page.get_by_role("button", name="下载单文件版")
        expect(button).to_be_visible()
        self.assertTrue(self.site.delays[entry][0].wait(5))
        self.assertNotIn(file, self.site.requests)
        return button

    def stalled_download(self):
        button = self.prepare_download()
        entry, file = "/pomodoro/index.html", "/pomodoro/pomodoro.html"
        button.press("Enter")
        self.assertTrue(self.site.delays[file][0].wait(5))
        expect(self.page.get_by_role("button", name="正在下载…")).to_be_visible()
        return self.site.delays[entry][1], self.site.delays[file][1]

    def finish_install_before_activation(self):
        self.site.delays["/pomodoro/index.html"][1].set()
        expect(self.page.get_by_text("离线缓存已就绪", exact=False)).to_be_visible()
        self.assertNotIn("/pomodoro/pomodoro.html", self.site.requests)
        self.site.delays["/pomodoro/pomodoro.html"][1].set()

    def test_install_finishing_keeps_a_focused_download_available(self):
        button = self.prepare_download()
        button.focus()
        self.finish_install_before_activation()
        expect(button).to_be_focused()
        with self.page.expect_download() as info:
            self.page.keyboard.press("Enter")
        self.assertEqual(info.value.path().read_bytes(), self.site.files["/pomodoro/pomodoro.html"])

    def test_install_finishing_keeps_a_pressed_download_under_the_pointer(self):
        button = self.prepare_download()
        button.hover()
        self.page.mouse.down()
        self.finish_install_before_activation()
        expect(button).to_be_visible()
        with self.page.expect_download() as info:
            self.page.mouse.up()
        self.assertEqual(info.value.path().read_bytes(), self.site.files["/pomodoro/pomodoro.html"])

    def test_install_finishing_does_not_drop_a_requested_download_or_keyboard_focus(self):
        ready, finish = self.stalled_download()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        ready.set()
        expect(self.page.get_by_text("离线缓存已就绪", exact=False)).to_be_visible()
        busy = self.page.get_by_role("button", name="正在下载…")
        expect(busy).to_be_focused()
        self.page.keyboard.press("Enter")
        with self.page.expect_download() as info:
            finish.set()
        self.assertEqual(info.value.path().read_bytes(), self.site.files["/pomodoro/pomodoro.html"])
        self.assertEqual(self.site.requests.count("/pomodoro/pomodoro.html"), 1)
        expect(self.page.get_by_role("button", name="下载单文件版")).to_be_focused()
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.page.locator("summary").click()
        self.check_offline_status(True)

    def test_closing_backup_keeps_a_requested_download_alive(self):
        ready, finish = self.stalled_download()
        self.page.locator("summary").click()
        ready.set()
        self.page.wait_for_function("!!navigator.serviceWorker.controller")
        with self.page.expect_download() as info:
            finish.set()
        self.assertEqual(info.value.path().read_bytes(), self.site.files["/pomodoro/pomodoro.html"])
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.check_offline_status(True)

    def test_install_does_not_hide_a_failed_portable_download_or_skip_integrity(self):
        downloads = []
        self.page.on("download", lambda item: downloads.append(item))
        ready, finish = self.stalled_download()
        ready.set()
        expect(self.page.get_by_text("离线缓存已就绪", exact=False)).to_be_visible()
        path = "/pomodoro/pomodoro.html"
        valid = self.site.files[path]
        self.site.files[path] = self.site.files["/pomodoro/index.html"]
        finish.set()
        expect(self.page.get_by_text("下载失败", exact=False)).to_be_visible()
        self.assertEqual(downloads, [])
        self.site.files[path] = valid
        with self.page.expect_download() as info:
            self.page.get_by_role("button", name="下载单文件版").press("Enter")
        self.assertEqual(info.value.path().read_bytes(), valid)

    def test_unavailable_cache_offers_verified_portable_copy_without_user_data(self):
        self.page.add_init_script("Object.defineProperty(navigator, 'serviceWorker', {value: undefined})")
        downloads, requests = [], []
        self.page.on("download", lambda item: downloads.append(item))
        self.page.on("request", lambda request: requests.append(request.url))
        self.page.goto(self.base)
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.page.locator("summary").click()
        button = self.page.get_by_role("button", name="下载单文件版")
        expect(button).to_be_visible()
        self.assertNotIn(self.base + "pomodoro.html", requests)
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        path = "/pomodoro/pomodoro.html"
        portable = self.site.files.pop(path)
        button.click()
        expect(self.page.get_by_text("下载失败", exact=False)).to_be_visible()
        self.site.files[path] = self.site.files["/pomodoro/index.html"]
        with self.page.expect_request(self.base + "pomodoro.html"):
            button.click()
        expect(self.page.get_by_text("下载失败", exact=False)).to_be_visible()
        self.assertEqual(downloads, [])
        self.site.files[path] = portable
        with self.page.expect_download() as info:
            button.click()
        self.assertEqual(info.value.suggested_filename, "番茄钟.html")
        self.assertEqual(info.value.path().read_bytes(), portable)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.stop_site()
        with TemporaryDirectory(prefix="pomo-") as folder:
            file = Path(folder) / info.value.suggested_filename
            info.value.save_as(file)
            self.page.goto(file.as_uri())
            expect(self.page.get_by_role("timer")).to_have_text("25:00")
            self.page.locator("summary").click()
            expect(button).to_have_count(0)

    def test_online_visit_repairs_evicted_assets(self):
        self.load()
        self.page.evaluate("""async () => {
            for (const key of await caches.keys()) {
                if (key.startsWith('pomodoro:' + location.href)) await caches.delete(key);
            }
        }""")
        self.assertEqual(self.page.evaluate("caches.keys()"), [])
        self.page.reload()
        expect(self.page.get_by_role("timer")).to_have_text("25:00")
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("timer")).to_have_text("25:00")

    def test_online_visit_repairs_a_missing_script_even_when_index_survives(self):
        self.load()
        self.check_offline_status(True)
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.assertTrue(self.page.evaluate("""async () => {
            const name = (await caches.keys()).find(s => s.startsWith('pomodoro:' + location.href));
            const cache = await caches.open(name);
            return await cache.delete(document.querySelector('script[src]').src);
        }"""))
        self.check_offline_status(False)
        self.page.reload()
        expect(self.page.get_by_role("timer")).to_have_text("01:00")
        self.check_offline_status(True)
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("timer")).to_have_text("01:00")
        self.check_offline_status(True)

    def test_a_plain_text_script_cannot_trap_the_timer_in_a_retry_loop(self):
        self.check_mislabeled_response("script")

    def test_a_plain_text_home_offers_retry_instead_of_showing_source(self):
        self.check_mislabeled_response("home")

    def check_mislabeled_response(self, resource):
        self.start_second_round()
        self.page.clock.fast_forward(1_000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        if resource == "home":
            self.evict_entry()
            path = "/pomodoro/index.html"
            restored_type = "text/html; charset=utf-8"
        else:
            path = self.remove_cached_script()
            restored_type = "Application/JavaScript; charset=utf-8"
        # The bytes still pass the build's integrity check.
        self.site.content_types = {path: "text/plain; charset=utf-8"}
        other = self.context.new_page()
        other.goto(self.base, timeout=5000)
        retry = other.get_by_role("link", name="重新加载")
        expect(retry).to_be_visible()
        self.check_offline_status(False)
        self.assertFalse(self.page.evaluate("url => caches.match(url).then(r => !!r)", path))
        self.site.content_types[path] = restored_type
        retry.click()
        expect(other.get_by_role("timer")).to_have_text("24:59")
        self.check_offline_status(True)
        self.stop_site()
        other.reload(timeout=5000)
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        expect(other.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_offline_start_does_not_wait_for_the_stylesheet_cache(self):
        self.check_stalled_cache("style", offline=True)

    def test_stalled_cache_reads_still_allow_the_online_timer(self):
        self.check_stalled_cache("all")

    def test_cache_access_throwing_still_allows_the_online_timer(self):
        self.check_stalled_cache("denied")

    def test_stalled_cache_reads_offline_offer_retry(self):
        self.check_stalled_cache("all", offline=True)

    def test_slow_but_available_cache_survives_a_failed_network_fallback(self):
        self.check_stalled_cache("slow", offline=True)

    def test_stalled_cleanup_after_eviction_does_not_delay_the_home_page(self):
        self.check_stalled_cache("delete")

    def check_stalled_cache(self, operation, offline=False):
        worker = "/pomodoro/sw.js"
        self.site.files[worker] = b"""
            let held, release;
            const waiting = new Promise(resolve => { release = resolve; });
            function hold(owner, method) {
                const original = owner[method];
                owner[method] = function(input, ...args) {
                    if (held === 'denied') throw new DOMException('blocked', 'SecurityError');
                    const proceed = () => original.call(this, input, ...args);
                    const style = (input.url || input).endsWith('.css');
                    if (method === 'match' && held === 'slow') {
                        // Let the network fallback fail before the cache responds.
                        return new Promise(resolve => setTimeout(resolve, 1650)).then(proceed);
                    }
                    if (held === method || (method === 'match' && (held === 'all' || held === 'style' && style))) {
                        return waiting.then(proceed);
                    }
                    return proceed();
                };
            }
            hold(CacheStorage.prototype, 'match');
            hold(Cache.prototype, 'match');
            hold(CacheStorage.prototype, 'delete');
            self.addEventListener('message', event => {
                if (event.data?.command !== 'hold') return;
                held = event.data.operation;
                if (!held) release();
                event.ports[0].postMessage(true);
            });
        """ + self.site.files[worker]
        self.start_second_round()
        self.page.clock.fast_forward(1_000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        if operation == "delete":
            self.assertTrue(self.page.evaluate("""async () => {
                const name = (await caches.keys()).find(k => k.startsWith('pomodoro:' + location.href));
                return caches.delete(name);
            }"""))
        control = """operation => new Promise(resolve => {
            const {port1, port2} = new MessageChannel();
            port1.onmessage = e => { port1.close(); resolve(e.data); };
            navigator.serviceWorker.controller.postMessage({command: 'hold', operation}, [port2]);
        })"""
        self.assertTrue(self.page.evaluate(control, operation))
        self.site.disconnected = offline
        other = self.context.new_page()
        retry = other.get_by_role("link", name="重新加载")
        try:
            other.goto(self.base, wait_until="commit", timeout=5000)
            if offline and operation == "all":
                expect(retry).to_be_visible(timeout=3000)
            else:
                expect(other.get_by_role("timer")).to_have_text("24:59", timeout=3000)
                expect(other.get_by_role("status")).to_have_text("专注已暂停")
        finally:
            self.assertTrue(self.page.evaluate(control, None))
        self.site.disconnected = False
        if offline and operation == "all":
            retry.click()
        expect(other.get_by_role("timer")).to_have_text("24:59")
        self.check_offline_status(True)
        self.stop_site()
        other.reload(timeout=5000)
        expect(other.get_by_role("timer")).to_have_text("24:59")
        expect(other.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_a_pending_script_cache_write_does_not_block_the_online_timer(self):
        self.check_pending_asset(".js")

    def test_offline_refresh_can_use_a_stylesheet_still_being_saved(self):
        self.check_pending_asset(".css")

    def check_pending_asset(self, suffix):
        worker = "/pomodoro/sw.js"
        self.site.files[worker] = b"const suffix = " + json.dumps(suffix).encode() + b""";
            let release;
            const write = Cache.prototype.put;
            Cache.prototype.put = async function(key, response) {
                if (typeof key === 'string' && key.endsWith(suffix)) {
                    await new Promise(resolve => { release = resolve; });
                }
                return write.call(this, key, response);
            };
            self.addEventListener('message', event => {
                if (event.data === 'writing') event.ports[0].postMessage(!!release);
            });
            self.addEventListener('fetch', event => {
                if (event.request.mode === 'navigate' && release) setTimeout(release, 300);
            });
        """ + self.site.files[worker]
        self.start_second_round()
        self.page.clock.fast_forward(1_000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        asset = self.page.locator("script[src]" if suffix == ".js" else "link[rel=stylesheet]").evaluate(
            "el => el.src || el.href")
        self.assertTrue(self.page.evaluate("""async url => {
            const name = (await caches.keys()).find(s => s.startsWith('pomodoro:' + location.href));
            return (await caches.open(name)).delete(url);
        }""", asset))
        other = self.context.new_page()
        other.goto(self.base, wait_until="commit", timeout=5000)
        self.wait_for_async_check(self.page, """() => new Promise(resolve => {
            const {port1, port2} = new MessageChannel();
            port1.onmessage = e => { port1.close(); resolve(e.data); };
            navigator.serviceWorker.controller.postMessage('writing', [port2]);
        })""")
        expect(other.get_by_role("timer")).to_have_text("24:59", timeout=3000)
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        self.assertFalse(self.page.evaluate("url => caches.match(url).then(r => !!r)", asset))
        # Go offline before the write completes. The second navigation can
        # use the verified asset without holding up the first one.
        self.stop_site()
        other.reload(timeout=5000)
        expect(other.get_by_role("timer")).to_have_text("24:59")
        expect(other.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.assertTrue(other.evaluate("url => caches.match(url).then(r => !!r)", asset))
        expect(other.locator("main")).to_have_css("display", "flex")

    def test_slow_stylesheet_allows_resume_and_applies_when_ready(self):
        self.check_slow_stylesheet()

    def test_slow_stylesheet_can_display_a_verified_copy_before_the_server_recovers(self):
        self.check_slow_stylesheet(use_copy=True)

    def test_slow_stylesheet_without_a_local_copy_does_not_hide_the_timer(self):
        self.check_slow_stylesheet(remove_copy=True)

    def remove_offline_copy(self):
        self.page.evaluate("""() => new Promise((resolve, reject) => {
            const request = indexedDB.deleteDatabase('pomodoro:' + location.href + ':offline');
            request.onsuccess = () => resolve();
            request.onerror = request.onblocked = reject;
        })""")

    def check_slow_stylesheet(self, use_copy=False, remove_copy=False):
        self.load()
        if remove_copy:
            self.remove_offline_copy()
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.page.get_by_role("button", name="暂停").click()
        self.site.slow_style = self.page.evaluate("""async () => {
            const cache = await caches.open((await caches.keys())[0]);
            const url = document.querySelector('link[rel=stylesheet]').href;
            return await cache.delete(url) ? new URL(url).pathname : null;
        }""")
        self.assertIsNotNone(self.site.slow_style)
        self.site.requests.clear()
        self.site.style_requested = Event()
        self.site.style_ready = Event()
        self.addCleanup(self.site.style_ready.set)
        other = self.context.new_page()
        other.goto(self.base, wait_until="commit")
        self.assertTrue(self.site.style_requested.wait(timeout=5))
        expect(other.get_by_role("timer")).to_be_hidden()
        if use_copy:
            other.wait_for_load_state("load", timeout=3000)
            expect(other.locator("main")).to_have_css("display", "flex")
            self.check_offline_status(False)
        if remove_copy:
            expect(other.get_by_role("timer")).to_be_visible(timeout=3000)
            self.assertTrue(other.evaluate("!document.querySelector('link[rel=stylesheet]').sheet"))
        other.get_by_role("button", name="继续", exact=True).click(timeout=12_000)
        expect(other.get_by_role("status")).to_have_text("专注中")
        self.assertFalse(self.site.style_ready.is_set())
        self.site.style_ready.set()
        other.wait_for_load_state("load", timeout=5000)
        expect(other.locator("main")).to_have_css("display", "flex")
        self.assertEqual(self.site.requests.count(self.site.slow_style), 1)
        if use_copy:
            self.wait_for_async_check(other, """async () =>
                !!await caches.match(document.querySelector('link[rel=stylesheet]').href)""")
            self.check_offline_status(True)
        self.stop_site()
        other.reload()
        expect(other.get_by_role("status")).to_have_text("专注中")
        expect(other.locator("main")).to_have_css("display", "flex")

    def test_offline_missing_style_still_allows_access_to_timer_and_backup(self):
        self.load()
        self.assertTrue(self.page.evaluate("""async () => {
            const name = (await caches.keys()).find(s => s.startsWith('pomodoro:' + location.href));
            const cache = await caches.open(name);
            return await cache.delete(document.querySelector('link[rel=stylesheet]').href);
        }"""))
        self.stop_site()
        self.page.reload()
        self.page.get_by_role("button", name="开始", exact=True).click()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.check_offline_status(False)

    def test_evicted_cache_offline_explains_recovery_then_resumes_saved_timer(self):
        self.load()
        self.page.get_by_role("button", name="开始", exact=True).click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        for loss in ("script", "all"):
            self.assertTrue(self.page.evaluate("""async loss => {
                const name = (await caches.keys()).find(s => s.startsWith('pomodoro:' + location.href));
                if (loss === 'all') return await caches.delete(name);
                const cache = await caches.open(name);
                return await cache.delete(document.querySelector('script[src]').src);
            }""", loss))
            self.site.disconnected = True
            self.page.reload()
            expect(self.page.get_by_role("heading")).to_have_text("请联网重试")
            self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
            self.site.disconnected = False
            self.page.get_by_role("link", name="重新加载").click()
            expect(self.page.get_by_role("status")).to_have_text("专注中")
            self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
            self.check_offline_status(True)
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("status")).to_have_text("专注中")

    def empty_named_cache(self):
        # WebKit can keep the cache name but lose all its entries when
        # restarting a worker. Deleting the entire cache is a different case.
        self.assertTrue(self.page.evaluate("""async () => {
            const name = (await caches.keys()).find(key => key.startsWith('pomodoro:' + location.href));
            const cache = await caches.open(name);
            const keys = await cache.keys();
            await Promise.all(keys.map(key => cache.delete(key)));
            return keys.length >= 3 && await caches.has(name) && !(await cache.keys()).length;
        }"""))

    def test_empty_named_cache_recovers_offline_pause_and_statistics(self):
        self.start_second_round()
        self.page.clock.fast_forward(1000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.empty_named_cache()
        self.stop_site()
        self.page.close()
        other = self.context.new_page()
        other.goto(self.base + "index.html?reopen=1", timeout=5000)
        for attempt in range(2):
            if attempt:
                other.reload(timeout=5000)
            expect(other.get_by_role("status")).to_have_text("专注已暂停")
            expect(other).to_have_title("24:59 专注已暂停 · 番茄钟")
            expect(other.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
            expect(other.locator("main")).to_have_css("display", "flex")
            self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        for file in ("manifest.webmanifest", "timer.svg"):
            actual = other.evaluate("""async file => {
                const response = await fetch(file);
                return [response.headers.get("Content-Type"), [...new Uint8Array(await response.arrayBuffer())]];
            }""", file)
            self.assertEqual(actual, [TYPES[Path(file).suffix], list((DIST / file).read_bytes())])
        other.get_by_role("button", name="继续").click()
        expect(other.get_by_role("status")).to_have_text("专注中")

    def check_interrupted_home_with_copy(self, stalled):
        self.start_second_round()
        self.page.clock.fast_forward(1000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.empty_named_cache()
        if stalled:
            self.block_request("/pomodoro/", prefix_size=1024)
        else:
            self.site.files["/pomodoro/index.html"] = b"  \n"
        self.page.reload(timeout=3000)
        for attempt in range(2):
            if attempt:
                self.site.disconnected = True
                self.page.reload(timeout=3000)
            expect(self.page.get_by_role("timer")).to_have_text("24:59")
            expect(self.page.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
            self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_stalled_document_after_cache_loss_can_use_a_verified_copy(self):
        self.check_interrupted_home_with_copy(stalled=True)

    def test_blank_document_after_cache_loss_can_use_a_verified_copy(self):
        self.check_interrupted_home_with_copy(stalled=False)

    def test_empty_cache_can_recover_while_the_first_copy_is_still_being_saved(self):
        worker = "/pomodoro/sw.js"
        # Listen before the worker handles the navigation with respondWith.
        self.site.files[worker] = b"""
            let resume;
            const record = shellRecord;
            shellRecord = async (value, ...args) => {
                if (value && !resume) await new Promise(resolve => { resume = resolve; });
                return record(value, ...args);
            };
            self.addEventListener("fetch", event => {
                if (event.request.mode === "navigate" && resume) setTimeout(resume, 300);
            });
        """ + self.site.files[worker]
        self.check_interrupted_home_with_copy(stalled=False)

    def test_empty_cache_does_not_use_the_copy_over_a_real_new_document(self):
        self.load()
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.page.get_by_role("button", name="暂停", exact=True).click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.empty_named_cache()
        self.site.files["/pomodoro/index.html"] = b"<html><body><main>New timer</main></body></html>"
        self.page.reload(timeout=3000)
        expect(self.page.get_by_text("New timer", exact=True)).to_be_visible()
        self.assertFalse(self.page.evaluate("caches.match('index.html').then(r => !!r)"))
        # The unrelated document was not a request to discard offline access.
        self.site.disconnected = True
        other = self.context.new_page()
        other.goto(self.base, timeout=3000)
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        # Respect explicit removal of the entire cache.
        self.assertTrue(other.evaluate("async () => caches.delete((await caches.keys())[0])"))
        other.reload(timeout=3000)
        expect(other.get_by_role("link", name="重新加载")).to_be_visible()
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_healthy_entry_with_unavailable_assets_uses_the_same_offline_build(self):
        self.check_assets_from_copy(slow=False)

    def test_slow_copy_can_supply_a_stalled_script_after_the_entry_arrives(self):
        self.check_assets_from_copy(slow=True)

    def check_assets_from_copy(self, slow):
        if slow:
            self.site.files["/pomodoro/sw.js"] += b"""
                const get = readBackup;
                readBackup = async (...args) => {
                    const result = await get(...args);
                    await new Promise(resolve => setTimeout(resolve, 1300));
                    return result;
                };
            """
        self.start_second_round()
        self.page.clock.fast_forward(1000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.empty_named_cache()
        script = next(key for key in self.site.files if "/assets/" in key and key.endswith(".js"))
        if slow:
            self.block_request(script)
        else:
            self.site.files.pop(script)
            self.site.files.pop(next(key for key in self.site.files if key.endswith(".css")))
        self.site.requests.clear()
        self.page.reload(timeout=3000)
        self.assertIn("/pomodoro/", self.site.requests)
        expect(self.page.get_by_role("timer")).to_have_text("24:59", timeout=1000)
        self.check_offline_status(True)
        self.site.disconnected = True
        self.page.reload(timeout=3000)
        expect(self.page.get_by_role("timer")).to_have_text("24:59", timeout=1000)
        expect(self.page.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_empty_cache_does_not_inject_a_backup_script_into_different_html(self):
        self.load()
        self.empty_named_cache()
        self.site.files["/pomodoro/index.html"] += b"<!-- new entry -->"
        script = next(key for key in self.site.files if "/assets/" in key and key.endswith(".js"))
        self.site.files.pop(script)
        self.page.reload(timeout=3000)
        expect(self.page.get_by_role("link", name="重新加载")).to_be_visible()
        self.assertFalse(self.page.evaluate("path => caches.match(path).then(r => !!r)", script))

    def test_late_empty_cache_result_can_still_restore_the_offline_timer(self):
        self.check_slow_empty_cache(b"""
            const match = caches.match.bind(caches);
            let remaining = 2;
            caches.match = async (key, ...args) => {
                if ((key.endsWith('index.html') || key.endsWith('.js')) && remaining-- > 0) {
                    await new Promise(resolve => setTimeout(resolve, 1300));
                }
                return match(key, ...args);
            };
        """)

    def test_slow_local_copy_after_immediate_network_failure(self):
        self.check_slow_empty_cache(b"""
            const copy = readBackup;
            readBackup = async (...args) => {
                await new Promise(resolve => setTimeout(resolve, 1300));
                return copy(...args);
            };
        """)

    def check_slow_empty_cache(self, delay):
        self.site.files["/pomodoro/sw.js"] += delay
        self.start_second_round()
        self.page.clock.fast_forward(1000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.empty_named_cache()
        self.site.disconnected = True
        for _ in range(2):
            self.page.reload(timeout=3000)
            expect(self.page.get_by_role("timer")).to_have_text("24:59", timeout=1000)
            expect(self.page.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
            self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_two_offline_windows_share_an_incomplete_shell_recovery(self):
        first, second = self.start_shared_recovery(offline=True)
        second.goto(self.base, timeout=5000)
        for page in (first, second):
            expect(page.get_by_role("timer")).to_have_text("01:00")

    def test_second_window_can_restore_while_its_network_response_stalls(self):
        first, second = self.start_shared_recovery(offline=False)
        # No second navigation has released the first window's cache write yet.
        expect(first.get_by_role("timer")).to_have_text("01:00", timeout=3000)
        self.block_request("/pomodoro/", prefix_size=1024)
        second.goto(self.base, timeout=3000)
        for page in (first, second):
            expect(page.get_by_role("timer")).to_have_text("01:00")
        self.site.disconnected = True
        second.reload(timeout=3000)
        expect(second.get_by_role("timer")).to_have_text("01:00")

    def test_second_window_can_load_a_new_document_during_recovery(self):
        first, second = self.start_shared_recovery(offline=False, hold_writes=True)
        expect(first.get_by_role("timer")).to_have_text("01:00", timeout=3000)
        self.site.files["/pomodoro/index.html"] = b"<html><body>Another version</body></html>"
        second.goto(self.base, timeout=3000)
        expect(first.get_by_role("timer")).to_have_text("01:00")
        expect(second.get_by_text("Another version", exact=True)).to_be_visible()
        self.site.disconnected = True
        second.reload(timeout=3000)
        expect(second.get_by_role("timer")).to_have_text("01:00")
        self.assertFalse(second.evaluate("caches.match('index.html').then(r => !!r)"))
        self.assertTrue(second.evaluate("async () => caches.delete((await caches.keys())[0])"))
        second.reload(timeout=3000)
        expect(second.get_by_role("link", name="重新加载")).to_be_visible()

    def start_shared_recovery(self, offline, hold_writes=False):
        worker = "/pomodoro/sw.js"
        self.site.files[worker] = b"const hold = " + json.dumps(hold_writes).encode() + b""";
            let resume;
            const put = Cache.prototype.put;
            Cache.prototype.put = async function(key, response) {
                if (key === absolute("index.html")) await new Promise(resolve => { resume = resolve; });
                return put.call(this, key, response);
            };
            self.addEventListener("fetch", event => {
                if (event.request.mode === "navigate" && resume && !hold) setTimeout(resume, 100);
            });
        """ + self.site.files[worker]
        self.load()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.empty_named_cache()
        first, second = self.context.new_page(), self.context.new_page()
        if offline:
            self.stop_site()
        else:
            self.site.home_failure = 503
        first.evaluate("url => location.assign(url)", self.base)
        self.wait_for_async_check(self.page, """async () => !!await caches.match(
            document.querySelector('script[src]').src)""")
        self.site.home_failure = None
        return first, second

    def observe_offline_copy(self):
        self.site.files["/pomodoro/sw.js"] += b"""
            self.addEventListener('message', event => {
                if (event.data !== 'check-copy') return;
                const ready = readCopy(build.shell).then(copy => !!copy, () => false);
                event.waitUntil(ready.then(ok => event.ports[0].postMessage(ok)));
            });
        """

    copy_ready = """() => new Promise(resolve => {
        const {port1, port2} = new MessageChannel();
        port1.onmessage = e => { port1.close(); resolve(e.data); };
        navigator.serviceWorker.controller.postMessage('check-copy', [port2]);
    })"""

    def check_second_outage(self):
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.wait_for_async_check(self.page, self.copy_ready)
        self.empty_named_cache()
        self.site.home_failure = 503
        self.page.reload(timeout=3000)
        expect(self.page.get_by_role("timer")).to_have_text("01:00")
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_later_visit_can_retry_the_first_offline_copy_after_quota_failure(self):
        self.observe_offline_copy()
        self.site.files["/pomodoro/sw.js"] += b"""
            const put = IDBObjectStore.prototype.put;
            IDBObjectStore.prototype.put = function(...args) {
                if (this.name === 'shell' && self.registration.active?.state === 'activating') {
                    throw new DOMException('full', 'QuotaExceededError');
                }
                return put.apply(this, args);
            };
        """
        self.load()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.assertFalse(self.page.evaluate(self.copy_ready))
        self.page.reload(timeout=3000)
        self.check_second_outage()

    def test_repairing_a_script_rebuilds_a_missing_copy_without_an_upgrade(self):
        self.observe_offline_copy()
        self.load()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.remove_offline_copy()
        self.remove_cached_script()
        self.page.reload(timeout=3000)
        self.check_second_outage()

    def test_damaged_offline_copy_never_repopulates_an_empty_cache(self):
        self.observe_offline_copy()
        self.load()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.page.evaluate("""() => new Promise((resolve, reject) => {
            const open = indexedDB.open('pomodoro:' + location.href + ':offline', 1);
            open.onerror = () => reject(open.error);
            open.onsuccess = () => {
                const db = open.result;
                const tx = db.transaction('shell', 'readwrite');
                const store = tx.objectStore('shell');
                const read = store.get('active');
                read.onsuccess = () => {
                    new Uint8Array(read.result.files[0].bytes)[0] ^= 1;
                    store.put(read.result, 'active');
                };
                tx.oncomplete = () => resolve();
                tx.onabort = () => reject(tx.error);
                db.close();
            };
        })""")
        self.empty_named_cache()
        self.site.disconnected = True
        self.page.reload()
        expect(self.page.get_by_role("heading")).to_have_text("请联网重试")
        self.assertFalse(self.page.evaluate("caches.match('index.html').then(r => !!r)"))
        self.site.disconnected = False
        self.page.get_by_role("link", name="重新加载").click()
        expect(self.page.get_by_role("timer")).to_have_text("01:00")
        self.check_second_outage()

    def test_unresponsive_offline_database_does_not_block_install_or_retry(self):
        worker = "/pomodoro/sw.js"
        self.site.files[worker] = b"indexedDB.open = () => ({});\n" + self.site.files[worker]
        self.load()
        self.check_offline_status(True)
        self.empty_named_cache()
        self.stop_site()
        self.page.reload(timeout=3000)
        expect(self.page.get_by_role("link", name="重新加载")).to_be_visible()

    def test_slow_database_open_can_finish_after_activation(self):
        self.check_late_database_open(reload_first=False)

    def test_late_activation_does_not_rewrite_a_copy_saved_on_reload(self):
        self.check_late_database_open(reload_first=True)

    def check_late_database_open(self, reload_first):
        self.observe_offline_copy()
        worker = "/pomodoro/sw.js"
        self.site.files[worker] = b"""
            const open = indexedDB.open.bind(indexedDB);
            const put = IDBObjectStore.prototype.put;
            let writes = 0;
            IDBObjectStore.prototype.put = function(...args) {
                if (this.name === 'shell') writes++;
                return put.apply(this, args);
            };
            let release;
            const held = new Promise(resolve => { release = resolve; });
            const stored = new Promise(resolve => {
                indexedDB.open = (...args) => {
                    indexedDB.open = open;
                    const request = open(...args);
                    request.addEventListener('success', () => {
                        const finish = request.onsuccess;
                        request.onsuccess = null;
                        held.then(() => { finish.call(request); resolve(); });
                    });
                    return request;
                };
            });
            self.addEventListener('message', event => {
                if (event.data !== 'release') return;
                release();
                event.waitUntil(stored.then(() => event.ports[0].postMessage(writes)));
            });
        """ + self.site.files[worker]
        self.load()
        if reload_first:
            self.page.reload(timeout=3000)
            self.wait_for_async_check(self.page, self.copy_ready)
        self.page.evaluate("""() => {
            const channel = new MessageChannel();
            channel.port1.onmessage = event => {
                window.writes = event.data;
                window.released = true;
            };
            navigator.serviceWorker.controller.postMessage('release', [channel.port2]);
        }""")
        self.page.wait_for_function("window.released")
        self.assertEqual(self.page.evaluate("window.writes"), 1)
        self.empty_named_cache()
        self.site.disconnected = True
        self.page.reload()
        expect(self.page.get_by_role("timer")).to_have_text("25:00")

    def remove_cached_script(self):
        script = self.page.evaluate("""async () => {
            const name = (await caches.keys()).find(s => s.startsWith('pomodoro:' + location.href));
            const cache = await caches.open(name);
            const src = document.querySelector('script[src]').src;
            return await cache.delete(src) ? new URL(src).pathname : null;
        }""")
        self.assertIsNotNone(script)
        return script

    def evict_entry(self):
        name = self.page.evaluate("""async () => {
            const name = (await caches.keys()).find(s => s.startsWith('pomodoro:' + location.href));
            const cache = await caches.open(name);
            return await cache.delete('index.html') ? name : null;
        }""")
        self.assertIsNotNone(name)
        return name

    def start_second_round(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.page.clock.install(time=start)
        self.page.clock.pause_at(start + timedelta(seconds=1))
        self.load()
        self.page.get_by_role("button", name="开始", exact=True).click()
        self.page.clock.fast_forward(25 * 60_000)
        self.page.get_by_role("button", name="重来").click()
        expect(self.page.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()

    def block_request(self, path, prefix_size=0):
        self.site.gate = Event()
        self.addCleanup(self.site.gate.set)
        self.site.prefix_size = prefix_size
        self.site.blocked_path = path

    def test_truncated_cached_entry_offline_can_retry_without_losing_a_pause(self):
        self.check_damaged_response("index.html", offline=True)

    def test_same_length_script_corruption_is_repaired_while_online(self):
        self.check_damaged_response(".js")

    def test_empty_cached_stylesheet_is_repaired_while_online(self):
        self.check_damaged_response(".css")

    def check_damaged_response(self, suffix, offline=False):
        self.start_second_round()
        self.page.clock.fast_forward(1000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.page.evaluate("""async suffix => {
            const name = (await caches.keys()).find(key => key.startsWith('pomodoro:' + location.href));
            const cache = await caches.open(name);
            const key = (await cache.keys()).find(item => item.url.endsWith(suffix));
            const response = await cache.match(key);
            let bytes = new Uint8Array(await response.arrayBuffer());
            if (suffix === '.js') bytes[0] ^= 1;
            else bytes = bytes.slice(0, suffix === '.css' ? 0 : 1024);
            await cache.put(key, new Response(bytes, {
                headers: { 'Content-Type': response.headers.get('Content-Type') }
            }));
        }""", suffix)
        self.check_offline_status(False)
        self.site.disconnected = offline
        self.page.reload()
        if offline:
            expect(self.page.get_by_role("heading")).to_have_text("请联网重试")
            self.site.disconnected = False
            self.page.get_by_role("link", name="重新加载").click()
        expect(self.page.get_by_role("timer")).to_have_text("24:59")
        self.check_offline_status(True)
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        expect(self.page.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_evicted_entry_never_waits_for_a_second_index_request(self):
        self.start_second_round()
        self.page.clock.fast_forward(1000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        cache = self.evict_entry()
        self.site.requests.clear()
        self.block_request("/pomodoro/index.html")
        other = self.context.new_page()
        other.goto(self.base, timeout=5000)
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        expect(other.get_by_role("timer")).to_have_text("24:59")
        expect(other.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
        self.wait_for_async_check(other, "async name => !!await caches.match('index.html', {cacheName: name})", cache)
        self.assertNotIn("/pomodoro/index.html", self.site.requests)
        self.stop_site()
        other.reload()
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_offline_refresh_during_entry_write_keeps_the_recovered_timer(self):
        # Hold only the entry write until the next navigation is already in flight.
        worker = "/pomodoro/sw.js"
        self.site.files[worker] = b"""
            let release;
            const write = Cache.prototype.put;
            Cache.prototype.put = async function(key, response) {
                if (key === absolute('index.html')) await new Promise(resolve => { release = resolve; });
                return write.call(this, key, response);
            };
            self.addEventListener('fetch', event => {
                if (event.request.mode === 'navigate' && release) setTimeout(release, 300);
            });
        """ + self.site.files[worker]
        self.start_second_round()
        self.page.clock.fast_forward(1000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.evict_entry()
        other = self.context.new_page()
        other.goto(self.base, timeout=5000)
        expect(other.get_by_role("timer")).to_have_text("24:59")
        self.assertFalse(other.evaluate("caches.match('index.html').then(r => !!r)"))
        self.stop_site()
        other.reload(timeout=5000)
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        expect(other.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_stalled_home_after_entry_loss_can_retry(self):
        self.load()
        self.page.get_by_role("button", name="开始", exact=True).click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.evict_entry()
        self.block_request("/pomodoro/")
        other = self.context.new_page()
        other.goto(self.base, timeout=12_000)
        expect(other.get_by_role("link", name="重新加载")).to_be_visible()
        self.site.blocked_path = None
        self.site.gate.set()
        other.get_by_role("link", name="重新加载").click()
        expect(other.get_by_role("status")).to_have_text("专注中")
        self.wait_for_async_check(other, "caches.match('index.html').then(r => !!r && r.ok)", timeout=30)
        self.stop_site()
        other.reload()
        expect(other.get_by_role("status")).to_have_text("专注中")
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def check_home_retry(self, *, stall_after=0, body=None, status=None):
        self.start_second_round()
        self.page.clock.fast_forward(1000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        cache = self.evict_entry()
        index = "/pomodoro/index.html"
        original = self.site.files[index]
        if stall_after:
            self.block_request("/pomodoro/", prefix_size=stall_after)
        self.site.home_failure = status
        if body is not None:
            self.site.files[index] = body

        other = self.context.new_page()
        other.goto(self.base, timeout=12_000)
        retry = other.get_by_role("link", name="重新加载")
        expect(retry).to_be_visible()
        self.assertFalse(other.evaluate(
            "async name => !!await caches.match('index.html', {cacheName: name})", cache))
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

        if stall_after:
            self.site.blocked_path = None
            self.site.gate.set()
        self.site.home_failure = None
        self.site.files[index] = original
        retry.click()
        expect(other.get_by_role("timer")).to_have_text("24:59")
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        expect(other.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
        self.wait_for_async_check(other, "async name => !!await caches.match('index.html', {cacheName: name})", cache)
        self.stop_site()
        other.reload()
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_stall_after_partial_head_offers_retry(self):
        self.check_home_retry(stall_after=1024)

    def test_truncated_entry_with_matching_content_length_offers_retry(self):
        self.check_home_retry(body=self.site.files["/pomodoro/index.html"][:1024])

    def test_whitespace_entry_offers_retry(self):
        self.check_home_retry(body=b" \n\t ")

    def test_empty_document_with_a_title_offers_retry(self):
        self.check_home_retry(body=b"<!DOCTYPE html><html><head><title>Loading</title></head><body> \n</body></html>")

    def test_empty_app_container_without_a_script_offers_retry(self):
        self.check_home_retry(body=(
            b'<!doctype html><html><head><meta charset="utf-8"></head><body>'
            b'<!-- <script src="app.js"></script> --><div id="root"></div>'
            b'<noscript>Enable JavaScript</noscript></body></html>'))

    def test_empty_shell_with_content_type_offers_retry(self):
        self.check_home_retry(body=(
            b'<html><head><meta http-equiv="Content-Type" content="text/html; charset=utf-8">'
            b'</head><body><div id="root"></div></body></html>'))

    def test_empty_shell_with_compatibility_mode_offers_retry(self):
        self.check_home_retry(body=(
            b"<html><head><meta content='IE=edge' HTTP-EQUIV = 'X-UA-Compatible'>"
            b"</head><body><div id='root'></div></body></html>"))

    def test_passive_declarations_do_not_hide_a_real_redirect(self):
        self.load()
        self.evict_entry()
        self.site.files["/pomodoro/next.html"] = b"<html><body>Updated</body></html>"
        self.site.files["/pomodoro/index.html"] = (
            b'<html><head><meta http-equiv=Content-Type content="text/html; charset=utf-8">'
            b'<meta content="0;url=./next.html" http-equiv="refresh">'
            b'<meta http-equiv="X-UA-Compatible" content="IE=edge"></head><body></body></html>')
        self.page.reload()
        expect(self.page).to_have_url(self.base + "next.html")
        expect(self.page.locator("body")).to_have_text("Updated")

    def test_empty_body_can_still_start_a_new_version_from_the_head(self):
        self.load()
        self.evict_entry()
        self.site.files["/pomodoro/index.html"] = (
            b'<html><head><script>onload = () => document.body.textContent = "Updated"</script></head>'
            b'<body></body></html>')
        self.page.reload()
        expect(self.page.locator("body")).to_have_text("Updated")

    def test_empty_not_found_entry_offers_retry(self):
        self.check_home_retry(status=404)

    def test_empty_home_failure_after_script_loss_offers_retry_and_keeps_progress(self):
        self.start_second_round()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.remove_cached_script()
        for status in (503, 502, 200):
            self.site.home_failure = status
            self.page.reload()
            expect(self.page.get_by_role("heading", name="服务暂时不可用")).to_be_visible()
            expect(self.page.get_by_role("link", name="重新加载")).to_be_visible()
            self.page.clock.fast_forward(5000)
            self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
            self.assertTrue(self.page.evaluate("caches.match('index.html').then(r => !!r && r.ok)"))
        self.site.home_failure = None
        self.page.get_by_role("link", name="重新加载").click()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        expect(self.page.get_by_role("timer")).to_have_text("24:45")
        self.check_offline_status(True)
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.page.clock.fast_forward(25 * 60_000 - 15_000)
        expect(self.page.get_by_role("status")).to_have_text("专注已完成")
        self.page.reload()
        expect(self.page.get_by_text("今日专注 2 轮 · 50 分钟", exact=True)).to_be_visible()

    def test_evicted_entry_does_not_mix_new_html_into_old_cache(self):
        self.load()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        old = self.evict_entry()
        self.publish_next_build()
        self.page.reload()
        expect(self.page.locator("#next-build")).to_have_text("Updated")
        self.page.evaluate("navigator.serviceWorker.ready.then(r => r.update()).then(() => true)")
        self.wait_for_async_check(self.page, "navigator.serviceWorker.ready.then(r => !!r.waiting)")
        self.assertFalse(self.page.evaluate(
            "async name => !!await caches.match('index.html', {cacheName: name})", old))
        self.page.locator("summary").click()
        expect(self.page.get_by_text("离线缓存尚未就绪", exact=False)).to_be_visible()
        expect(self.page.get_by_text("新版已下载", exact=False)).to_be_visible()
        self.check_offline_upgrade()

    def test_script_outage_after_eviction_preserves_running_timer_and_retries(self):
        self.load()
        self.page.get_by_role("button", name="开始", exact=True).click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        for failure in ("404", "html"):
            script = self.remove_cached_script()
            original = self.site.files.pop(script)
            if failure == "html":
                self.site.html_fallback = script
            self.site.requests.clear()
            self.page.reload(wait_until="networkidle")
            expect(self.page.get_by_role("heading", name="番茄钟加载失败")).to_be_visible()
            self.assertEqual(self.site.requests.count(script), 1)
            self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
            self.site.html_fallback = None
            self.site.files[script] = original
            self.page.get_by_role("link", name="重新加载").click()
            expect(self.page.get_by_role("status")).to_have_text("专注中")
            self.check_offline_status(True)
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_stalled_first_kilobyte_supports_keyboard_retry_before_disconnect(self):
        self.block_request("/pomodoro/", prefix_size=1024)
        self.page.goto(self.base, wait_until="commit")
        retry = self.page.get_by_role("link", name="重新加载")
        expect(retry).to_be_visible(timeout=10_000)
        self.assertEqual(self.page.evaluate("document.readyState"), "loading")
        self.site.blocked_path = None
        retry.press("Enter")
        expect(self.page.get_by_role("timer")).to_have_text("25:00")
        self.site.gate.set()
        # Like load(), verify that this first installation controls the page
        # before opening the panel. An already offered download stays visible.
        self.page.wait_for_function("!!navigator.serviceWorker.controller")
        self.assertEqual(self.page.evaluate("navigator.serviceWorker.controller.scriptURL"), self.base + "sw.js")
        self.check_offline_status(True)
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("timer")).to_have_text("25:00")
        expect(retry).to_have_count(0)

    def test_partial_first_visit_can_retry_even_if_the_script_is_missing(self):
        key = "/pomodoro/index.html"
        original = self.site.files[key]
        script = next(name for name in self.site.files if name.endswith(".js") and "/assets/" in name)
        bundle = self.site.files.pop(script)
        for size in (1024, original.index(b'<main id="load-error"')):
            with self.subTest(size=size):
                self.site.files[key] = original[:size]
                self.page.goto(self.base)
                expect(self.page.get_by_role("link", name="重新加载")).to_be_visible()
                self.assertIsNone(self.page.evaluate("localStorage.getItem('pomodoro:v1')"))
        self.site.files[key] = original
        self.site.files[script] = bundle
        self.page.get_by_role("link", name="重新加载").press("Enter")
        expect(self.page.get_by_role("timer")).to_have_text("25:00")

    def test_missing_module_tag_on_first_visit_offers_retry(self):
        key = "/pomodoro/index.html"
        original = self.site.files[key]
        self.site.files[key], removed = re.subn(rb'<script[^>]+src="[^"]+"[^>]*>\s*</script>', b"", original)
        self.assertEqual(removed, 1)
        self.page.goto(self.base)
        expect(self.page.get_by_role("heading", name="番茄钟加载失败")).to_be_visible()
        self.assertIsNone(self.page.evaluate("localStorage.getItem('pomodoro:v1')"))
        self.site.files[key] = original
        self.page.get_by_role("link", name="重新加载").click()
        expect(self.page.get_by_role("timer")).to_have_text("25:00")

    def test_script_outage_on_first_visit_can_retry_without_a_worker(self):
        script = next(name for name in self.site.files if "/assets/" in name and name.endswith(".js"))
        original = self.site.files.pop(script)
        self.page.goto(self.base)
        expect(self.page.get_by_role("heading", name="番茄钟加载失败")).to_be_visible()
        self.site.html_fallback = script
        self.page.get_by_role("link", name="重新加载").click()
        expect(self.page.get_by_role("heading", name="番茄钟加载失败")).to_be_visible()
        self.site.html_fallback = None
        self.site.files[script] = self.site.files["/pomodoro/index.html"]
        self.page.reload()
        expect(self.page.get_by_role("heading", name="番茄钟加载失败")).to_be_visible()
        self.assertIsNone(self.page.evaluate("localStorage.getItem('pomodoro:v1')"))
        self.site.files[script] = original
        self.page.get_by_role("link", name="重新加载").click()
        expect(self.page.get_by_role("timer")).to_have_text("25:00")

    def test_first_visit_rejects_empty_or_wrong_script_with_success_status(self):
        script = next(name for name in self.site.files if "/assets/" in name and name.endswith(".js"))
        original = self.site.files[script]
        for wrong in (b"", b"window.wrongBuild = true"):
            self.site.files[script] = wrong
            self.page.goto(self.base)
            expect(self.page.get_by_role("heading", name="番茄钟加载失败")).to_be_visible()
            expect(self.page.get_by_role("link", name="重新加载")).to_be_visible()
            self.assertFalse(self.page.evaluate("!!window.wrongBuild"))
            self.assertIsNone(self.page.evaluate("localStorage.getItem('pomodoro:v1')"))
        self.site.files[script] = original
        self.page.get_by_role("link", name="重新加载").click()
        expect(self.page.get_by_role("timer")).to_have_text("25:00")
        self.page.wait_for_function("!!navigator.serviceWorker.controller")
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("timer")).to_have_text("25:00")

    def test_stalled_script_offers_retry_and_can_still_resume_without_a_reload(self):
        self.page.add_init_script("Object.defineProperty(navigator, 'serviceWorker', {value: undefined})")
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.page.clock.install(time=start)
        self.page.clock.pause_at(start + timedelta(seconds=1))
        self.page.goto(self.base)
        self.page.get_by_role("button", name="开始", exact=True).click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        pending = []
        self.page.route("**/assets/*.js", lambda route: pending.append(route))
        with self.page.expect_request("**/assets/*.js"):
            self.page.reload(wait_until="commit")
        self.page.locator("#load-error").wait_for(state="attached")
        expect(self.page.get_by_role("link", name="重新加载")).to_have_count(0)
        self.page.clock.fast_forward(10_000)
        expect(self.page.get_by_role("link", name="重新加载")).to_be_visible()
        expect(self.page.get_by_text("仍在加载", exact=False)).to_be_visible()
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.assertEqual(len(pending), 1)
        pending[0].continue_()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        expect(self.page.get_by_role("timer")).to_have_text("24:50")
        expect(self.page.get_by_role("link", name="重新加载")).to_have_count(0)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def publish_next_build(self, script=None):
        files = self.site.files
        index = "/pomodoro/index.html"
        worker = "/pomodoro/sw.js"
        header, body = files[worker].split(b"\n", 1)
        if script:
            renamed = "/pomodoro/assets/next-entry.js"
            files[renamed] = files.pop(script)
            old, new = (path.removeprefix("/pomodoro/").encode() for path in (script, renamed))
            files[index] = files[index].replace(old, new)
            header = header.replace(old, new)
        files[index] = files[index].replace(b'</body>', b'<div id="next-build">Updated</div></body>')
        digest = base64.b64encode(hashlib.sha256(files[index]).digest())
        files[worker] = (header + b'\nbuild.version="next";\n'
                         b'build.integrity["index.html"]="sha256-' + digest + b'";\n' + body)

    def test_new_entry_can_upgrade_when_old_script_is_gone(self):
        self.load()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        obsolete = self.remove_cached_script()
        self.publish_next_build(obsolete)
        self.site.requests.clear()
        self.page.reload()
        expect(self.page.locator("#next-build")).to_have_text("Updated")
        expect(self.page.get_by_role("timer")).to_have_text("01:00")
        self.assertNotIn(obsolete, self.site.requests)
        self.page.evaluate("navigator.serviceWorker.ready.then(r => r.update()).then(() => true)")
        self.wait_for_async_check(self.page, "navigator.serviceWorker.ready.then(r => !!r.waiting)")
        self.check_offline_upgrade()

    def check_rejected_upgrade(self):
        path = "/pomodoro/sw.js"
        manifest, body = self.site.files[path].split(b"\n", 1)
        self.site.files[path] = manifest + b'\nbuild.version="bad";\n' + body
        self.page.evaluate("""async () => {
            const registration = await navigator.serviceWorker.ready;
            registration.addEventListener('updatefound', () => {
                const pending = registration.installing;
                pending.addEventListener('statechange', () => { window.upgrade = pending.state; });
            });
            await registration.update();
        }""")
        self.page.wait_for_function("['installed', 'redundant'].includes(window.upgrade)")
        self.assertEqual(self.page.evaluate("window.upgrade"), "redundant")
        self.page.locator("summary").click()
        expect(self.page.get_by_text("离线缓存已就绪", exact=False)).to_be_visible()
        expect(self.page.get_by_text("新版已下载", exact=False)).to_have_count(0)
        self.stop_site()
        self.page.reload()
        expect(self.page.get_by_role("timer")).to_have_text("25:00")

    def test_wrong_stylesheet_type_cannot_replace_a_working_offline_build(self):
        self.load()
        style = next(path for path in self.site.files if path.endswith(".css"))
        self.site.content_types = {style: "text/plain"}
        self.check_rejected_upgrade()

    def test_incomplete_upgrade_keeps_previous_offline_build(self):
        self.load()
        del self.site.files[next(name for name in self.site.files if name.endswith(".css"))]
        self.check_rejected_upgrade()

    def test_html_fallback_for_script_cannot_replace_working_cache(self):
        self.load()
        script = next(name for name in self.site.files if "/assets/" in name and name.endswith(".js"))
        self.site.files[script] = self.site.files["/pomodoro/index.html"]
        self.check_rejected_upgrade()

    def test_first_navigation_finishes_a_missed_upgrade_before_an_offline_restart(self):
        self.check_upgrade_copy()

    def test_missed_upgrade_can_create_the_first_offline_copy(self):
        self.check_upgrade_copy(remove_copy=True)

    def test_missed_upgrade_can_display_the_same_style_while_repairing_a_damaged_copy(self):
        self.check_upgrade_copy(damage="active_style")

    def test_upgrade_damaged_while_waiting_keeps_previous_copy_until_repaired(self):
        self.check_upgrade_copy(damage="waiting_style")

    def test_repaired_upgrade_script_survives_cache_loss_during_a_second_outage(self):
        self.check_upgrade_copy(damage="waiting_script")

    def check_upgrade_copy(self, remove_copy=False, damage=None):
        self.start_second_round()
        self.page.clock.fast_forward(1000)
        self.page.get_by_role("button", name="暂停").click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        if remove_copy:
            self.remove_offline_copy()
        self.publish_next_build()
        if damage in (None, "active_style"):
            worker = "/pomodoro/sw.js"
            # A long-waiting Firefox worker can take control without running
            # the application's activation handler. Keep both real caches.
            self.site.files[worker] = (b"self.addEventListener('activate', e => e.stopImmediatePropagation());\n"
                                       + self.site.files[worker])
        self.page.evaluate("navigator.serviceWorker.ready.then(r => r.update()).then(() => true)")
        observer = self.context.new_page()
        observer.goto(self.origin + "/other/")
        self.wait_for_async_check(observer, """async () => {
            const reg = await navigator.serviceWorker.getRegistration('/pomodoro/');
            return reg?.waiting?.state === 'installed';
        }""")

        def damage_style():
            self.site.slow_style = observer.evaluate("""async () => {
                const cache = await caches.open((await caches.keys()).find(k => k.endsWith(':next')));
                const css = (await cache.keys()).find(key => key.url.endsWith('.css'));
                await cache.put(css, new Response('damaged', {headers: {'Content-Type': 'text/css'}}));
                return new URL(css.url).pathname;
            }""")
            self.site.style_requested = Event()
            self.site.style_ready = Event()
            self.addCleanup(self.site.style_ready.set)

        if damage == "waiting_style":
            damage_style()
        if damage == "waiting_script":
            self.assertTrue(observer.evaluate("""async () => {
                const cache = await caches.open((await caches.keys()).find(k => k.endsWith(':next')));
                return cache.delete((await cache.keys()).find(key => key.url.endsWith('.js')));
            }"""))
            self.site.home_failure = 503
        self.page.close()
        self.page = observer
        self.wait_for_async_check(observer, """async () => {
            const reg = await navigator.serviceWorker.getRegistration('/pomodoro/');
            return !reg.waiting && reg.active?.state === 'activated';
        }""", timeout=30)
        self.assertEqual(observer.evaluate("caches.keys().then(keys => keys.length)"), 2)
        if damage == "active_style":
            damage_style()
        if not damage:
            self.stop_site()
        observer.goto(self.base, timeout=3000)
        if damage == "waiting_script":
            expect(observer.get_by_role("heading", name="服务暂时不可用")).to_be_visible()
            self.assertEqual(observer.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
            self.site.home_failure = None
            observer.get_by_role("link", name="重新加载").click()
        expect(observer.locator("#next-build")).to_have_text("Updated")
        expect(observer.get_by_role("timer")).to_have_text("24:59")
        if damage in ("active_style", "waiting_style"):
            self.assertTrue(self.site.style_requested.wait(timeout=5))
            expect(observer.locator("main")).to_have_css("display", "flex")
            self.check_offline_status(False)
            self.assertEqual(observer.evaluate("caches.keys().then(keys => keys.length)"), 2)
            self.assertEqual(observer.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
            self.site.style_ready.set()
            self.wait_for_async_check(observer, """async () => {
                const cache = await caches.open((await caches.keys()).find(k => k.endsWith(':next')));
                const css = await cache.match(document.querySelector('link[rel=stylesheet]').href);
                return (await css.text()) !== 'damaged';
            }""")
            self.check_offline_status(True)
            self.stop_site()
        self.wait_for_async_check(observer, """async () => {
            const keys = await caches.keys();
            return keys.length === 1 && keys[0].endsWith(':next');
        }""")
        self.empty_named_cache()
        if damage == "waiting_script":
            self.site.home_failure = 503
        observer.reload(timeout=3000)
        expect(observer.locator("#next-build")).to_have_text("Updated")
        expect(observer.get_by_role("timer")).to_have_text("24:59")
        expect(observer.get_by_text("今日专注 1 轮 · 25 分钟", exact=True)).to_be_visible()
        self.assertEqual(observer.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_successful_upgrade_waits_for_old_tab_and_retains_settings(self):
        self.load()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.publish_next_build()
        self.page.evaluate("navigator.serviceWorker.ready.then(r => r.update()).then(() => true)")
        self.wait_for_async_check(self.page, "navigator.serviceWorker.ready.then(r => !!r.waiting)")
        expect(self.page.locator("#next-build")).to_have_count(0)
        self.check_offline_upgrade()

    def test_update_hint_waits_for_install_and_survives_reload_with_another_tab(self):
        self.load()
        self.page.get_by_role("button", name="开始", exact=True).click()
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        other = self.context.new_page()
        other.goto(self.base)
        expect(other.get_by_role("status")).to_have_text("专注中")
        self.page.locator("summary").click()
        expect(self.page.get_by_text("离线缓存已就绪", exact=False)).to_be_visible()
        hint = self.page.get_by_text("新版已下载", exact=False)
        expect(hint).to_have_count(0)

        self.site.style_requested = Event()
        self.site.style_ready = Event()
        self.addCleanup(self.site.style_ready.set)
        self.site.slow_style = next(name for name in self.site.files if name.endswith(".css"))
        self.publish_next_build()
        # Firefox can resolve update() only after installation finishes.
        # Hold the stylesheet until we actually observe the installing state.
        self.page.evaluate("""navigator.serviceWorker.ready.then(r => {
            window.updating = r.update().then(() => true);
        })""")
        self.assertTrue(self.site.style_requested.wait(timeout=5))
        self.wait_for_async_check(self.page, """navigator.serviceWorker.ready.then(
            r => r.installing?.state === 'installing' && !r.waiting)""")
        expect(hint).to_have_count(0)
        self.site.style_ready.set()
        self.assertTrue(self.page.evaluate("window.updating"))
        self.wait_for_async_check(self.page, "navigator.serviceWorker.ready.then(r => !!r.waiting)")
        expect(hint).to_be_visible()
        self.page.reload()
        self.page.locator("summary").click()
        expect(hint).to_contain_text("关闭所有番茄钟")
        expect(self.page.locator("#next-build")).to_have_count(0)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_registration_lookup_failure_does_not_hide_cache_status(self):
        self.load()
        errors = []
        self.page.on("pageerror", lambda error: errors.append(str(error)))
        self.page.evaluate("""() => {
            navigator.serviceWorker.getRegistration = async () => {
                throw new DOMException('blocked', 'SecurityError');
            };
        }""")
        self.check_offline_status(True)
        self.assertEqual(errors, [])

    def check_offline_upgrade(self):
        observer = self.context.new_page()
        observer.goto(self.origin + "/other/")
        self.assertFalse(observer.evaluate("!!navigator.serviceWorker.controller"))
        # Observe the waiting registration before closing its last client.
        # WebKit can retain an "activating" snapshot if first queried mid-switch.
        self.wait_for_async_check(observer, """async () => {
            const reg = await navigator.serviceWorker.getRegistration('/pomodoro/');
            return reg?.active?.state === 'activated' && reg.waiting?.state === 'installed';
        }""")
        self.page.close()
        self.wait_for_async_check(observer, """async () => {
            const keys = (await caches.keys()).filter(s => s.startsWith('pomodoro:' + location.origin + '/pomodoro/:'));
            const reg = await navigator.serviceWorker.getRegistration('/pomodoro/');
            return keys.length === 1 && keys[0].endsWith(':next') &&
                reg?.active?.state === 'activated' && !reg.installing && !reg.waiting;
        }""", timeout=30)
        self.stop_site()
        observer.goto(self.base)
        expect(observer.locator("#next-build")).to_have_text("Updated")
        expect(observer.get_by_role("timer")).to_have_text("01:00")


if __name__ == "__main__":
    unittest.main()
