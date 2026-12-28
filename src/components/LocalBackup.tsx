import { useEffect, useRef, useState } from "react";
import { createBackup, readBackup, type Backup, type RestorePoint } from "../backup";
import { downloadFile } from "../download";
import { formatTime, MODE_NAMES, type Session } from "../session";
import { Button } from "./Button";
import { OfflineStatus } from "./OfflineStatus";

interface Props {
  rounds: number;
  sessionForExport: () => Session;
  snapshot: string;
  applyBackup: (next: Session, expected: string) => RestorePoint | null;
}

function download(session: Session) {
  const backup = createBackup(session);
  const blob = new Blob([JSON.stringify(backup, null, 2)], { type: "application/json" });
  downloadFile(blob, `pomodoro-${backup.createdAt}.json`);
}

export function LocalBackup({ rounds, sessionForExport, snapshot, applyBackup }: Props) {
  const picker = useRef<HTMLInputElement>(null);
  const chooseButton = useRef<HTMLButtonElement>(null);
  const selection = useRef(0);
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<{ backup: Backup; before: string } | null>(null);
  const [message, setMessage] = useState("");
  const [undo, setUndo] = useState<RestorePoint | null>(null);

  // Only the importing tab holds the previous session. Never persist or export it.
  useEffect(() => {
    if (undo && snapshot !== undo.after) setUndo(null);
  }, [snapshot, undo]);

  async function choose(file: File) {
    const request = ++selection.current;
    setPreview(null);
    setMessage("");
    const backup = await readBackup(file);
    if (request !== selection.current) return;
    setMessage(backup ? "" : "无法读取这份备份，请选择完整的番茄钟 JSON 文件。");
    if (backup) setPreview({ backup, before: snapshot });
  }

  function closePreview() {
    setPreview(null);
    chooseButton.current?.focus();
  }

  function confirm() {
    if (!preview) return;
    const restored = applyBackup(preview.backup.session, preview.before);
    if (restored && restored.after !== snapshot) setUndo(restored);
    closePreview();
    setMessage(restored ? "已恢复时长、进度和专注统计。" : "本机进度已变更或存储不可用，未恢复备份。");
  }

  function undoRestore() {
    if (!undo) return;
    if (!applyBackup(undo.previous, undo.after)) {
      setMessage("本机进度已变更或存储不可用，未撤销恢复。");
      return;
    }
    setUndo(null);
    setMessage("已撤销恢复，原时长、进度和统计已还原。");
    chooseButton.current?.focus();
  }

  const incoming = preview?.backup.session;
  return (
    <details
      className="w-full compact:col-span-2 mt-r3 pt-r2 border-t border-[var(--color-border)] type-body-sm"
      onKeyDown={(event) => {
        if (preview && event.key === "Escape") {
          event.preventDefault();
          closePreview();
        }
      }}
      onToggle={(event) => {
        setOpen(event.currentTarget.open);
        if (!event.currentTarget.open) {
          selection.current++;
          setPreview(null);
          setMessage("");
        }
      }}
    >
      <summary className="cursor-pointer py-1">本地备份与恢复</summary>
      {open && <OfflineStatus />}
      <p className="mt-2 text-[var(--color-text-muted)]">
        文件保存在本机。导出时会保存剩余时间，原计时继续，恢复后保持暂停。
      </p>
      <div className="flex flex-wrap gap-2 mt-3">
        <Button variant="ghost" onClick={() => download(sessionForExport())}>导出备份</Button>
        <Button ref={chooseButton} variant="ghost" onClick={() => picker.current?.click()}>选择备份</Button>
        <input
          hidden ref={picker} type="file" accept=".json,application/json" aria-label="备份文件"
          onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (file) void choose(file);
          }}
        />
      </div>
      <div aria-live="polite">
        {message && <p className="mt-3">{message}</p>}
        {!preview && undo && undo.after === snapshot && (
          <div className="mt-3 grid justify-items-start gap-2">
            <p>刷新页面或更改计时与时长前可撤销。原先运行中的计时将恢复为暂停。</p>
            <Button variant="ghost" onClick={undoRestore}>撤销恢复</Button>
          </div>
        )}
        {preview && incoming && (
          <div className="mt-3 grid gap-2">
            <p>{new Date(preview.backup.createdAt).toLocaleString("zh-CN")} · 累计 {incoming.timer.rounds} 轮</p>
            <p>专注 {incoming.durations.focus} 分钟 · 短休 {incoming.durations.short} 分钟 · 长休 {incoming.durations.long} 分钟</p>
            <p>
              {MODE_NAMES[incoming.timer.mode]}{incoming.timer.paused ? "已暂停" : incoming.timer.remainingMs ? "待开始" : "已结束"}
              {" · "}{formatTime(Math.ceil(incoming.timer.remainingMs / 1000))}
            </p>
            <p>恢复将替换本机的计时、时长和统计（当前累计 {rounds} 轮）。需要保留原记录时，请先导出备份。</p>
            <div className="flex flex-wrap gap-2">
              <Button variant="ghost" onClick={closePreview}>取消</Button>
              <Button variant="cta" onClick={confirm}>确认恢复</Button>
            </div>
          </div>
        )}
      </div>
    </details>
  );
}
