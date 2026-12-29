import { Fragment, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type Ref } from "react";
import { flushSync } from "react-dom";
import {
  createBackup, MAX_BACKUP_BYTES, readBackup, type Backup, type RestorePoint, type RestoreResult, type RestoreSnapshot,
} from "../backup";
import { downloadFile } from "../download";
import { previewHistory, type FocusDay, type Totals } from "../history";
import { useFocusFallback } from "../hooks/useFocusFallback";
import { formatTime, MODES, MODE_NAMES, type Session } from "../session";
import type { SaveStatus } from "../storage";
import { Button } from "./Button";
import { OfflineStatus } from "./OfflineStatus";

interface Props {
  ref: Ref<() => void>;
  totals: Totals;
  saveStatus: SaveStatus;
  week: FocusDay[];
  sessionForExport: () => Session;
  snapshot: string;
  reviewSnapshot: () => RestoreSnapshot;
  applyBackup: (next: Session, expected: RestoreSnapshot, temporary?: boolean) => RestoreResult;
  recovery: Backup | null;
  dismissRecovery: () => void;
}

type Transfer = { kind: "download" | "copy"; text: string; fromRecovery: Backup | null };
// After a conflict retain the validated backup without a confirmation token.
// Only an explicit new preview may bind it to the latest session.
type Proposal = ({ backup: Backup; before: RestoreSnapshot } | { retry: Backup }) & { offerTemporary?: boolean };
const textArea = "w-full min-w-0 p-2 type-mono bg-[var(--color-surface)] border border-[var(--color-border)] rounded-[var(--radius-input)]";

function changedDuration({ timer, durations }: Session) {
  return timer.durationMs !== durations[timer.mode] * 60_000 ? timer.mode : null;
}

function BackupDurations({ session }: { session: Session }) {
  const changed = changedDuration(session);
  return (
    <p className="flex flex-wrap gap-x-1 max-[22rem]:justify-between">
      {MODES.map((mode, index) => (
        <Fragment key={mode}>
          {index > 0 && <span className="max-[22rem]:hidden"> · </span>}
          <span className="inline-block">
            {mode === changed && "下轮"}{MODE_NAMES[mode]} {session.durations[mode]} 分钟
          </span>
        </Fragment>
      ))}
    </p>
  );
}

function ReducedDays({ days, recent = false }: { days: ReturnType<typeof previewHistory>["recent"]; recent?: boolean }) {
  if (!days.length) return null;
  return (
    <div>
      <p className="font-medium">{recent
        ? `恢复后，近 7 天中有 ${days.length} 天的专注轮数或时长将减少。`
        : "近 7 天以外，以下日期的记录会减少或缺失。"}</p>
      <ul className="grid gap-1">
        {days.map(({ before, after }) => {
          const [, month, date] = before.day.split("-");
          return (
            <li key={before.day}>
              {recent ? `${month}月${date}日` : before.day} 原有 {before.rounds} 轮 · {before.minutes} 分钟，
              <span className="inline-block narrow:text-balance">
                {after ? `恢复后 ${after.rounds} 轮 · ${after.minutes} 分钟` : "备份没有这天的明细"}。
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function backupControlDuringEdit(target: EventTarget) {
  if (document.activeElement?.matches("input[type=number]") && target instanceof Element) {
    return target.closest<HTMLElement>("button, summary");
  }
}

function leftBackupPanel(element: HTMLElement | null) {
  // Wheel and touch scrolling can leave focus on the file chooser even
  // though the user has already scrolled back up to the timer.
  const panel = element?.closest("details");
  if (panel && panel.getBoundingClientRect().top >= window.innerHeight) return true;
  const active = document.activeElement;
  return active && active !== document.body && !panel?.contains(active);
}

export function LocalBackup({
  ref, totals, week, saveStatus, sessionForExport, snapshot, reviewSnapshot, applyBackup, recovery, dismissRecovery,
}: Props) {
  const panel = useRef<HTMLDetailsElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const exportButton = useRef<HTMLButtonElement>(null);
  const recoveryButton = useRef<HTMLButtonElement>(null);
  const bindRecovery = useFocusFallback(exportButton, recoveryButton);
  const bindDismiss = useFocusFallback(exportButton);
  const pasteButton = useRef<HTMLButtonElement>(null);
  const showTextButton = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const output = useRef<HTMLTextAreaElement>(null);
  const chooseButton = useRef<HTMLButtonElement>(null);
  const readFeedback = useRef<HTMLDivElement>(null);
  const comparison = useRef<HTMLDivElement>(null);
  const feedback = useRef<HTMLDivElement>(null);
  const undoButton = useFocusFallback(chooseButton);
  const cancelButton = useFocusFallback(chooseButton);
  const selection = useRef<{ notice?: number } | null>(null);
  const [slowFile, setSlowFile] = useState(false);
  const [open, setOpen] = useState(false);
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const preview = proposal && "before" in proposal ? proposal : null;
  const retry = proposal && "retry" in proposal ? proposal.retry : null;
  const [message, setMessage] = useState("");
  const [undo, setUndo] = useState<RestorePoint | null>(null);
  const [transfer, setTransfer] = useState<Transfer | null>(null);
  // An outgoing snapshot must not unmount the incoming draft, even if the
  // user needs the clipboard to save this browser's progress first.
  const [pasting, setPasting] = useState(false);
  const showPaste = pasting && transfer?.kind !== "copy";

  // Reconnecting must not remove a focused page-only action mid-press.
  // A conflict still requires a new preview of the same backup.
  useLayoutEffect(() => {
    if (preview && !preview.offerTemporary && saveStatus === "unavailable") {
      setProposal({ ...preview, offerTemporary: true });
    }
  }, [preview, saveStatus]);

  // Opening from the warning must neither toggle a draft closed nor start a download.
  useImperativeHandle(ref, () => () => {
    if (!panel.current) return;
    panel.current.open = true;
    // Reconnecting can move the unsaved session to the separate recovery export.
    flushSync(() => { reviewSnapshot(); });
    const target = recoveryButton.current ?? exportButton.current;
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "center" });
  }, [reviewSnapshot]);

  // Only the importing tab holds the previous session. Never persist or export it.
  useEffect(() => {
    if (undo && snapshot !== undo.after.value) setUndo(null);
  }, [snapshot, undo]);

  // Focus alone can leave a newly inserted field below the viewport. Reveal
  // it only on a new transfer, without disturbing later edits or selections.
  useLayoutEffect(() => {
    if (transfer?.kind === "download") showTextButton.current?.scrollIntoView({ block: "nearest" });
    if (transfer?.kind !== "copy") return;
    const field = output.current;
    field?.focus({ preventScroll: true });
    field?.select();
    field?.scrollIntoView({ block: "center" });
  }, [transfer]);

  useLayoutEffect(() => {
    if (!showPaste) return;
    input.current?.focus({ preventScroll: true });
    input.current?.scrollIntoView({ block: "center" });
  }, [showPaste]);

  // Keep the result and its next action together. A slow file read should
  // not pull someone back here after they return to the timer.
  useLayoutEffect(() => {
    if (!slowFile && !message && !retry) return;
    const result = slowFile ? readFeedback.current : feedback.current;
    if (!result || leftBackupPanel(result)) return;
    result.scrollIntoView({ block: "nearest" });
  }, [message, proposal, retry, slowFile]);

  // File.text() can still resolve after the user cancels. Invalidate both
  // the result and its delayed notice without touching an existing draft.
  function cancelRead() {
    if (!selection.current) return;
    window.clearTimeout(selection.current.notice);
    selection.current = null;
    setSlowFile(false);
  }

  function download(backup: Backup) {
    cancelRead();
    setMessage("");
    const fromRecovery = backup === recovery ? backup : null;
    const text = JSON.stringify(backup, null, 2);
    // Browsers may silently block downloads. Offer the exact snapshot we tried to save.
    try {
      downloadFile(new Blob([text], { type: "application/json" }), `pomodoro-${backup.createdAt}.json`);
      setTransfer({ kind: "download", text, fromRecovery });
    } catch {
      setTransfer({ kind: "copy", text, fromRecovery });
    }
  }

  function closeTransfer() {
    cancelRead();
    if (showPaste) {
      setPasting(false);
      pasteButton.current?.focus();
    } else {
      setTransfer(null);
      if (!pasting) {
        const target = transfer?.fromRecovery === recovery && recoveryButton.current
          ? recoveryButton.current : exportButton.current;
        target?.focus();
      }
    }
    setMessage("");
  }

  async function choose(source: File | string) {
    cancelRead();
    const request = {
      notice: typeof source === "string" ? undefined : window.setTimeout(() => setSlowFile(true), 500),
    };
    selection.current = request;
    const before = reviewSnapshot();
    setProposal(null);
    setMessage("");
    const backup = await readBackup(source);
    if (request !== selection.current) return;
    cancelRead();
    if (backup === "unreadable") {
      setMessage("浏览器无法读取文件。请复制文件中的完整 JSON 内容，使用「粘贴备份」。");
      return;
    }
    setMessage(backup ? "" : "无法读取这份备份，请检查番茄钟 JSON 内容是否完整。");
    if (backup) {
      if (showPaste && !leftBackupPanel(input.current)) chooseButton.current?.focus();
      setPasting(false);
      setTransfer(null);
      setProposal({ backup, before });
    }
  }

  function closePreview() {
    setProposal(null);
    setMessage("");
    chooseButton.current?.focus();
  }

  function repreview() {
    if (!retry) return;
    setProposal({ backup: retry, before: reviewSnapshot(), offerTemporary: proposal?.offerTemporary });
    setMessage("");
    chooseButton.current?.focus();
  }

  function confirm(temporary: boolean) {
    if (!preview) return;
    const restored = applyBackup(preview.backup.session, preview.before, temporary);
    if (restored === "unavailable") {
      setProposal({ ...preview, offerTemporary: true });
      setMessage("本机存储不可用，未恢复备份。可以重试或仅在本页恢复。");
      return;
    }
    if (!restored) {
      setProposal({ retry: preview.backup, offerTemporary: preview.offerTemporary });
      setMessage("");
      return;
    }
    if (restored.after.value !== snapshot) setUndo(restored);
    closePreview();
    setMessage(temporary ? "备份已恢复到本页。刷新或关闭前请导出备份。" : "已恢复时长、进度和专注统计。");
  }

  function undoRestore() {
    if (!undo) return;
    cancelRead();
    const restored = applyBackup(undo.previous, undo.after);
    if (!restored || restored === "unavailable") {
      if (!restored) setUndo(null);
      setMessage("本机进度已变更或存储不可用，未撤销恢复。");
      return;
    }
    setUndo(null);
    setMessage("已撤销恢复，原时长、进度和统计已还原。");
    chooseButton.current?.focus();
  }

  const incoming = preview?.backup.session;
  // A file dialog can return to a button at the very bottom of the viewport.
  // Reveal the comparison once and keep that keyboard focus in view.
  useLayoutEffect(() => {
    const content = comparison.current;
    if (!incoming || !content || leftBackupPanel(content)) return;
    const { top } = content.getBoundingClientRect();
    const { bottom } = (feedback.current ?? content).getBoundingClientRect();
    if (top < 0 || bottom > window.innerHeight) chooseButton.current?.scrollIntoView({ block: "start" });
  }, [incoming]);

  const pageOnly = saveStatus === "temporary";
  const offerTemporary = saveStatus !== "saved" || preview?.offerTemporary;
  const stats = incoming && previewHistory(week, totals, incoming.timer);
  const displaced = recovery?.session.timer;
  return (
    <details
      id="local-backup" ref={panel}
      className="w-full compact:col-span-2 mt-r3 pt-r2 border-t border-[var(--color-border)] type-body-sm"
      // Blurring a minute field can move this panel when a save warning changes.
      // Commit after release, before the clicked action reads the new settings.
      onMouseDown={(event) => {
        if (event.button === 0 && backupControlDuringEdit(event.target)) event.preventDefault();
      }}
      onClickCapture={(event) => backupControlDuringEdit(event.target)?.focus({ preventScroll: true })}
      onKeyDown={(event) => {
        // A held Escape must not discard the draft or preview just uncovered.
        if (event.key !== "Escape" || event.repeat || event.nativeEvent.isComposing) return;
        if (selection.current?.notice !== undefined) {
          event.preventDefault();
          cancelRead();
        } else if (showPaste || transfer?.kind === "copy") {
          event.preventDefault();
          closeTransfer();
        } else if (proposal) {
          event.preventDefault();
          closePreview();
        }
      }}
      onToggle={(event) => {
        setOpen(event.currentTarget.open);
        if (!event.currentTarget.open) {
          cancelRead();
          setPasting(false);
          setTransfer(null);
          setProposal(null);
          setMessage("");
        }
      }}
    >
      <summary className="cursor-pointer py-1" onClick={() => { if (!open) reviewSnapshot(); }}>
        <span>本地备份与恢复</span>{recovery && " · 有未保存的进度"}
      </summary>
      {recovery && displaced && (
        <div className="mt-3 grid gap-2">
          <p>本页有未保存的计时或时长设置。刷新或关闭前可单独导出。</p>
          <p>{MODE_NAMES[displaced.mode]} {formatTime(Math.ceil(displaced.remainingMs / 1000))} · 累计 {displaced.rounds} 轮</p>
          <BackupDurations session={recovery.session} />
          {/* A second conflict can replace this pause while Space or the pointer is held. */}
          <div key={JSON.stringify(recovery)} className="flex flex-wrap gap-3">
            <Button ref={bindRecovery} variant="ghost" onClick={() => download(recovery)}>导出未保存进度</Button>
            <button ref={bindDismiss} type="button" className="underline cursor-pointer" onClick={() => {
              dismissRecovery();
              if (transfer?.fromRecovery === recovery) setTransfer(null);
              exportButton.current?.focus();
            }}>忽略</button>
          </div>
        </div>
      )}
      <p className="mt-2 text-[var(--color-text-muted)]">
        文件保存在本机。导出时会保存剩余时间，原计时继续，恢复后保持暂停。
      </p>
      <div data-backup-actions={proposal ? "" : undefined} className="flex flex-wrap gap-2 mt-3 narrow:[&>button]:px-2">
        <Button ref={exportButton} variant="ghost" onClick={() => download(createBackup(sessionForExport()))}>导出备份</Button>
        <Button ref={chooseButton} className="scroll-my-2" variant="ghost" onClick={() => picker.current?.click()}>选择备份</Button>
        {!preview && (
          <button ref={pasteButton} type="button" className="underline cursor-pointer" aria-expanded={showPaste}
            onClick={() => {
              if (showPaste) return closeTransfer();
              cancelRead();
              setProposal(null);
              setMessage("");
              setTransfer(null);
              setPasting(true);
            }}>
            粘贴备份
          </button>
        )}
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
        {slowFile && (
          <div ref={readFeedback} className="mt-3 flex flex-wrap items-center gap-2 scroll-my-2">
            <span>正在读取备份文件…</span>
            <button ref={cancelButton} type="button" className="underline cursor-pointer" onClick={cancelRead}>
              取消读取
            </button>
          </div>
        )}
      </div>
      {transfer?.kind === "download" && (
        <button ref={showTextButton} type="button" className="mt-3 scroll-my-2 underline cursor-pointer"
          onClick={() => {
            cancelRead();
            setTransfer({ ...transfer, kind: "copy" });
          }}>
          下载未开始？查看备份内容
        </button>
      )}
      {transfer?.kind === "copy" && (
        <div className="mt-3 grid justify-items-start gap-2">
          <p>复制本次导出的全部内容，在目标浏览器选择「粘贴备份」。计时变化后请重新导出。</p>
          {pasting && <p>收起后可继续预览已粘贴的备份。</p>}
          <textarea ref={output} readOnly rows={4} className={textArea} aria-label="备份内容" spellCheck={false}
            onFocus={(event) => event.currentTarget.select()} value={transfer.text} />
          <button type="button" className="underline cursor-pointer" onClick={closeTransfer}>收起备份内容</button>
        </div>
      )}
      {pasting && (
        <div hidden={!showPaste} className="mt-3 grid justify-items-start gap-2">
          {/* One extra character ensures a truncated oversized paste still fails validation. */}
          <textarea ref={input} rows={4} className={textArea} aria-label="粘贴备份内容"
            spellCheck={false} autoComplete="off" autoCapitalize="none" autoCorrect="off"
            onChange={() => {
              // A read of the previous draft may still be pending.
              cancelRead();
              setMessage("");
            }}
            maxLength={MAX_BACKUP_BYTES + 1} placeholder="在此粘贴完整的番茄钟 JSON 备份" />
          <Button variant="ghost" onClick={() => {
            if (input.current) void choose(input.current.value);
          }}>预览备份</Button>
        </div>
      )}
      <div aria-live="polite">
        {preview && incoming && stats && (
          <div ref={comparison} className="mt-3 grid gap-2">
            <p>{new Date(preview.backup.createdAt).toLocaleString("zh-CN")} · 累计 {incoming.timer.rounds} 轮</p>
            <p>
              <span className="inline-block narrow:text-balance">今天 {stats.today.rounds} 轮 · {stats.today.minutes} 分钟，</span>
              <span className="inline-block narrow:text-balance">近 7 天 {stats.rounds} 轮 · {stats.minutes} 分钟</span>
            </p>
            <BackupDurations session={incoming} />
            <p>
              {MODE_NAMES[incoming.timer.mode]}{incoming.timer.paused ? "已暂停" : incoming.timer.remainingMs ? "待开始" : "已结束"}
              {" · "}{formatTime(Math.ceil(incoming.timer.remainingMs / 1000))}
              {changedDuration(incoming) && ` · 本轮 ${incoming.timer.durationMs / 60_000} 分钟`}
            </p>
            <ReducedDays days={stats.recent} recent />
            <ReducedDays days={stats.outside} />
            <p>
              {pageOnly ? "恢复将替换本页" : "「确认恢复」将替换本机"}的计时、时长和统计（当前累计 {totals.rounds} 轮
              {incoming.timer.rounds < totals.rounds && `，恢复后少 ${totals.rounds - incoming.timer.rounds} 轮`}）。
              需要保留原记录时，请先导出备份。
            </p>
          </div>
        )}
        <div ref={feedback} className="grid gap-2 scroll-my-2 empty:hidden mt-2">
          {message && <p>{message}</p>}
          {!proposal && undo && undo.after.value === snapshot && (
            <div className="grid justify-items-start gap-2">
              <p>刷新页面或更改计时与时长前可撤销。原先运行中的计时将恢复为暂停。</p>
              <Button ref={undoButton} variant="ghost" onClick={undoRestore}>撤销恢复</Button>
            </div>
          )}
          {preview && offerTemporary && (
            <p>仅在本页恢复不会改动本机存档或其他窗口。刷新或关闭后，本页进度会丢失。</p>
          )}
          {retry && <p>进度已变更，未恢复备份。请重新预览，核对最新进度。</p>}
          {proposal && (
            <div data-backup-actions="" className="flex flex-wrap gap-2 [&>button]:scroll-my-2 narrow:[&>button]:px-2">
              <Button variant="ghost" onClick={closePreview}>取消</Button>
              {retry && <Button autoFocus variant="ghost" onClick={repreview}>重新预览</Button>}
              {preview && !pageOnly && <Button variant="cta" onClick={() => confirm(false)}>确认恢复</Button>}
              {preview && offerTemporary && (
                <Button variant={pageOnly ? "cta" : "ghost"} onClick={() => confirm(true)}>仅在本页恢复</Button>
              )}
            </div>
          )}
        </div>
      </div>
      {/* Late cache results must not push a focused export or a pending confirmation offscreen. */}
      <OfflineStatus open={open} />
    </details>
  );
}
