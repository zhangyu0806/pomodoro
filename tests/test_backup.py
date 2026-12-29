"""Only synthetic browser data is used for file import/export tests."""

from datetime import datetime, timezone
import json
import unittest

from playwright.sync_api import expect

from test_timer import BASE, BrowserTest


class BackupTest(BrowserTest):
    def open_backup(self):
        self.page.get_by_text("本地备份与恢复", exact=True).click()

    def download(self):
        with self.page.expect_download() as info:
            self.click("导出备份")
        self.assertTrue(info.value.suggested_filename.endswith(".json"))
        return info.value.path().read_bytes()

    def select(self, raw):
        self.page.locator('input[type="file"]').set_input_files({
            "name": "timer.json", "mimeType": "application/json", "buffer": raw,
        })

    def miss_storage_events(self):
        self.page.add_init_script("""for (const name of ['storage', 'focus', 'visibilitychange', 'pageshow']) {
            window.addEventListener(name, e => e.stopImmediatePropagation(), true);
        }""")
        self.page.reload()
        other = self.page.context.new_page()
        other.goto(BASE)
        return other

    def test_held_reset_cannot_discard_an_imported_pause_with_the_same_remainder(self):
        self.check_replaced_progress(paused=True)

    def test_held_resume_checks_the_restored_history_after_missed_events(self):
        self.check_replaced_progress(paused=True, missed=True)

    def test_held_next_step_cannot_start_over_a_different_completed_backup(self):
        self.check_replaced_progress(paused=False)

    def check_replaced_progress(self, paused, missed=False):
        self.click("开始")
        self.clock.fast_forward(60_000)
        if paused:
            self.click("重来")
            self.clock.fast_forward(12_000)
            self.click("暂停")
        self.open_backup()
        raw = self.download()
        # Portable backups intentionally omit the original run ID.
        self.select(raw)
        self.click("确认恢复")
        if missed:
            other = self.miss_storage_events()
        else:
            other = self.page.context.new_page()
            other.goto(BASE)
        incoming = json.loads(raw)
        timer = incoming["session"]["timer"]
        if missed:
            timer["daily"]["minutes"] = 25
        else:
            timer["durationMs"] = 120_000
        other.locator("summary").click()
        other.locator('input[type="file"]').set_input_files({
            "name": "other.json", "mimeType": "application/json", "buffer": json.dumps(incoming).encode(),
        })
        confirm = other.get_by_role("button", name="确认恢复")
        expect(confirm).to_be_visible()
        self.page.bring_to_front()
        action = "开始短休" if not paused else "继续" if missed else "重置"
        button = self.page.get_by_role("button", name=action, exact=True)
        button.focus()
        self.page.keyboard.down("Space")
        confirm.evaluate("el => el.click()")
        expect(other.get_by_text("已恢复时长", exact=False)).to_be_visible()
        if missed:
            self.check_today(1, 1)
        else:
            expect(self.page.get_by_role("slider", name="专注时长")).to_have_attribute(
                "aria-describedby", "next-duration")
        self.page.keyboard.up("Space")
        self.assertEqual(json.loads(self.page.evaluate("localStorage.getItem('pomodoro:v1')")), incoming["session"])
        self.check("00:48" if paused else "00:00", 1)
        self.check_today(1, 25 if missed else 1)
        self.click("继续" if paused else "开始短休")
        expect(self.page.get_by_role("status")).to_have_text("专注中" if paused else "短休中")

    def test_opening_history_and_backup_rechecks_missed_local_changes(self):
        other = self.miss_storage_events()
        other.get_by_role("button", name="开始", exact=True).click()
        other.get_by_role("button", name="切到暗色").click()
        self.clock.fast_forward(60_000)
        self.check("01:00", 0)
        self.click("近 7 天")
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 1 轮 · 1 分钟")
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")
        other.get_by_role("button", name="开始短休").click()
        self.clock.fast_forward(12_500)
        other.get_by_role("button", name="暂停").click()
        saved = other.evaluate("localStorage.getItem('pomodoro:v1')")
        self.open_backup()
        expect(self.page.get_by_role("status")).to_have_text("短休已暂停")
        self.check("04:48", 1)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_file_and_paste_compare_the_latest_save_but_keep_preview_conflict_checks(self):
        other = self.miss_storage_events()
        self.open_backup()
        raw = self.download()
        other.get_by_role("button", name="开始", exact=True).click()
        self.clock.fast_forward(60_000)
        self.select(raw)
        expect(self.page.get_by_text("轮数或时长将减少", exact=False)).to_be_visible()
        self.check_today(1, 1)
        other.get_by_role("slider", name="专注时长").press("ArrowRight")
        self.click("确认恢复")
        expect(self.page.get_by_text("未恢复备份", exact=False)).to_be_visible()
        other.get_by_role("button", name="重来").click()
        self.clock.fast_forward(120_000)
        self.click("粘贴备份")
        self.page.get_by_role("textbox", name="粘贴备份内容").fill(raw.decode())
        self.click("预览备份")
        expect(self.page.get_by_text("当前累计 2 轮", exact=False)).to_be_visible()
        self.click("确认恢复")
        self.check("01:00", 0)
        self.click("撤销恢复")
        self.check_today(2, 3)
        self.check("00:00", 2)

    def test_first_duration_edit_does_not_swallow_the_next_backup_click(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        self.click("恢复默认时长")
        field.fill("33")
        # Clicking the summary commits the draft on blur, before pointerup.
        self.open_backup()
        expect(self.page.get_by_role("button", name="导出备份")).to_be_visible()
        self.check("33:00", 0)
        self.click("恢复默认时长")
        self.click("开始")
        self.clock.fast_forward(1_250)
        field.fill("39")
        session = json.loads(self.download())["session"]
        self.assertEqual(session["durations"]["focus"], 39)
        self.assertEqual(session["timer"]["remainingMs"], 25 * 60_000 - 1_250)
        expect(self.page.get_by_text("下轮专注 39 分钟")).to_be_visible()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        with self.page.expect_file_chooser():
            field.fill("25")
            self.click("选择备份")
        self.check("24:59", 0)

    def test_minute_edit_can_open_and_export_as_storage_availability_changes(self):
        # A tall window cannot scroll to compensate when the warning appears.
        self.page.set_viewport_size({"width": 1200, "height": 1600})
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.page.evaluate("""() => {
            const write = Storage.prototype.setItem;
            window.full = true;
            Storage.prototype.setItem = function(key, value) {
                if (window.full && key === 'pomodoro:v1') throw new DOMException('full', 'QuotaExceededError');
                return write.call(this, key, value);
            };
        }""")
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        field.fill("33")
        self.open_backup()
        expect(self.page.get_by_role("note")).to_be_visible()
        expect(self.page.get_by_role("button", name="导出备份")).to_be_visible()
        self.page.evaluate("window.full = false")
        field.fill("34")
        session = json.loads(self.download())["session"]
        expect(self.page.get_by_role("note")).to_have_count(0)
        self.assertEqual(session["durations"]["focus"], 34)
        self.assertEqual(session["timer"]["remainingMs"], 47_211)
        self.check("00:48", 0)

    def test_large_text_edits_keep_backup_controls_under_the_pointer(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.page.evaluate("document.documentElement.style.fontSize = '32px'")
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        self.click("恢复默认时长")
        self.click("开始")
        self.clock.fast_forward(1_250)
        field.fill("39")
        self.open_backup()
        expect(self.page.get_by_role("button", name="导出备份")).to_be_visible()
        for minutes in (25, 39):
            # Committing the field on blur removes or adds two lines above the button.
            field.fill(str(minutes))
            session = json.loads(self.download())["session"]
            self.assertEqual(session["durations"]["focus"], minutes)
            self.assertEqual(session["timer"]["remainingMs"], 25 * 60_000 - 1_250)
        with self.page.expect_file_chooser():
            field.fill("25")
            self.click("选择备份")
        self.check("24:59", 0)

    def test_large_text_can_open_backup_at_viewport_edge_while_editing(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.page.evaluate("document.documentElement.style.fontSize = '32px'")
        self.click("恢复默认时长")
        self.click("开始")
        self.clock.fast_forward(1_250)
        self.page.get_by_role("spinbutton", name="专注分钟数").fill("39")
        # The text can be visible while the bottom of the summary is clipped.
        # Press at that position without letting the driver center it first.
        x, y = self.page.get_by_text("本地备份与恢复", exact=True).evaluate("""node => {
            const rect = node.getBoundingClientRect();
            window.scrollBy(0, rect.top + rect.height / 2 - (innerHeight - 21));
            const pos = node.getBoundingClientRect();
            return [pos.left + pos.width / 2, pos.top + pos.height / 2];
        }""")
        self.assertTrue(self.page.evaluate("xy => !!document.elementFromPoint(...xy)?.closest('summary')", [x, y]))
        self.page.mouse.click(x, y)
        expect(self.page.get_by_role("button", name="导出备份")).to_be_visible()
        session = json.loads(self.download())["session"]
        self.assertEqual(session["durations"]["focus"], 39)
        self.assertEqual(session["timer"]["remainingMs"], 25 * 60_000 - 1_250)

    def test_export_sees_minutes_committed_by_blur_during_the_same_tap(self):
        self.open_backup()
        self.page.get_by_role("spinbutton", name="专注分钟数").fill("40")
        export = self.page.get_by_role("button", name="导出备份")
        # A touch browser can deliver blur and click within one event loop turn.
        with self.page.expect_download() as info:
            export.evaluate("button => { button.focus(); button.click(); }")
        session = json.loads(info.value.path().read_bytes())["session"]
        self.assertEqual(session["durations"]["focus"], 40)
        self.assertEqual(session["timer"]["remainingMs"], 40 * 60_000)
        self.check("40:00", 0)

    def test_restore_and_undo_do_not_replay_an_old_completion(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.check("00:00", 1)
        self.open_backup()
        raw = self.download()
        self.assertNotIn("completedRun", json.loads(raw)["session"])
        self.assertNotIn("completedRun", json.loads(raw)["session"]["timer"])
        self.click("重来")
        self.clock.fast_forward(12_789)
        other = self.page.context.new_page()
        other.goto(BASE)
        expect(other.get_by_role("status")).to_have_text("专注中")
        self.select(raw)
        self.click("确认恢复")
        for page in (self.page, other):
            expect(page.get_by_role("status")).to_have_text("专注已完成")
            self.assertNotIn("completedRun", page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1'))"))
            expect(page.locator('[aria-live=polite]').filter(has_text="专注已完成")).to_have_count(0)
        self.click("撤销恢复")
        for page in (self.page, other):
            expect(page.get_by_role("status")).to_have_text("专注已暂停")
            expect(page.get_by_role("timer")).to_have_text("00:48")
        self.assertEqual(json.loads(self.download())["session"]["timer"]["remainingMs"], 47_211)

    def test_portable_pause_and_history_without_unrelated_data(self):
        self.page.evaluate("localStorage.setItem('unrelated', 'exclude-this-field')")
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.check("00:00", 1)
        self.clock.fast_forward(86_400_000)
        self.click("重来")
        self.clock.fast_forward(12_750)
        self.page.get_by_role("slider", name="短休时长").press("ArrowRight")
        self.open_backup()
        raw = self.download()
        self.assertNotIn(b"exclude-this-field", raw)
        self.assertEqual(json.loads(raw)["session"]["timer"]["remainingMs"], 47250)
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.clock.fast_forward(47_250)
        self.check("00:00", 2)
        self.click("恢复默认时长")
        self.click("切到暗色")
        self.select(raw)
        expect(self.page.get_by_text("专注已暂停 · 00:48", exact=True)).to_be_visible()
        self.click("取消")
        self.check("00:00", 2)
        self.select(raw)
        self.click("确认恢复")
        self.check("00:48", 1)
        self.page.reload()
        self.check("00:48", 1)
        self.check_today(0, 0)
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("6")
        self.click("近 7 天")
        expect(self.page.get_by_role("table")).to_have_accessible_name("近 7 天共 1 轮 · 1 分钟")
        self.click("继续")
        self.clock.run_for(250)
        self.check("00:47", 1)
        self.clock.fast_forward(47_000)
        self.check_today(1, 1)
        self.check("00:00", 2)

    def test_text_backup_matches_the_download_and_requires_preview_and_confirmation(self):
        self.click("开始")
        self.clock.fast_forward(13_250)
        self.open_backup()
        raw = self.download()
        self.clock.fast_forward(5_000)
        self.click("下载未开始？查看备份内容")
        text = self.page.get_by_role("textbox", name="备份内容", exact=True)
        expect(text).to_be_editable(editable=False)
        self.assertEqual(text.input_value(), raw.decode())
        self.assertEqual(json.loads(text.input_value())["session"]["timer"]["remainingMs"], 46_750)
        self.check("00:42", 0)
        self.open_backup()
        self.open_backup()
        expect(text).to_have_count(0)
        self.click("重置")
        self.click("恢复默认时长")
        self.click("粘贴备份")
        paste = self.page.get_by_role("textbox", name="粘贴备份内容")
        expect(paste).to_be_focused()
        paste.fill(raw.decode())
        self.click("预览备份")
        expect(self.page.get_by_text("专注已暂停 · 00:47", exact=True)).to_be_visible()
        self.check("25:00", 0)
        self.click("确认恢复")
        self.check("00:47", 0)
        self.click("撤销恢复")
        self.check("25:00", 0)

    def test_exporting_before_preview_keeps_the_incoming_backup_separate(self):
        self.open_backup()
        incoming = self.download().decode()
        self.click("恢复默认时长")
        self.click("粘贴备份")
        draft = self.page.get_by_role("textbox", name="粘贴备份内容")
        draft.fill(incoming)
        outgoing = self.download().decode()
        self.assertEqual(json.loads(outgoing)["session"]["durations"]["focus"], 25)
        expect(draft).to_have_value(incoming)
        self.click("下载未开始？查看备份内容")
        text = self.page.get_by_role("textbox", name="备份内容", exact=True)
        expect(text).to_be_focused()
        expect(text).to_have_value(outgoing)
        expect(draft).not_to_be_visible()
        text.press("Escape")
        expect(text).to_have_count(0)
        expect(draft).to_be_focused()
        expect(draft).to_have_value(incoming)
        self.click("预览备份")
        self.check("25:00", 0)
        self.click("确认恢复")
        self.check("01:00", 0)
        self.click("撤销恢复")
        self.check("25:00", 0)
        self.click("粘贴备份")
        expect(draft).to_have_value("")

    def test_pasting_and_copying_reveal_the_focused_backup_text(self):
        self.page.set_viewport_size({"width": 375, "height": 667})
        self.open_backup()
        self.page.evaluate("() => { URL.createObjectURL = () => { throw new Error('denied'); }; }")
        for trigger, label in (("粘贴备份", "粘贴备份内容"), ("导出备份", "备份内容")):
            button = self.page.get_by_role("button", name=trigger, exact=True)
            button.evaluate("el => el.scrollIntoView({block: 'end'})")
            button.press("Enter")
            field = self.page.get_by_role("textbox", name=label, exact=True)
            expect(field).to_be_focused()
            expect(field).to_be_in_viewport(ratio=1)
            if trigger == "导出备份":
                self.assertTrue(field.evaluate("el => el.selectionStart === 0 && el.selectionEnd === el.value.length"))
            else:
                expect(self.page.get_by_role("button", name="预览备份")).to_be_in_viewport(ratio=1)
            field.press("Escape")
            expect(button).to_be_focused()
            expect(button).to_be_in_viewport(ratio=1)

    def test_silent_download_fallback_is_visible_without_moving_keyboard_focus(self):
        self.page.set_viewport_size({"width": 480, "height": 260})
        self.open_backup()
        self.page.evaluate("() => { HTMLAnchorElement.prototype.click = () => {}; }")
        button = self.page.get_by_role("button", name="导出备份", exact=True)
        button.evaluate("el => el.scrollIntoView({block: 'end'})")
        button.press("Space")
        expect(button).to_be_focused()
        expect(button).to_be_in_viewport(ratio=1)
        show = self.page.get_by_role("button", name="下载未开始？查看备份内容")
        expect(show).to_be_in_viewport(ratio=1)
        show.press("Enter")
        field = self.page.get_by_role("textbox", name="备份内容", exact=True)
        expect(field).to_be_in_viewport(ratio=1)
        expect(field).to_be_focused()
        self.assertEqual(json.loads(field.input_value())["session"]["timer"]["rounds"], 0)
        field.press("Escape")
        expect(button).to_be_focused()

    def test_blocked_download_offers_a_snapshot_without_clipboard_or_storage(self):
        self.click("开始")
        self.clock.fast_forward(10_500)
        self.page.evaluate("""() => {
            URL.createObjectURL = () => { throw new Error('download denied'); };
            Storage.prototype.getItem = () => { throw new Error('storage denied'); };
            Object.defineProperty(navigator, 'clipboard', {
                get() { throw new Error('unexpected clipboard access'); }
            });
        }""")
        self.click("暂停")
        self.open_backup()
        self.click("导出备份")
        text = self.page.get_by_role("textbox", name="备份内容", exact=True)
        expect(text).to_be_visible()
        self.assertEqual(json.loads(text.input_value())["session"]["timer"]["remainingMs"], 49_500)
        self.page.keyboard.press("Escape")
        expect(text).to_have_count(0)
        expect(self.page.get_by_role("button", name="导出备份")).to_be_focused()
        self.check("00:50", 0)

    def test_repeated_blocked_exports_select_the_latest_snapshot_only_on_request(self):
        self.page.evaluate("() => { URL.createObjectURL = () => { throw new Error('download denied'); }; }")
        self.click("开始")
        self.open_backup()
        export = self.page.get_by_role("button", name="导出备份")
        text = self.page.get_by_role("textbox", name="备份内容", exact=True)
        for index, remaining in enumerate((56_875, 52_750, 48_625)):
            self.clock.fast_forward(3_125)
            if index == 2:
                export.click()
            else:
                export.press("Enter")
            expect(text).to_be_focused()
            selected = text.evaluate("el => el.value.slice(el.selectionStart, el.selectionEnd)")
            self.assertEqual(selected, text.input_value())
            self.assertEqual(json.loads(selected)["session"]["timer"]["remainingMs"], remaining)
            text.evaluate("el => el.setSelectionRange(1, 4)")
            self.clock.fast_forward(1_000)
            self.assertEqual(text.evaluate("el => [el.selectionStart, el.selectionEnd]"), [1, 4])
        self.page.keyboard.press("Escape")
        expect(text).to_have_count(0)
        expect(export).to_be_focused()

    def block_blob_reads(self):
        self.page.evaluate("""() => {
            Blob.prototype.text = async () => { throw new DOMException('offline', 'NotReadableError'); };
        }""")

    def test_unreadable_file_offers_pasting_without_replacing_the_timer(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.click("暂停")
        self.open_backup()
        raw = self.download()
        self.click("重置")
        self.block_blob_reads()
        self.select(raw)
        expect(self.page.get_by_text("浏览器无法读取文件", exact=False)).to_contain_text("粘贴备份")
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        self.check("01:00", 0)
        self.click("粘贴备份")
        self.page.get_by_role("textbox", name="粘贴备份内容").fill(raw.decode())
        self.click("预览备份")
        self.click("确认恢复")
        self.check("00:48", 0)
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer.remainingMs"),
                         47_211)
        self.click("撤销恢复")
        self.check("01:00", 0)

    def test_paste_when_blob_reads_fail_still_checks_utf8_bytes_and_format(self):
        self.open_backup()
        raw = json.loads(self.download())
        self.click("恢复默认时长")
        self.block_blob_reads()
        self.click("粘贴备份")
        field = self.page.get_by_role("textbox", name="粘贴备份内容")
        oversized = json.dumps({**raw, "extra": "钟" * 5500}, ensure_ascii=False)
        self.assertLess(len(oversized), 16384)
        self.assertGreater(len(oversized.encode()), 16384)
        for invalid in (oversized, json.dumps({**raw, "format": "unknown"})):
            field.fill(invalid)
            self.click("预览备份")
            expect(self.page.get_by_text("无法读取这份备份", exact=False)).to_be_visible()
            expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
            expect(field).to_have_value(invalid)
            self.check("25:00", 0)
        field.fill(json.dumps(raw).ljust(16384))
        self.click("预览备份")
        self.click("确认恢复")
        self.check("01:00", 0)

    def test_paste_without_blob_creation_still_checks_bytes_and_supports_undo(self):
        self.open_backup()
        raw = self.download().decode()
        self.click("恢复默认时长")
        self.page.evaluate("""() => {
            window.Blob = new Proxy(Blob, {construct() { throw new DOMException('blocked', 'NotSupportedError'); }});
        }""")
        self.click("粘贴备份")
        paste = self.page.get_by_role("textbox", name="粘贴备份内容")
        oversized = json.dumps({**json.loads(raw), "extra": "钟" * 5500}, ensure_ascii=False)
        paste.fill(oversized)
        self.click("预览备份")
        expect(self.page.get_by_text("无法读取这份备份", exact=False)).to_be_visible()
        expect(paste).to_have_value(oversized)
        paste.fill("\ufeff" + raw)
        self.click("预览备份")
        self.click("确认恢复")
        self.check("01:00", 0)
        self.click("撤销恢复")
        self.check("25:00", 0)

    def test_stalled_file_offers_paste_without_overwriting_a_new_draft(self):
        self.open_backup()
        raw = self.download()
        self.click("开始")
        self.page.evaluate("""() => {
            File.prototype.text = () => new Promise(resolve => { window.finishRead = resolve; });
        }""")
        self.select(raw)
        self.page.wait_for_function("typeof finishRead === 'function'")
        self.clock.run_for(8_000)
        expect(self.page.get_by_text("浏览器无法读取文件", exact=False)).to_contain_text("粘贴备份")
        self.check("00:52", 0)
        self.click("粘贴备份")
        paste = self.page.get_by_role("textbox", name="粘贴备份内容")
        paste.fill("new draft")
        self.page.evaluate("text => finishRead(text)", raw.decode())
        expect(paste).to_be_focused()
        expect(paste).to_have_value("new draft")
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)

    def test_pasted_text_cannot_bypass_limits_or_conflict_checks(self):
        self.open_backup()
        raw = self.download().decode()
        self.click("恢复默认时长")
        self.click("粘贴备份")
        paste = self.page.get_by_role("textbox", name="粘贴备份内容")
        for invalid in ("{}", raw + " " * 16384):
            paste.fill(invalid)
            self.click("预览备份")
            expect(self.page.get_by_text("无法读取这份备份", exact=False)).to_be_visible()
            expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
            self.check("25:00", 0)
        paste.fill(raw)
        self.page.keyboard.press("Escape")
        expect(paste).to_have_count(0)
        self.click("粘贴备份")
        expect(paste).to_have_value("")
        paste.fill(raw)
        self.click("预览备份")
        other = self.page.context.new_page()
        other.goto(BASE)
        other.get_by_role("button", name="开始", exact=True).click()
        self.click("确认恢复")
        expect(self.page.get_by_text("未恢复备份", exact=False)).to_be_visible()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        self.check("25:00", 0)

    def test_preview_distinguishes_a_longer_paused_focus_from_its_next_duration(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        field = self.page.get_by_role("spinbutton", name="专注分钟数")
        field.fill("45")
        field.press("Enter")
        self.click("开始")
        self.clock.fast_forward(600_000)
        field.fill("30")
        field.press("Enter")
        self.click("暂停")
        self.open_backup()
        raw = self.download()
        self.click("重置")
        self.select(raw)
        preview = self.page.locator("details")
        expect(preview).to_contain_text("专注已暂停 · 35:00 · 本轮 45 分钟")
        expect(preview).to_contain_text("下轮专注 30 分钟")
        self.check("30:00", 0)
        self.click("确认恢复")
        self.check("35:00", 0)
        self.click("继续")
        self.clock.fast_forward(35 * 60_000)
        self.check_today(1, 45)
        self.click("重来")
        self.check("30:00", 1)

    def test_pasted_break_preview_labels_only_the_changed_mode(self):
        self.click("短休")
        self.click("开始")
        self.clock.fast_forward(30_000)
        self.page.get_by_role("slider", name="短休时长").press("End")
        self.open_backup()
        raw = self.download()
        self.click("粘贴备份")
        self.page.get_by_role("textbox", name="粘贴备份内容").fill(raw.decode())
        self.click("预览备份")
        preview = self.page.locator("details")
        expect(preview).to_contain_text("短休已暂停 · 04:30 · 本轮 5 分钟")
        expect(preview).to_contain_text("专注 1 分钟 · 下轮短休 60 分钟 · 长休 15 分钟")
        self.click("取消")
        expect(self.page.get_by_role("status")).to_have_text("短休中")
        self.check_today(0, 0)

    def test_preview_flags_lower_daily_values_even_when_weekly_totals_match(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.clock.fast_forward(86_400_000)
        self.page.get_by_role("slider", name="专注时长").press("ArrowRight")
        self.click("重来")
        self.clock.fast_forward(120_000)
        self.open_backup()
        raw = self.download()
        self.select(raw)
        expect(self.page.get_by_text("今天 1 轮 · 2 分钟", exact=False)).to_be_visible()
        expect(self.page.get_by_text("近 7 天 2 轮 · 3 分钟", exact=False)).to_be_visible()
        warning = self.page.get_by_text("轮数或时长将减少", exact=False)
        expect(warning).to_have_count(0)
        self.click("取消")
        changed = json.loads(raw)
        timer = changed["session"]["timer"]
        timer["daily"]["minutes"] = 1
        timer["history"][0]["minutes"] = 2
        self.select(json.dumps(changed).encode())
        expect(self.page.get_by_text("今天 1 轮 · 1 分钟", exact=False)).to_be_visible()
        expect(self.page.get_by_text("近 7 天 2 轮 · 3 分钟", exact=False)).to_be_visible()
        expect(warning).to_contain_text("1 天")
        preview = self.page.locator("details")
        expect(preview).to_contain_text("1月2日 原有 1 轮 · 2 分钟，恢复后 1 轮 · 1 分钟")
        expect(preview).not_to_contain_text("1月1日 原有")
        self.check_today(1, 2)
        self.click("确认恢复")
        self.check_today(1, 1)
        self.click("撤销恢复")
        self.check_today(1, 2)

    def test_preview_compares_retained_dates_as_they_leave_the_week(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.clock.fast_forward(86_400_000)
        self.page.get_by_role("slider", name="专注时长").press("ArrowRight")
        self.click("重来")
        self.clock.fast_forward(120_000)
        self.open_backup()
        original = self.download()
        self.clock.fast_forward(6 * 86_400_000)
        changed = json.loads(original)
        timer = changed["session"]["timer"]
        timer["daily"]["minutes"] = 1
        del timer["history"]  # Same lifetime count, but the first date is now unknown.
        self.select(json.dumps(changed).encode())
        preview = self.page.locator("details")
        expect(preview).to_contain_text("近 7 天中有 1 天")
        expect(preview).to_contain_text("2026-1-1 原有 1 轮 · 1 分钟，备份没有这天的明细")
        expect(preview).not_to_contain_text("2026-1-2 原有")
        expect(preview).to_contain_text("1月2日 原有 1 轮 · 2 分钟，恢复后 1 轮 · 1 分钟")
        self.clock.fast_forward(86_400_000)
        expect(preview).not_to_contain_text("近 7 天中有")
        expect(preview).not_to_contain_text("1月2日 原有")
        expect(preview).to_contain_text("2026-1-2 原有 1 轮 · 2 分钟，恢复后 1 轮 · 1 分钟")
        expect(preview).not_to_contain_text("恢复后少")
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), 320)
        self.click("确认恢复")
        self.assertEqual(json.loads(self.download())["session"], changed["session"])
        self.click("撤销恢复")
        self.assertEqual(json.loads(self.download())["session"], json.loads(original)["session"])
        self.select(original)
        expect(preview).to_contain_text("当前累计 2 轮")
        expect(preview).not_to_contain_text("近 7 天以外")

    def test_preview_after_clock_rollback_protects_a_date_ahead_of_today(self):
        self.open_backup()
        empty = self.download()
        self.clock.set_system_time(datetime(2025, 12, 31, 15, 59, 10, tzinfo=timezone.utc))
        self.click("开始")
        self.clock.fast_forward(60_000)  # 00:00:10 on Jan 1 in Taipei.
        self.check_today(1, 1)
        self.clock.set_system_time(datetime(2025, 12, 31, 15, 59, 40, tzinfo=timezone.utc))
        self.click("粘贴备份")
        self.page.get_by_role("textbox", name="粘贴备份内容").fill(empty.decode())
        self.click("预览备份")
        preview = self.page.locator("details")
        expect(preview).to_contain_text("当前累计 1 轮，恢复后少 1 轮")
        expect(preview).to_contain_text("2026-1-1 原有 1 轮 · 1 分钟，备份没有这天的明细")
        expect(preview).not_to_contain_text("近 7 天中有")
        self.clock.fast_forward(20_000)
        expect(preview).to_contain_text("近 7 天中有 1 天")
        expect(preview).to_contain_text("1月1日 原有 1 轮 · 1 分钟，备份没有这天的明细")
        expect(preview).not_to_contain_text("近 7 天以外")
        self.click("取消")
        self.check_today(1, 1)

    def test_file_preview_shows_the_risk_without_hiding_keyboard_focus_on_a_phone(self):
        self.page.set_viewport_size({"width": 375, "height": 667})
        self.open_backup()
        empty = self.download()
        self.click("开始")
        self.clock.fast_forward(60_000)
        choose = self.page.get_by_role("button", name="选择备份")
        choose.focus()
        choose.evaluate("button => button.scrollIntoView({block: 'end'})")
        self.select(empty)
        expect(choose).to_be_focused()
        expect(choose).to_be_in_viewport(ratio=1)
        warning = self.page.get_by_text("轮数或时长将减少", exact=False)
        expect(warning).to_be_in_viewport(ratio=1)
        expect(self.page.get_by_role("listitem").filter(has_text="1月1日 原有")).to_be_in_viewport(ratio=1)
        expect(self.page.get_by_role("button", name="取消")).to_be_in_viewport(ratio=1)
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_in_viewport(ratio=1)
        self.page.keyboard.press("Escape")
        expect(warning).to_have_count(0)
        self.check_today(1, 1)

    def compare_during_completion(self, width, height, preview_first):
        self.page.set_viewport_size({"width": width, "height": height})
        self.open_backup()
        copy = json.loads(self.download())
        timer = copy["session"]["timer"]
        timer.update(rounds=30, daily={"day": "2026-1-1", "rounds": 8, "minutes": 365})
        self.select(json.dumps(copy).encode())
        self.click("确认恢复")
        self.click("开始")
        self.click("粘贴备份")
        timer.update(rounds=28, daily={"day": "2026-1-1", "rounds": 6, "minutes": 280})
        self.page.get_by_role("textbox", name="粘贴备份内容").fill(json.dumps(copy))
        if preview_first:
            self.click("预览备份")
            expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
        self.clock.fast_forward(60_000)
        back = self.page.get_by_role("button", name="专注已完成，回到计时")
        expect(back).to_be_in_viewport(ratio=1)
        if not preview_first:
            self.click("预览备份")
        choose = self.page.get_by_role("button", name="选择备份")
        expect(choose).to_be_focused()
        expect(choose).to_be_in_viewport(ratio=1)
        expect(back).to_be_in_viewport(ratio=1)
        self.check_today(9, 366)
        return back

    def test_completion_return_leaves_the_restore_choice_clickable(self):
        self.compare_during_completion(375, 375, preview_first=False)
        confirm = self.page.get_by_role("button", name="确认恢复")
        expect(confirm).to_be_in_viewport(ratio=1)
        box = confirm.bounding_box()
        self.page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        self.check_today(6, 280)
        self.click("撤销恢复")
        self.check_today(9, 366)

    def test_completion_return_does_not_cover_the_open_daily_comparison(self):
        back = self.compare_during_completion(320, 300, preview_first=True)
        day = self.page.get_by_role("listitem").filter(has_text="1月1日 原有")
        expect(day).to_be_in_viewport(ratio=1)
        row, notice = day.bounding_box(), back.bounding_box()
        self.assertTrue(notice["y"] + notice["height"] <= row["y"] or
                        notice["y"] >= row["y"] + row["height"])
        back.focus()
        # Resizing with large text can expose the clock for a single layout.
        self.page.get_by_role("status").evaluate("""el => {
            el.scrollIntoView({block: 'center'});
            window.dispatchEvent(new Event('resize'));
        }""")
        expect(back).to_be_focused()
        confirm = self.page.get_by_role("button", name="确认恢复")
        confirm.evaluate("el => el.scrollIntoView({block:'end'})")
        expect(confirm).to_be_in_viewport(ratio=1)
        expect(back).to_be_in_viewport(ratio=1)
        expect(back).to_be_focused()
        back.click()
        expect(self.page.get_by_role("button", name="开始短休")).to_be_focused()
        self.check_today(9, 366)

    def test_text_preview_follows_midnight_and_does_not_invent_missing_days(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.open_backup()
        raw = self.download().decode()
        self.click("粘贴备份")
        paste = self.page.get_by_role("textbox", name="粘贴备份内容")
        paste.fill(raw)
        self.click("预览备份")
        expect(self.page.get_by_text("今天 1 轮 · 1 分钟", exact=False)).to_be_visible()
        self.clock.fast_forward(86_400_000)
        expect(self.page.get_by_text("今天 0 轮 · 0 分钟", exact=False)).to_be_visible()
        expect(self.page.get_by_text("近 7 天 1 轮 · 1 分钟", exact=False)).to_be_visible()
        self.click("取消")
        legacy = json.loads(raw)
        del legacy["session"]["timer"]["daily"]
        self.click("粘贴备份")
        paste.fill(json.dumps(legacy))
        self.click("预览备份")
        expect(self.page.get_by_text("近 7 天 0 轮 · 0 分钟", exact=False)).to_be_visible()
        expect(self.page.get_by_text("轮数或时长将减少", exact=False)).to_be_visible()
        self.clock.fast_forward(6 * 86_400_000)
        expect(self.page.get_by_text("轮数或时长将减少", exact=False)).to_have_count(0)
        self.click("取消")
        self.check("00:00", 1)

    def test_damaged_or_oversized_backup_never_replaces_settings(self):
        self.open_backup()
        raw = self.download()
        before = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        for invalid in (b"{", b" " * 20000 + raw, b"{}", raw.replace(b'backup-v1', b'backup-v2')):
            self.select(invalid)
            expect(self.page.get_by_text("无法读取这份备份", exact=False)).to_be_visible()
            expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        for changes in ({"remainingMs": -1}, {"deadline": 42}, {"rounds": -1},
                        {"daily": {"day": "2026-2-30", "rounds": 1, "minutes": 10}, "rounds": 1}):
            bad = json.loads(raw)
            bad["session"]["timer"].update(changes)
            self.select(raw)
            expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
            self.select(json.dumps(bad).encode())
            expect(self.page.get_by_text("无法读取这份备份", exact=False)).to_be_visible()
            expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), before)

    def test_invalid_local_pause_flag_does_not_make_unreadable_backups(self):
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.click("重置")
        for remaining, display, paused in ((60_000, "22:00", False), (31_250, "00:32", True)):
            self.page.evaluate("""left => {
                const save = JSON.parse(localStorage.getItem('pomodoro:v1'));
                save.durations.focus = 22;
                Object.assign(save.timer, { durationMs: 60000, remainingMs: left, paused: "false" });
                localStorage.setItem('pomodoro:v1', JSON.stringify(save));
            }""", remaining)
            self.page.reload()
            self.check(display, 1)
            self.check_today(1, 1)
            self.open_backup()
            raw = self.download()
            self.assertIs(json.loads(raw)["session"]["timer"]["paused"], paused)
            self.click("恢复默认时长")
            self.select(raw)
            self.click("确认恢复")
            self.check(display, 1)
            expect(self.page.get_by_role("slider", name="专注时长")).to_have_value("22")

    def activate_as_edit_arrives(self, action, event):
        # Reproduce an edit delivered just before activation, before the
        # next paint. The saved value and the action must agree immediately.
        self.page.get_by_role("button", name=action, exact=True).evaluate("""(button, event) => {
            const key = "pomodoro:v1";
            const current = JSON.parse(localStorage.getItem(key));
            current.durations.long = 60;
            const newValue = JSON.stringify(current);
            localStorage.setItem(key, newValue);
            window.dispatchEvent(event === "storage"
                ? new StorageEvent("storage", { key, newValue }) : new Event(event));
            button.click();
        }""", event)
        expect(self.page.get_by_role("slider", name="长休时长")).to_have_value("60")
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage['pomodoro:v1']).durations.long"), 60)

    def test_confirmation_cannot_overwrite_a_setting_delivered_before_paint(self):
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        self.select(raw)
        self.activate_as_edit_arrives("确认恢复", "storage")
        expect(self.page.get_by_text("未恢复备份", exact=False)).to_be_visible()
        self.check("25:00", 0)

    def test_undo_cannot_overwrite_a_setting_delivered_on_pageshow(self):
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        self.select(raw)
        self.click("确认恢复")
        self.activate_as_edit_arrives("撤销恢复", "pageshow")
        expect(self.page.get_by_role("button", name="撤销恢复")).to_have_count(0)
        self.page.reload()
        self.check("01:00", 0)

    def test_export_in_same_task_as_focus_uses_the_newly_received_settings(self):
        self.open_backup()
        with self.page.expect_download() as info:
            self.activate_as_edit_arrives("导出备份", "focus")
        exported = json.loads(info.value.path().read_bytes())["session"]
        self.assertEqual(exported["durations"], {"focus": 1, "short": 5, "long": 60})

    def test_repreview_pasted_backup_after_completion_still_requires_confirmation(self):
        self.open_backup()
        raw = self.download()
        self.click("开始")
        self.click("粘贴备份")
        self.page.get_by_role("textbox", name="粘贴备份内容").fill(raw.decode())
        self.click("预览备份")
        self.clock.fast_forward(60_000)
        confirm = self.page.get_by_role("button", name="确认恢复")
        confirm.press("Space")
        retry = self.page.get_by_role("button", name="重新预览")
        expect(retry).to_be_focused()
        expect(confirm).to_have_count(0)
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.page.keyboard.down("Enter")
        self.page.keyboard.down("Enter")
        self.page.keyboard.up("Enter")
        expect(retry).to_have_count(0)
        expect(self.page.get_by_text("恢复后少 1 轮", exact=False)).to_be_visible()
        expect(self.page.get_by_text("轮数或时长将减少", exact=False)).to_be_visible()
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        confirm.press("Enter")
        self.check("01:00", 0)
        self.click("撤销恢复")
        self.check("00:00", 1)
        self.check_today(1, 1)

    def test_repreview_rereads_missed_saves_and_detects_a_second_conflict(self):
        other = self.miss_storage_events()
        self.open_backup()
        raw = self.download()
        self.select(raw)
        for minutes in (2, 3):
            other.get_by_role("slider", name="专注时长").press("ArrowRight")
            self.click("确认恢复")
            self.check(f"0{minutes}:00", 0)
            expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
            outgoing = json.loads(self.download())["session"]
            self.assertEqual(outgoing["durations"]["focus"], minutes)
            other.get_by_role("slider", name="短休时长").press("ArrowRight")
            self.click("重新预览")
            expect(self.page.get_by_role("slider", name="短休时长")).to_have_value(str(4 + minutes))
            self.check(f"0{minutes}:00", 0)
        self.click("确认恢复")
        self.check("01:00", 0)
        self.click("撤销恢复")
        self.check("03:00", 0)
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("7")

    def test_repreview_is_dismissed_by_cancellation_replacement_or_closing(self):
        self.open_backup()
        raw = self.download()
        retry = self.page.get_by_role("button", name="重新预览")
        for action in ("escape", "cancel", "close", "paste", "file"):
            self.select(raw)
            self.page.get_by_role("slider", name="长休时长").press("ArrowRight")
            self.click("确认恢复")
            expect(retry).to_be_visible()
            if action == "escape":
                self.page.keyboard.press("Escape")
                expect(self.page.get_by_role("button", name="选择备份")).to_be_focused()
            elif action == "cancel":
                self.click("取消")
            elif action == "close":
                self.page.locator("summary").click()
                self.open_backup()
            elif action == "paste":
                self.click("粘贴备份")
                expect(self.page.get_by_role("textbox", name="粘贴备份内容")).to_have_value("")
                self.page.keyboard.press("Escape")
            else:
                self.select(b"{}")
                expect(self.page.get_by_text("无法读取这份备份", exact=False)).to_be_visible()
            expect(retry).to_have_count(0)
            expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)

    def test_stale_preview_or_failed_write_cannot_override_newer_progress(self):
        self.open_backup()
        raw = self.download()
        self.select(raw)
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
        other = self.page.context.new_page()
        other.goto(BASE)
        other.get_by_role("slider", name="专注时长").press("ArrowRight")
        self.check("02:00", 0)
        self.click("确认恢复")
        expect(self.page.get_by_text("未恢复备份", exact=False)).to_be_visible()
        self.check("02:00", 0)
        self.select(raw)
        self.page.evaluate("""() => {
            Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); };
        }""")
        self.click("确认恢复")
        expect(self.page.get_by_text("未恢复备份", exact=False)).to_be_visible()
        self.page.reload()
        self.check("02:00", 0)

    def test_page_only_restore_stays_private_after_storage_returns_until_reload(self):
        self.open_backup()
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.click("重来")
        self.clock.fast_forward(12_250)
        self.click("暂停")
        raw = self.download()
        self.click("重置")
        self.click("恢复默认时长")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.page.evaluate("""() => {
            const read = Storage.prototype.getItem, write = Storage.prototype.setItem;
            window.writes = [];
            window.reconnect = () => { Storage.prototype.getItem = read; };
            Storage.prototype.getItem = () => { throw new DOMException('blocked', 'SecurityError'); };
            Storage.prototype.setItem = function(key, value) {
                if (key.startsWith('pomodoro:')) writes.push(key);
                return write.call(this, key, value);
            };
            window.dispatchEvent(new Event('focus'));
        }""")
        self.click("粘贴备份")
        self.page.get_by_role("textbox", name="粘贴备份内容").fill(raw.decode())
        self.click("预览备份")
        self.click("仅在本页恢复")
        self.check("00:48", 1)
        expect(self.page.get_by_role("note")).to_contain_text("仅在本页")
        self.page.evaluate("reconnect(); window.dispatchEvent(new Event('focus'))")
        self.assertEqual(json.loads(self.download())["session"], json.loads(raw)["session"])
        self.click("撤销恢复")
        self.check("25:00", 1)
        self.select(raw)
        expect(self.page.get_by_role("button", name="仅在本页恢复")).to_be_visible()
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        self.click("仅在本页恢复")
        other.get_by_role("button", name="开始", exact=True).click()
        self.click("继续")
        self.clock.fast_forward(10_000)
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.check("00:38", 1)
        self.clock.fast_forward(37_750)
        self.check("00:00", 2)
        self.check_today(2, 2)
        self.assertEqual(json.loads(self.download())["session"]["timer"]["rounds"], 2)
        self.assertEqual(self.page.evaluate("writes"), [])
        expect(other.get_by_role("timer")).to_have_text("24:13")
        self.page.reload()
        self.check("24:13", 1)
        expect(self.page.get_by_role("note")).to_have_count(0)

    def test_invalid_paste_feedback_keeps_the_draft_and_preview_control_in_view(self):
        self.page.set_viewport_size({"width": 375, "height": 667})
        self.open_backup()
        self.click("粘贴备份")
        field = self.page.get_by_role("textbox", name="粘贴备份内容")
        field.fill('{"incomplete":')
        button = self.page.get_by_role("button", name="预览备份")
        button.press("Enter")
        expect(self.page.get_by_text("无法读取这份备份", exact=False)).to_be_in_viewport(ratio=1)
        expect(button).to_be_focused()
        expect(button).to_be_in_viewport(ratio=1)
        expect(field).to_have_value('{"incomplete":')
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        self.check("01:00", 0)

    def test_short_screen_shows_write_failure_and_alternatives_then_undo(self):
        self.page.set_viewport_size({"width": 480, "height": 260})
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        self.select(raw)
        self.page.evaluate("""() => {
            const set = Storage.prototype.setItem;
            window.reconnect = () => { Storage.prototype.setItem = set; };
            Storage.prototype.setItem = () => { throw new Error('full'); };
        }""")
        confirm = self.page.get_by_role("button", name="确认恢复")
        confirm.press("Enter")
        expect(self.page.get_by_text("未恢复备份", exact=False)).to_be_in_viewport(ratio=1)
        expect(self.page.get_by_role("button", name="仅在本页恢复")).to_be_in_viewport(ratio=1)
        expect(confirm).to_be_focused()
        expect(confirm).to_be_in_viewport(ratio=1)
        self.check("25:00", 0)
        self.page.evaluate("reconnect()")
        confirm.press("Enter")
        expect(self.page.get_by_text("已恢复时长", exact=False)).to_be_in_viewport(ratio=1)
        undo = self.page.get_by_role("button", name="撤销恢复")
        expect(undo).to_be_in_viewport(ratio=1)
        self.check("01:00", 0)
        undo.press("Space")
        expect(self.page.get_by_text("已撤销恢复", exact=False)).to_be_in_viewport(ratio=1)
        self.check("25:00", 0)

    def test_reconnecting_during_a_preview_keeps_the_focused_page_only_choice(self):
        self.check_page_only_reconnect()

    def test_repreview_keeps_a_page_only_choice_after_another_window_edited_the_save(self):
        self.check_page_only_reconnect(conflict=True)

    def check_page_only_reconnect(self, conflict=False):
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        self.select(raw)
        temporary = self.page.get_by_role("button", name="仅在本页恢复")
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
        expect(temporary).to_have_count(0)
        saved = self.page.evaluate("""() => {
            const get = Storage.prototype.getItem;
            window.reconnect = () => { Storage.prototype.getItem = get; };
            Storage.prototype.getItem = function(key) {
                if (key === 'pomodoro:v1') throw new DOMException("denied", "SecurityError");
                return get.call(this, key);
            };
            dispatchEvent(new Event("focus"));
            return get.call(localStorage, 'pomodoro:v1');
        }""")
        expect(temporary).to_be_visible()
        if conflict:
            other = self.page.context.new_page()
            other.goto(BASE)
            other.get_by_role("slider", name="短休时长").press("ArrowRight")
            saved = other.evaluate("localStorage.getItem('pomodoro:v1')")
            self.assertEqual(json.loads(saved)["durations"]["short"], 6)
            self.page.bring_to_front()
        temporary.focus()
        self.page.keyboard.down("Space")
        self.page.evaluate("reconnect(); dispatchEvent(new Event('focus'))")
        expect(self.page.get_by_role("note")).to_have_count(0)
        expect(temporary).to_be_focused()
        self.page.keyboard.up("Space")
        if conflict:
            expect(self.page.get_by_text("进度已变更", exact=False)).to_be_visible()
            self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
            self.page.get_by_role("button", name="重新预览").press("Enter")
            temporary.press("Space")
        expect(self.page.get_by_text("备份已恢复到本页", exact=False)).to_be_visible()
        self.check("01:00", 0)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.page.reload()
        self.check("25:00", 0)
        self.open_backup()
        self.select(raw)
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
        expect(temporary).to_have_count(0)

    def test_failed_restore_offers_page_only_without_replacing_another_save(self):
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        self.select(raw)
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
        expect(self.page.get_by_role("button", name="仅在本页恢复")).to_have_count(0)
        saved = self.page.evaluate("""() => {
            const set = Storage.prototype.setItem;
            window.reconnect = () => { Storage.prototype.setItem = set; };
            Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); };
            return localStorage.getItem('pomodoro:v1');
        }""")
        self.click("确认恢复")
        expect(self.page.get_by_text("未恢复备份", exact=False)).to_be_visible()
        self.check("25:00", 0)
        self.page.evaluate("reconnect()")
        self.click("仅在本页恢复")
        self.check("01:00", 0)
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.check_today(1, 1)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.page.reload()
        self.check("25:00", 0)

    def test_restore_retries_after_write_access_returns_without_a_focus_event(self):
        self.open_backup()
        raw = self.download()
        self.click("开始")
        self.clock.fast_forward(4_750)
        self.page.evaluate("""() => {
            const write = Storage.prototype.setItem;
            window.reconnect = () => { Storage.prototype.setItem = write; };
            Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); };
        }""")
        self.click("暂停")
        expect(self.page.get_by_role("note")).to_be_visible()
        self.click("粘贴备份")
        self.page.get_by_role("textbox", name="粘贴备份内容").fill(raw.decode())
        self.click("预览备份")
        self.page.evaluate("reconnect()")
        self.click("确认恢复")
        expect(self.page.get_by_text("已恢复时长", exact=False)).to_be_visible()
        expect(self.page.get_by_role("note")).to_have_count(0)
        self.check("01:00", 0)
        self.click("撤销恢复")
        self.page.reload()
        self.check("00:56", 0)
        self.click("继续")
        self.clock.fast_forward(55_250)
        self.check_today(1, 1)

    def test_undo_rechecks_storage_but_never_writes_if_current_save_is_unreadable(self):
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        self.select(raw)
        self.click("确认恢复")
        saved = self.page.evaluate("""() => {
            const read = Storage.prototype.getItem;
            window.reconnect = () => { Storage.prototype.getItem = read; };
            const current = localStorage.getItem('pomodoro:v1');
            Storage.prototype.getItem = () => { throw new DOMException('blocked', 'SecurityError'); };
            return current;
        }""")
        self.click("撤销恢复")
        expect(self.page.get_by_text("未撤销恢复", exact=False)).to_be_visible()
        expect(self.page.get_by_role("note")).to_be_visible()
        self.assertEqual(self.page.evaluate("reconnect(); localStorage.getItem('pomodoro:v1')"), saved)
        self.click("撤销恢复")
        expect(self.page.get_by_role("note")).to_have_count(0)
        self.check("25:00", 0)
        self.page.reload()
        self.check("25:00", 0)

    def test_export_before_first_wake_tick_updates_page_save_and_backup_together(self):
        self.clock.set_system_time(datetime(2026, 1, 1, 15, 58, 30, tzinfo=timezone.utc))
        self.click("开始")
        self.clock.fast_forward(18_000)
        self.open_backup()
        self.clock.set_system_time(datetime(2026, 1, 2, tzinfo=timezone.utc))
        exported = json.loads(self.download())["session"]["timer"]
        self.assertEqual(exported["daily"], {"day": "2026-1-1", "rounds": 1, "minutes": 1})
        self.check("00:00", 1)
        self.check_today(0, 0)
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage.getItem('pomodoro:v1')).timer"), exported)
        self.page.reload()
        self.check("00:00", 1)
        self.check_today(0, 0)

    def test_restore_and_undo_after_sleep_refresh_their_calendar_without_a_tick(self):
        self.open_backup()
        self.click("开始")
        self.clock.fast_forward(60_000)
        raw = self.download()
        self.click("重来")
        self.clock.fast_forward(60_000)
        self.check_today(2, 2)
        self.select(raw)
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
        for day, action, rounds in ((2, "确认恢复", 1), (3, "撤销恢复", 2)):
            self.clock.set_system_time(datetime(2026, 1, day, tzinfo=timezone.utc))
            self.click(action)
            self.check("00:00", rounds)
            self.check_today(0, 0)
            expect(self.page.locator("table time").first).to_have_attribute("datetime", f"2026-01-{day:02}")
            self.assertEqual(json.loads(self.download())["session"]["timer"]["daily"]["rounds"], rounds)

    def test_export_reads_newer_pause_before_delayed_storage_event(self):
        self.page.add_init_script("""window.addEventListener('storage',
            event => event.stopImmediatePropagation(), true)""")
        self.page.reload()
        self.click("开始")
        self.clock.fast_forward(20_000)
        other = self.page.context.new_page()
        other.goto(BASE)
        other.get_by_role("button", name="暂停").click()
        self.clock.fast_forward(9_000)
        self.check("00:31", 0)
        self.open_backup()
        timer = json.loads(self.download())["session"]["timer"]
        self.assertEqual(timer["remainingMs"], 40_000)
        self.assertTrue(timer["paused"])
        self.check("00:40", 0)

    def temporarily_isolate_existing_save(self):
        self.click("恢复默认时长")
        self.click("开始")
        self.clock.fast_forward(10_000)
        self.click("暂停")
        original = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.page.add_init_script("""(() => {
            const get = Storage.prototype.getItem;
            Storage.prototype.getItem = function(key) {
                if (key === 'pomodoro:v1') throw new DOMException('blocked', 'SecurityError');
                return get.call(this, key);
            };
            window.reconnect = () => { Storage.prototype.getItem = get; };
        })()""")
        self.page.reload()
        expect(self.page.get_by_role("note")).to_be_visible()
        return original

    def test_export_when_storage_returns_keeps_visible_progress_and_prior_save(self):
        original = self.temporarily_isolate_existing_save()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.click("开始")
        self.clock.fast_forward(6_500)
        self.click("暂停")
        self.open_backup()
        self.page.evaluate("reconnect()")
        exported = json.loads(self.download())["session"]
        self.assertEqual(exported["timer"]["remainingMs"], 53_500)
        self.assertEqual(exported["durations"]["focus"], 1)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), original)
        self.check("24:50", 0)
        self.assertEqual(json.loads(self.download())["session"], json.loads(original))

    def test_displaced_unsaved_progress_can_be_exported_after_refocus(self):
        original = self.temporarily_isolate_existing_save()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.click("开始短休")
        self.clock.fast_forward(7_250)
        self.page.evaluate("reconnect(); window.dispatchEvent(new Event('focus'))")
        self.check("24:50", 0)
        expect(self.page.get_by_role("note")).to_have_count(0)
        self.clock.fast_forward(600_000)
        self.open_backup()
        with self.page.expect_download() as info:
            self.click("导出未保存进度")
        raw = info.value.path().read_bytes()
        timer = json.loads(raw)["session"]["timer"]
        self.assertTrue(timer["paused"])
        self.assertEqual(timer["remainingMs"], 292_750)
        self.assertEqual(timer["daily"]["minutes"], 1)
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), original)
        self.select(raw)
        self.click("确认恢复")
        self.check("04:53", 1)
        self.check_today(1, 1)
        self.click("撤销恢复")
        self.check("24:50", 0)
        self.page.reload()
        self.page.evaluate("reconnect(); window.dispatchEvent(new Event('focus'))")
        self.open_backup()
        expect(self.page.get_by_role("button", name="导出未保存进度")).to_have_count(0)

    def test_closing_recovery_text_returns_to_the_unsaved_export(self):
        original = self.temporarily_isolate_existing_save()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.click("暂停")
        self.page.evaluate("reconnect(); window.dispatchEvent(new Event('focus'))")
        self.open_backup()
        recovery = self.page.get_by_role("button", name="导出未保存进度")
        with self.page.expect_download() as info:
            recovery.press("Enter")
        self.click("下载未开始？查看备份内容")
        text = self.page.get_by_role("textbox", name="备份内容", exact=True)
        self.assertEqual(text.input_value(), info.value.path().read_text(encoding="utf-8"))
        self.page.keyboard.press("Escape")
        expect(recovery).to_be_focused()
        self.page.evaluate("() => { URL.createObjectURL = () => { throw new Error('download denied'); }; }")
        self.click("导出备份")
        self.assertEqual(json.loads(text.input_value())["session"], json.loads(original))
        recovery.press("Enter")
        self.assertEqual(json.loads(text.input_value())["session"]["timer"]["remainingMs"], 47_211)
        self.click("收起备份内容")
        expect(recovery).to_be_focused()
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), original)

    def test_unsaved_shortcut_reaches_the_displaced_pause_without_downloading(self):
        self.page.set_viewport_size({"width": 375, "height": 667})
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(12_789)
        self.page.evaluate("""() => {
            const put = Storage.prototype.setItem;
            Storage.prototype.setItem = function (key, value) {
                if (key === "pomodoro:v1") throw new DOMException("full", "QuotaExceededError");
                put.call(this, key, value);
            };
            window.attempts = 0;
            const download = HTMLAnchorElement.prototype.click;
            HTMLAnchorElement.prototype.click = function () { attempts++; download.call(this); };
        }""")
        self.click("暂停")
        other.get_by_role("button", name="短休", exact=True).click()
        expect(self.page.get_by_role("status")).to_have_text("短休")
        link = self.page.get_by_role("button", name="查看备份", exact=True)
        expect(link).to_be_in_viewport(ratio=1)
        expect(self.page.locator("details")).not_to_have_attribute("open", "")
        self.page.get_by_role("button", name="开始", exact=True).focus()
        self.page.keyboard.press("Tab")  # Reset
        self.page.keyboard.press("Tab")
        expect(link).to_be_focused()
        link.press("Enter")
        export = self.page.get_by_role("button", name="导出未保存进度")
        expect(export).to_be_focused()
        expect(export).to_be_in_viewport(ratio=1)
        self.assertEqual(self.page.evaluate("attempts"), 0)
        with self.page.expect_download() as info:
            export.press("Space")
        saved = json.loads(info.value.path().read_bytes())["session"]["timer"]
        self.assertTrue(saved["paused"])
        self.assertEqual(saved["remainingMs"], 47_211)
        self.click("忽略")
        expect(link).to_have_count(0)
        self.check("05:00", 0)

    def test_storage_shortcut_opens_regular_export_and_preserves_a_paste_draft(self):
        self.page.set_viewport_size({"width": 320, "height": 568})
        self.page.evaluate("""() => {
            const put = Storage.prototype.setItem;
            Storage.prototype.setItem = function (key, value) {
                if (key === "pomodoro:v1") throw new DOMException("full", "QuotaExceededError");
                put.call(this, key, value);
            };
            window.restore = () => {
                Storage.prototype.setItem = put;
                window.dispatchEvent(new Event("focus"));
            };
        }""")
        self.click("开始")
        link = self.page.get_by_role("note").get_by_role("button", name="查看备份")
        link.press("Space")
        export = self.page.get_by_role("button", name="导出备份", exact=True)
        expect(export).to_be_focused()
        expect(export).to_be_in_viewport(ratio=1)
        self.click("粘贴备份")
        draft = self.page.get_by_role("textbox", name="粘贴备份内容")
        draft.fill("partial draft")
        link.click()
        expect(export).to_be_focused()
        expect(draft).to_have_value("partial draft")
        link.focus()
        self.page.evaluate("restore()")
        expect(link).to_have_count(0)
        expect(self.page.get_by_role("button", name="近 7 天")).to_be_focused()
        expect(draft).to_have_value("partial draft")
        expect(self.page.get_by_role("status")).to_have_text("专注中")

    def test_shortcut_rechecks_storage_on_open_and_keeps_both_exports_during_preview(self):
        original = self.temporarily_isolate_existing_save()
        self.page.get_by_role("slider", name="专注时长").press("Home")
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.click("暂停")
        self.page.evaluate("reconnect()")
        self.click("查看备份")
        displaced = self.page.get_by_role("button", name="导出未保存进度")
        expect(displaced).to_be_focused()
        self.check("24:50", 0)
        saved = self.download()
        self.assertEqual(json.loads(saved)["session"], json.loads(original))
        self.select(saved)
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
        self.click("查看备份")
        expect(displaced).to_be_focused()
        with self.page.expect_download() as info:
            displaced.press("Enter")
        local = json.loads(info.value.path().read_bytes())["session"]
        self.assertEqual(local["timer"]["remainingMs"], 47_211)
        self.assertTrue(local["timer"]["paused"])
        self.click("取消")
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), original)

    def leave_unsaved_pause(self):
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(12_789)
        self.page.evaluate("""() => {
            const write = Storage.prototype.setItem;
            Storage.prototype.setItem = function (key, value) {
                if (key === "pomodoro:v1") throw new DOMException("full", "QuotaExceededError");
                write.call(this, key, value);
            };
            window.downloads = 0;
            HTMLAnchorElement.prototype.click = () => downloads++;
        }""")
        self.click("暂停")
        other.get_by_role("button", name="短休", exact=True).click()
        expect(self.page.get_by_role("status")).to_have_text("短休")
        self.open_backup()
        expect(self.page.locator("details")).to_contain_text("专注 00:48")
        return other

    def test_held_space_cannot_dismiss_a_new_unsaved_pause(self):
        self.check_replaced_recovery("忽略", pointer=False)

    def test_held_pointer_cannot_export_a_new_unsaved_pause(self):
        self.check_replaced_recovery("导出未保存进度", pointer=True)

    def check_replaced_recovery(self, label, pointer):
        other = self.leave_unsaved_pause()
        self.click("开始")
        self.clock.fast_forward(7_250)
        self.click("暂停")
        action = self.page.get_by_role("button", name=label)
        action.focus()
        if pointer:
            action.hover()
            self.page.mouse.down()
        else:
            self.page.keyboard.down("Space")
        other.get_by_role("button", name="长休", exact=True).click()
        expect(self.page.locator("details")).to_contain_text("短休 04:53")
        if pointer:
            action.hover()
            self.page.mouse.up()
        else:
            self.page.keyboard.up("Space")
        self.assertEqual(self.page.evaluate("downloads"), 0)
        expect(action).to_be_visible()
        if not pointer:
            expect(self.page.get_by_role("button", name="导出备份")).to_be_focused()
        self.click("导出未保存进度")
        self.assertEqual(self.page.evaluate("downloads"), 1)
        self.click("下载未开始？查看备份内容")
        copied = self.page.get_by_role("textbox", name="备份内容", exact=True)
        self.assertEqual(json.loads(copied.input_value())["session"]["timer"]["remainingMs"], 292_750)
        self.click("忽略")
        expect(copied).to_have_count(0)

    def test_dismissing_one_pause_keeps_the_regular_export_available_to_copy(self):
        self.leave_unsaved_pause()
        self.click("导出备份")
        self.click("忽略")
        self.click("下载未开始？查看备份内容")
        copied = self.page.get_by_role("textbox", name="备份内容", exact=True)
        self.assertEqual(json.loads(copied.input_value())["session"]["timer"]["mode"], "short")
        self.assertEqual(self.page.evaluate("downloads"), 1)

    def test_dismissing_a_later_pause_keeps_an_earlier_export_intact(self):
        other = self.leave_unsaved_pause()
        self.click("导出未保存进度")
        self.click("下载未开始？查看备份内容")
        copied = self.page.get_by_role("textbox", name="备份内容", exact=True)
        original = copied.input_value()
        self.assertEqual(json.loads(original)["session"]["timer"]["remainingMs"], 47_211)
        self.click("开始")
        self.clock.fast_forward(7_250)
        self.click("暂停")
        other.get_by_role("button", name="长休", exact=True).click()
        expect(self.page.locator("details")).to_contain_text("短休 04:53")
        self.click("忽略")
        expect(copied).to_have_value(original)
        self.click("收起备份内容")
        expect(self.page.get_by_role("button", name="导出备份")).to_be_focused()

    def test_conflicting_save_keeps_one_private_export_until_dismissed(self):
        self.click("开始")
        other = self.page.context.new_page()
        other.goto(BASE)
        self.clock.fast_forward(17_000)
        self.page.evaluate("""() => {
            Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); };
        }""")
        self.click("暂停")
        other.get_by_role("button", name="短休", exact=True).click()
        expect(self.page.get_by_role("status")).to_have_text("短休")
        expect(self.page.locator("summary")).to_contain_text("有未保存的进度")
        expect(other.locator("summary")).not_to_contain_text("有未保存的进度")
        self.open_backup()
        self.assertEqual(json.loads(self.download())["session"]["timer"]["mode"], "short")
        with self.page.expect_download() as info:
            self.click("导出未保存进度")
        timer = json.loads(info.value.path().read_bytes())["session"]["timer"]
        self.assertTrue(timer["paused"])
        self.assertEqual(timer["remainingMs"], 43_000)
        self.click("忽略")
        expect(self.page.get_by_role("button", name="导出备份")).to_be_focused()
        expect(self.page.get_by_role("button", name="导出未保存进度")).to_have_count(0)
        expect(self.page.get_by_text("下载未开始", exact=False)).to_have_count(0)
        expect(self.page.locator("summary")).not_to_contain_text("有未保存的进度")
        self.check("05:00", 0)

    def test_unreadable_startup_without_edits_does_not_offer_empty_recovery(self):
        self.temporarily_isolate_existing_save()
        self.page.evaluate("reconnect(); window.dispatchEvent(new Event('focus'))")
        self.check("24:50", 0)
        self.open_backup()
        expect(self.page.get_by_role("button", name="导出未保存进度")).to_have_count(0)

    def test_undo_restores_previous_totals_and_pauses_at_confirmation(self):
        self.open_backup()
        old = self.download()
        self.click("开始")
        self.clock.fast_forward(60_000)
        self.click("重来")
        self.clock.fast_forward(10_000)
        self.page.get_by_role("slider", name="专注时长").press("ArrowRight")
        self.select(old)
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
        self.clock.fast_forward(2_750)
        self.click("确认恢复")
        self.check("01:00", 0)
        self.assertEqual(json.loads(self.download())["session"], json.loads(old)["session"])
        self.open_backup()
        self.clock.fast_forward(120_000)
        self.open_backup()
        self.click("撤销恢复")
        self.check("00:48", 1)
        self.check_today(1, 1)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")
        expect(self.page.get_by_role("slider", name="专注时长")).to_have_value("2")
        expect(self.page.get_by_role("button", name="选择备份")).to_be_focused()
        expect(self.page.get_by_role("button", name="撤销恢复")).to_have_count(0)
        self.page.reload()
        self.check("00:48", 1)
        self.click("继续")
        self.clock.fast_forward(47_250)
        self.check("00:00", 2)
        self.check_today(2, 2)

    def test_undo_does_not_override_a_missed_change_from_another_tab(self):
        self.page.add_init_script("""for (const name of ['storage', 'focus', 'visibilitychange']) {
            window.addEventListener(name, e => e.stopImmediatePropagation(), true);
        }""")
        self.page.reload()
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        self.select(raw)
        self.click("确认恢复")
        undo = self.page.get_by_role("button", name="撤销恢复")
        expect(undo).to_be_visible()
        other = self.page.context.new_page()
        other.goto(BASE)
        other.get_by_role("button", name="开始", exact=True).click()
        saved = other.evaluate("localStorage.getItem('pomodoro:v1')")
        undo.click()
        expect(self.page.get_by_role("status")).to_have_text("专注中")
        expect(undo).to_have_count(0)
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)

    def test_preview_must_be_renewed_after_a_pause_was_replaced_with_equal_time(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.click("暂停")
        other = self.miss_storage_events()
        self.open_backup()
        changed = json.loads(self.download())
        changed["session"]["durations"]["focus"] = 30
        self.select(json.dumps(changed).encode())
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
        saved = self.replace_pause_with_same_time(other)
        self.click("确认恢复")
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.click("重新预览")
        self.click("确认恢复")
        self.assertEqual(json.loads(self.download())["session"], changed["session"])
        self.click("撤销恢复")
        self.assertEqual(json.loads(self.download())["session"], json.loads(saved))

    def test_undo_cannot_replace_a_new_pause_with_the_same_remainder(self):
        self.click("开始")
        self.clock.fast_forward(12_789)
        self.click("暂停")
        self.open_backup()
        raw = self.download()
        self.click("重置")
        other = self.miss_storage_events()
        self.open_backup()
        self.select(raw)
        self.click("确认恢复")
        expect(self.page.get_by_role("button", name="撤销恢复")).to_be_visible()
        saved = self.replace_pause_with_same_time(other)
        self.click("撤销恢复")
        self.assertEqual(other.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.check("00:48", 0)
        expect(self.page.get_by_text("未撤销恢复", exact=False)).to_be_visible()
        expect(self.page.get_by_role("button", name="撤销恢复")).to_have_count(0)

    def replace_pause_with_same_time(self, other):
        saved = "localStorage.getItem('pomodoro:v1')"
        checkpoint = "JSON.parse(localStorage.getItem('pomodoro:checkpoint')).runId"
        expect(other.get_by_role("status")).to_have_text("专注已暂停")
        before, original = other.evaluate(saved), other.evaluate(checkpoint)
        other.get_by_role("button", name="继续").click()
        other.get_by_role("button", name="暂停").click()
        self.assertNotEqual(other.evaluate(checkpoint), original)
        self.assertEqual(other.evaluate(saved), before)
        return before

    def test_undo_only_while_unchanged_and_not_after_reload(self):
        self.open_backup()
        raw = self.download()
        undo = self.page.get_by_role("button", name="撤销恢复")
        for action in ("edit", "reload"):
            self.click("恢复默认时长")
            self.select(raw)
            self.click("确认恢复")
            expect(undo).to_be_visible()
            if action == "edit":
                slider = self.page.get_by_role("slider", name="专注时长")
                slider.press("ArrowRight")
                expect(undo).to_have_count(0)
                expect(slider).to_be_focused()
                slider.press("ArrowLeft")
            else:
                self.page.reload()
                self.open_backup()
            self.check("01:00", 0)
            expect(undo).to_have_count(0)

    def test_undo_removed_by_remote_edit_keeps_keyboard_in_backup_without_opening_picker(self):
        choosers = []
        self.page.on("filechooser", lambda dialog: choosers.append(dialog))
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        self.select(raw)
        self.click("确认恢复")
        other = self.page.context.new_page()
        other.goto(BASE)
        undo = self.page.get_by_role("button", name="撤销恢复")
        undo.focus()
        self.page.keyboard.down("Space")
        other.get_by_role("slider", name="专注时长").press("ArrowRight")
        expect(undo).to_have_count(0)
        self.page.keyboard.up("Space")
        expect(self.page.get_by_role("button", name="选择备份")).to_be_focused()
        self.check("02:00", 0)
        self.assertEqual(choosers, [])

    def test_held_escape_closes_only_the_export_above_a_paste_draft(self):
        self.check_held_escape(preview=False)

    def test_held_escape_closes_only_the_export_above_a_restore_preview(self):
        self.check_held_escape(preview=True)

    def check_held_escape(self, preview):
        self.open_backup()
        raw = self.download().decode()
        self.click("粘贴备份")
        draft = self.page.get_by_role("textbox", name="粘贴备份内容")
        draft.fill(raw)
        draft.evaluate("el => el.setSelectionRange(10, 36, 'backward')")
        if preview:
            self.click("预览备份")
            confirm = self.page.get_by_role("button", name="确认恢复")
            expect(confirm).to_be_visible()
        self.page.evaluate("() => { URL.createObjectURL = () => { throw new Error('blocked'); }; }")
        self.click("导出备份")
        text = self.page.get_by_role("textbox", name="备份内容", exact=True)
        expect(text).to_be_focused()
        self.page.keyboard.down("Escape")
        expect(text).to_have_count(0)
        self.page.keyboard.down("Escape")
        self.page.keyboard.up("Escape")
        if preview:
            expect(confirm).to_be_visible()
            expect(self.page.get_by_role("button", name="导出备份")).to_be_focused()
        else:
            expect(draft).to_be_focused()
            expect(draft).to_have_value(raw)
            selection = draft.evaluate("el => [el.selectionStart, el.selectionEnd, el.selectionDirection]")
            self.assertEqual(selection, [10, 36, "backward"])
        self.page.keyboard.press("Escape")
        target = "选择备份" if preview else "粘贴备份"
        expect(self.page.get_by_role("button", name=target)).to_be_focused()

    def test_cancelling_composition_does_not_close_the_paste_draft(self):
        self.open_backup()
        self.click("粘贴备份")
        draft = self.page.get_by_role("textbox", name="粘贴备份内容")
        draft.fill("unfinished")
        self.assertTrue(draft.evaluate("""el => el.dispatchEvent(new KeyboardEvent("keydown", {
            bubbles: true, cancelable: true, isComposing: true, key: "Escape"
        }))"""))
        expect(draft).to_be_focused()
        expect(draft).to_have_value("unfinished")
        self.page.keyboard.press("Escape")
        expect(draft).to_have_count(0)

    def test_held_enter_cannot_overwrite_the_paste_selection_when_closing_an_export(self):
        self.open_backup()
        backup = json.loads(self.download())
        backup["session"]["durations"]["short"] = 11
        text = json.dumps(backup, indent=2)
        self.click("粘贴备份")
        draft = self.page.get_by_role("textbox", name="粘贴备份内容")
        draft.fill(text)
        draft.evaluate("el => el.setSelectionRange(10, 36, 'backward')")
        self.page.evaluate("() => { URL.createObjectURL = () => { throw new Error('blocked'); }; }")
        self.click("导出备份")
        self.page.get_by_role("button", name="收起备份内容").focus()
        self.page.keyboard.down("Enter")
        expect(draft).to_be_focused()
        for _ in range(3):
            self.page.keyboard.down("Enter")
        self.page.keyboard.up("Enter")
        expect(draft).to_have_value(text)
        selection = draft.evaluate("el => [el.selectionStart, el.selectionEnd, el.selectionDirection]")
        self.assertEqual(selection, [10, 36, "backward"])
        self.click("预览备份")
        self.click("确认恢复")
        expect(self.page.get_by_role("spinbutton", name="短休分钟数")).to_have_value("11")

    def test_enter_held_while_opening_the_paste_editor_is_not_a_newline(self):
        self.open_backup()
        self.page.get_by_role("button", name="粘贴备份").focus()
        self.page.keyboard.down("Enter")
        draft = self.page.get_by_role("textbox", name="粘贴备份内容")
        expect(draft).to_be_focused()
        # A composition key belongs to the editor, even while a control key is held.
        self.assertTrue(draft.evaluate("""el => el.dispatchEvent(new KeyboardEvent("keydown", {
            bubbles: true, cancelable: true, isComposing: true, key: "Enter", repeat: true
        }))"""))
        self.page.keyboard.down("Enter")
        self.page.keyboard.up("Enter")
        expect(draft).to_have_value("")
        for _ in range(3):
            self.page.keyboard.down("Enter")
        self.page.keyboard.up("Enter")
        expect(draft).to_have_value("\n\n\n")

    def test_held_enter_does_not_reopen_file_picker_after_confirm_or_undo(self):
        choosers = []
        self.page.on("filechooser", lambda dialog: choosers.append(dialog))
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        self.select(raw)
        for label, display in (("确认恢复", "01:00"), ("撤销恢复", "25:00")):
            self.page.get_by_role("button", name=label).focus()
            self.page.keyboard.down("Enter")
            expect(self.page.get_by_role("button", name="选择备份")).to_be_focused()
            self.page.keyboard.down("Enter")
            self.page.keyboard.up("Enter")
            self.check(display, 0)
            self.assertEqual(choosers, [])
        with self.page.expect_file_chooser() as info:
            self.page.keyboard.press("Enter")
        info.value.set_files([])
        self.assertEqual(len(choosers), 1)

    def test_failed_undo_keeps_restored_data_and_can_be_retried(self):
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        self.select(raw)
        self.click("确认恢复")
        saved = self.page.evaluate("localStorage.getItem('pomodoro:v1')")
        self.page.evaluate("""() => {
            const original = Storage.prototype.setItem;
            Storage.prototype.setItem = function() {
                Storage.prototype.setItem = original;
                throw new DOMException('full', 'QuotaExceededError');
            };
        }""")
        self.click("撤销恢复")
        expect(self.page.get_by_text("未撤销", exact=False)).to_be_visible()
        self.assertEqual(self.page.evaluate("localStorage.getItem('pomodoro:v1')"), saved)
        self.click("撤销恢复")
        self.check("25:00", 0)

    def test_deadline_before_preview_shows_credit_and_preserves_it_for_undo(self):
        self.open_backup()
        raw = self.download()
        self.click("开始")
        now = self.page.evaluate("Date.now()")
        self.clock.set_system_time(datetime.fromtimestamp(now / 1000 + 61, timezone.utc))
        self.select(raw)
        expect(self.page.get_by_text("当前累计 1 轮", exact=False)).to_be_visible()
        expect(self.page.get_by_text("轮数或时长将减少", exact=False)).to_be_visible()
        self.check_today(1, 1)
        self.click("确认恢复")
        self.check("01:00", 0)
        self.click("撤销恢复")
        self.check("00:00", 1)
        self.clock.fast_forward(60_000)
        self.page.reload()
        self.check_today(1, 1)
        self.check("00:00", 1)

    def test_deadline_while_preview_is_open_prevents_stale_restore(self):
        self.open_backup()
        raw = self.download()
        self.click("开始")
        self.select(raw)
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()
        # The tab wakes with a pending timer callback. The user's click arrives first.
        now = self.page.evaluate("Date.now()")
        self.clock.set_system_time(datetime.fromtimestamp(now / 1000 + 61, timezone.utc))
        self.click("确认恢复")
        expect(self.page.get_by_text("未恢复备份", exact=False)).to_be_visible()
        self.check("00:00", 1)
        self.page.reload()
        self.check_today(1, 1)
        self.check("00:00", 1)

    def start_slow_paste(self):
        self.open_backup()
        raw = self.download()
        self.click("粘贴备份")
        field = self.page.get_by_role("textbox", name="粘贴备份内容")
        field.fill(raw.decode())
        self.page.evaluate("""() => {
            const read = Blob.prototype.text;
            Blob.prototype.text = function() {
                Blob.prototype.text = read;
                return new Promise(resolve => {
                    window.finishPaste = () => read.call(this).then(resolve);
                });
            };
        }""")
        self.click("预览备份")
        self.page.wait_for_function("typeof finishPaste === 'function'")
        return field, raw

    def test_stalled_paste_previews_the_original_text_once_and_rechecks_progress(self):
        self.start_slow_paste()
        self.click("开始")
        self.clock.run_for(1_000)
        self.click("确认恢复")
        self.check("00:59", 0)
        expect(self.page.get_by_role("button", name="重新预览")).to_be_visible()
        self.page.evaluate("finishPaste()")
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        self.click("重新预览")
        self.click("确认恢复")
        self.check("01:00", 0)
        self.click("撤销恢复")
        self.check("00:59", 0)
        expect(self.page.get_by_role("status")).to_have_text("专注已暂停")

    def test_slow_paste_cannot_replace_a_new_draft_with_an_old_preview(self):
        field, raw = self.start_slow_paste()
        newer = json.loads(raw)
        newer["session"]["durations"]["short"] = 8
        draft = json.dumps(newer)
        field.fill(draft)
        self.page.evaluate("finishPaste()")
        expect(field).to_be_focused()
        expect(field).to_have_value(draft)
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        self.click("预览备份")
        expect(self.page.get_by_text("短休 8 分钟", exact=True)).to_be_visible()
        self.click("取消")
        expect(self.page.get_by_role("slider", name="短休时长")).to_have_value("5")

    def test_blocked_export_cancels_a_slow_preview_without_losing_the_draft(self):
        draft, raw = self.start_slow_paste()
        self.page.evaluate("() => { URL.createObjectURL = () => { throw new Error('denied'); }; }")
        self.click("导出备份")
        self.page.evaluate("finishPaste()")
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        self.click("收起备份内容")
        expect(draft).to_be_focused()
        expect(draft).to_have_value(raw.decode())
        draft.press("Escape")
        expect(self.page.get_by_role("button", name="粘贴备份")).to_be_focused()
        self.click("粘贴备份")
        expect(draft).to_have_value("")
        draft.fill(raw.decode())
        self.click("导出备份")
        self.open_backup()
        self.open_backup()
        self.click("粘贴备份")
        expect(draft).to_have_value("")

    def test_slow_paste_does_not_pull_focus_away_from_the_timer(self):
        self.page.set_viewport_size({"width": 375, "height": 667})
        self.start_slow_paste()
        start = self.page.get_by_role("button", name="开始", exact=True)
        start.focus()
        start.evaluate("button => button.scrollIntoView({block: 'center'})")
        before = self.page.evaluate("scrollY")
        self.page.evaluate("finishPaste()")
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(1)
        expect(start).to_be_focused()
        self.assertEqual(self.page.evaluate("scrollY"), before)
        self.check("01:00", 0)

    def begin_slow_file(self, raw):
        self.page.evaluate("""() => {
            delete window.finishRead;
            const read = File.prototype.text;
            File.prototype.text = function() {
                File.prototype.text = read;
                return new Promise(resolve => {
                    window.finishRead = () => read.call(this).then(resolve);
                });
            };
        }""")
        choose = self.page.get_by_role("button", name="选择备份")
        choose.focus()
        self.select(raw)
        self.page.wait_for_function("typeof finishRead === 'function'")
        return choose

    def test_escape_while_reading_a_file_preserves_the_paste_draft_and_selection(self):
        self.open_backup()
        raw = self.download()
        self.click("粘贴备份")
        paste = self.page.get_by_role("textbox", name="粘贴备份内容")
        paste.fill(raw.decode())
        paste.evaluate("el => el.setSelectionRange(10, 36, 'backward')")
        choose = self.begin_slow_file(raw)
        self.clock.run_for(600)
        expect(self.page.get_by_text("正在读取备份文件", exact=False)).to_be_visible()
        self.page.keyboard.down("Escape")
        self.page.keyboard.down("Escape")
        self.page.keyboard.up("Escape")
        self.page.evaluate("finishRead()")
        self.clock.run_for(100)
        expect(choose).to_be_focused()
        expect(paste).to_have_value(raw.decode())
        self.assertEqual(paste.evaluate("el => [el.selectionStart, el.selectionEnd, el.selectionDirection]"),
                         [10, 36, "backward"])
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        self.click("预览备份")
        expect(self.page.get_by_role("button", name="确认恢复")).to_be_visible()

    def test_escape_before_slow_file_feedback_cancels_the_preview(self):
        self.open_backup()
        raw = self.download()
        self.click("开始")
        choose = self.begin_slow_file(raw)
        expect(self.page.get_by_role("button", name="取消读取")).to_have_count(0)
        choose.press("Escape")
        self.clock.run_for(700)
        expect(self.page.get_by_role("button", name="取消读取")).to_have_count(0)
        self.page.evaluate("finishRead()")
        self.clock.run_for(1_300)
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        self.check("00:58", 0)

    def test_cancel_file_ignores_timeout_and_allows_a_new_selection(self):
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        choose = self.begin_slow_file(raw)
        self.clock.run_for(600)
        cancel = self.page.get_by_role("button", name="取消读取")
        expect(cancel).to_be_visible()
        cancel.press("Space")
        expect(choose).to_be_focused()
        expect(cancel).to_have_count(0)
        self.clock.run_for(8_000)
        expect(self.page.get_by_text("浏览器无法读取文件", exact=False)).to_have_count(0)
        self.select(raw)
        self.click("确认恢复")
        self.page.evaluate("finishRead()")
        self.clock.run_for(100)
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)
        self.check("01:00", 0)
        self.click("撤销恢复")
        self.check("25:00", 0)

    def test_slow_file_feedback_does_not_pull_the_user_back_from_the_timer(self):
        self.page.set_viewport_size({"width": 360, "height": 480})
        self.open_backup()
        raw = self.download()
        self.begin_slow_file(raw)
        start = self.page.get_by_role("button", name="开始", exact=True)
        start.focus()
        start.evaluate("el => el.scrollIntoView({block: 'center'})")
        before = self.page.evaluate("scrollY")
        self.clock.run_for(600)
        expect(self.page.get_by_role("button", name="取消读取")).to_have_count(1)
        self.page.evaluate("finishRead()")
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(1)
        expect(start).to_be_focused()
        self.assertEqual(self.page.evaluate("scrollY"), before)
        self.check("01:00", 0)

    def test_scrolling_back_to_the_timer_while_reading_keeps_the_timer_in_view(self):
        self.page.set_viewport_size({"width": 340, "height": 480})
        self.open_backup()
        choose = self.begin_slow_file(self.download())
        self.page.evaluate("window.scrollTo(0, 0)")
        expect(choose).to_be_focused()
        expect(self.page.locator("details")).not_to_be_in_viewport()
        self.clock.run_for(650)
        expect(self.page.get_by_role("button", name="取消读取")).to_have_count(1)
        self.assertEqual(self.page.evaluate("scrollY"), 0)
        self.page.evaluate("finishRead()")
        expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(1)
        self.assertEqual(self.page.evaluate("scrollY"), 0)
        expect(self.page.get_by_role("timer")).to_be_in_viewport()

    def test_slow_file_cannot_replace_a_newer_selection_or_reopen_a_preview(self):
        self.open_backup()
        raw = self.download()
        for close in (False, True):
            self.page.evaluate("""() => {
                const read = File.prototype.text;
                File.prototype.text = function() {
                    File.prototype.text = read;
                    return new Promise(resolve => {
                        window.finishRead = () => read.call(this).then(resolve);
                    });
                };
            }""")
            self.select(raw)
            if close:
                self.open_backup()
                expect(self.page.locator("details")).not_to_have_attribute("open", "")
            else:
                self.select(b"{}")
                expect(self.page.get_by_text("无法读取这份备份", exact=False)).to_be_visible()
            self.page.evaluate("window.finishRead()")
            self.clock.run_for(100)
            if close:
                self.open_backup()
            expect(self.page.get_by_role("button", name="确认恢复")).to_have_count(0)

    def test_keyboard_can_exit_restore_preview_without_losing_focus(self):
        # Keep Playwright's native dialog interception active between key presses.
        # Chromium can otherwise cancel a dialog while interception is being re-enabled.
        choosers = []
        self.page.on("filechooser", lambda dialog: choosers.append(dialog))
        self.open_backup()
        raw = self.download()
        self.click("恢复默认时长")
        choose = self.page.get_by_role("button", name="选择备份")
        cancel = self.page.get_by_role("button", name="取消")
        confirm = self.page.get_by_role("button", name="确认恢复")
        choose.focus()
        for action in ("escape", "cancel", "confirm"):
            with self.page.expect_file_chooser() as info:
                self.page.keyboard.press("Enter")
            info.value.set_files({"name": "timer.json", "mimeType": "application/json", "buffer": raw})
            expect(confirm).to_be_visible()
            self.page.keyboard.press("Tab")
            expect(cancel).to_be_focused()
            if action == "confirm":
                self.page.keyboard.press("Tab")
                expect(confirm).to_be_focused()
            self.page.keyboard.press("Escape" if action == "escape" else "Enter")
            expect(confirm).to_have_count(0)
            expect(choose).to_be_focused()
            self.check("01:00" if action == "confirm" else "25:00", 0)
        self.assertEqual(len(choosers), 3)


if __name__ == "__main__":
    unittest.main()
