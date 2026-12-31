import { useEffect, useLayoutEffect, useRef, type HTMLAttributes, type KeyboardEvent } from "react";
import { flushSync } from "react-dom";
import { Button } from "./components/Button";
import { CompletionReturn } from "./components/CompletionReturn";
import { FocusHistory } from "./components/FocusHistory";
import { LocalBackup } from "./components/LocalBackup";
import { MinuteInput } from "./components/MinuteInput";
import { dayKey } from "./history";
import { useFocusFallback } from "./hooks/useFocusFallback";
import { usePreset } from "./hooks/usePreset";
import { useTimer } from "./hooks/useTimer";
import { formatTime, MODES, MODE_NAMES, type Mode } from "./session";
import { FILE_SYNC_MS } from "./storage";

const hintStyle = "type-label [--tracking-wide:var(--tracking-normal)] tabular-nums text-[var(--color-text-muted)] text-center";

function unfocusedFileControl(event: KeyboardEvent) {
  if (location.protocol !== "file:" || !event.isTrusted || event.defaultPrevented || event.repeat ||
      event.nativeEvent.isComposing || event.altKey || event.ctrlKey || event.metaKey ||
      (event.key !== " " && event.key !== "Enter")) return;
  // After switching file windows Firefox can still send keys to the active
  // element without giving it :focus.
  const control = event.target;
  if (!(control instanceof HTMLElement) || !control.matches("button, summary") ||
      control !== document.activeElement || control.matches(":focus") ||
      document.visibilityState !== "visible" || !document.hasFocus()) return;
  return control;
}

function FinishTime({ deadline, today }: { deadline: number; today: string }) {
  const end = new Date(deadline);
  const hours = String(end.getHours()).padStart(2, "0");
  const minutes = String(end.getMinutes()).padStart(2, "0");
  return (
    <time id="finish-time" dateTime={end.toISOString()} className={hintStyle}>
      {dayKey(end) === today ? "" : "明天"}约 {hours}:{minutes} 结束
    </time>
  );
}

export default function App() {
  const { toggleTheme, theme, syncPreferences } = usePreset();
  const primaryAction = useRef<HTMLButtonElement>(null);
  const timerDisplay = useRef<HTMLDivElement>(null);
  const statusLabel = useRef<HTMLSpanElement>(null);
  const focusDuration = useRef<HTMLInputElement>(null);
  const focusBackup = useRef<(() => void) | null>(null);
  const replayButton = useFocusFallback(primaryAction);
  const defaultsButton = useFocusFallback(focusDuration);
  const {
    mode, totals, running, paused, deadline, runId, savedProgress, durations, switchMode, toggleTimer, setDuration, remaining, progress,
    nextMode, startNext, discarded, undoDiscard, resetDurations, durationChanged, hasCustomDurations, week, saveStatus, announce,
    sessionForExport, snapshot, syncSnapshot, checkFileSession, applyBackup, recovery, dismissRecovery, reviewMinutes, lastStart,
  } = useTimer();
  const { rounds } = totals;
  const time = formatTime(remaining);
  const finished = remaining === 0;
  const name = MODE_NAMES[mode];
  const status = finished ? (mode === "focus" ? "专注已完成" : `${name}已结束`)
    : running ? `${name}中` : paused ? `${name}已暂停` : name;
  const action = running ? "暂停" : paused ? "继续" : finished ? `开始${MODE_NAMES[nextMode]}` : "开始";
  const title = finished ? status : `${time} ${status}`;
  const finishHint = running ? "finish-time" : undefined;
  const durationHint = (m: Mode) => mode === m && durationChanged ? "next-duration" : undefined;

  const enterFromControl = useRef(false);
  function handleControlKey(event: KeyboardEvent) {
    // Closing an export returns focus to the selected paste draft before
    // Enter is released. Repeats still belong to the original control.
    if (event.key === "Enter" && !event.nativeEvent.isComposing) {
      const onControl = event.target instanceof HTMLElement && event.target.matches("button, summary");
      if (!event.repeat) {
        enterFromControl.current = event.type === "keydown" && onControl;
      } else if (onControl || enterFromControl.current) {
        event.preventDefault();
        return;
      }
    }
    const control = unfocusedFileControl(event);
    if (!control) return;
    // Losing focus while holding Space cancels the click. Read any pause
    // from the other window, but never activate a control on its behalf.
    if (event.type === "keyup") {
      if (event.key === " ") checkFileSession();
      return;
    }
    control.blur();
    // If the other window had focus, the first request can leave focus on
    // the body. Retry once before the browser handles this press.
    for (let attempt = 0; attempt < 2 && control.isConnected && document.activeElement === document.body; attempt++) {
      control.focus({ preventScroll: true });
    }
  }

  // Space and pointer clicks activate on release. Keep focus on the same
  // button, but never turn a held Pause into Start break or Undo into Reset.
  const press = useRef<{
    target: HTMLButtonElement; pointer: boolean; stale?: boolean; start?: Mode; minutes?: number;
    settings?: typeof durations; lastStart?: string | null;
  } | null>(null);
  useLayoutEffect(() => {
    if (press.current) press.current.stale = true;
  }, [mode, action, rounds, deadline, runId, savedProgress]);
  function control(start?: Mode | "defaults"): HTMLAttributes<HTMLButtonElement> {
    // A different window can change the proposed duration without
    // changing the label. Pause and Resume do not use that setting.
    const remember = (target: HTMLButtonElement, pointer: boolean) => {
      if (start === "defaults") {
        press.current = { target, pointer, settings: durations };
        return;
      }
      const minutes = start && (finished ? reviewMinutes(start) : durations[start]);
      press.current = { target, pointer, start, minutes, lastStart: lastStart() };
    };
    return {
      onPointerDown(event) {
        if (event.button === 0) remember(event.currentTarget, true);
      },
      onPointerCancel() { press.current = null; },
      onKeyDown(event) {
        if (event.key !== " " && event.key !== "Enter") return;
        if (event.repeat) return event.preventDefault();
        // Firefox can dispatch the Enter click before React renders the
        // setting just read on keydown. Space waits for keyup.
        if (event.key === "Enter" && finished && start) flushSync(() => remember(event.currentTarget, false));
        else remember(event.currentTarget, false);
      },
      onClickCapture(event) {
        const held = press.current;
        press.current = null;
        if (held?.target !== event.currentTarget || held.pointer !== (event.detail > 0)) return;
        // Defaults replace all three settings, independently of timer changes.
        const original = held.settings;
        if (original) {
          if (MODES.some(m => original[m] !== durations[m])) event.stopPropagation();
        } else if (held.stale || (held.start && held.minutes !== durations[held.start])) {
          event.stopPropagation();
        } else if (held.lastStart !== undefined) {
          const latest = lastStart();
          if (latest && latest !== held.lastStart) {
            event.stopPropagation();
            syncSnapshot();
          }
        }
      },
    };
  }

  function reviewLocalData() {
    syncPreferences();
    return syncSnapshot();
  }

  function handleTimer(replay = false) {
    if (finished && !replay) startNext();
    else toggleTimer();
    if (replay) primaryAction.current?.focus();

    // After editing a duration the button can be visible above the settings
    // while the countdown is offscreen. Only scroll on an explicit local start.
    const display = timerDisplay.current;
    if (!running && display) {
      const bounds = display.getBoundingClientRect();
      if (bounds.top < 0 || bounds.bottom > window.innerHeight) {
        display.scrollIntoView({ block: "center" });
        // On a short screen, centering the clock can hide the Pause button.
        primaryAction.current?.scrollIntoView({ block: "nearest" });
      }
    }
  }

  useLayoutEffect(() => {
    document.title = `${title} · 番茄钟`;
  }, [title]);

  // Keep the idle check on visible files only. A hidden countdown can
  // check the shared timer on an existing tick without another interval.
  const quickChecksUntil = useRef(0);
  const completion = finished ? runId : undefined;
  useEffect(() => {
    if (location.protocol !== "file:") return;
    // Reloaded files can miss storage events. Briefly check the timer more
    // often on opening and after a saved completion, when another window
    // can immediately start the next round. Keep the idle rate afterwards.
    if (!quickChecksUntil.current || (completion && saveStatus === "saved")) {
      quickChecksUntil.current = performance.now() + 2 * FILE_SYNC_MS;
    }
    let interval: number | undefined;
    let followUp: number | undefined;
    function checkAgain() {
      if (performance.now() < quickChecksUntil.current) followUp = window.setTimeout(checkAgain, 500);
      checkFileSession();
    }
    function watch() {
      window.clearInterval(interval);
      window.clearTimeout(followUp);
      if (document.visibilityState === "visible") {
        if (performance.now() < quickChecksUntil.current) followUp = window.setTimeout(checkAgain, 250);
        // Reloaded WebKit files can miss every storage event. Check the
        // timer twice per preference check, without polling failed saves
        // more often or adding another timer.
        const checksPerCycle = saveStatus === "saved" ? 2 : 1;
        let checks = 0;
        let lastPreferences = performance.now();
        interval = window.setInterval(() => {
          checkFileSession();
          // A suspended page can miss several intervals before its next tick.
          const now = performance.now();
          if (++checks === checksPerCycle || now - lastPreferences >= FILE_SYNC_MS) {
            checks = 0;
            lastPreferences = now;
            syncPreferences();
          }
        }, FILE_SYNC_MS / checksPerCycle);
      }
    }
    watch();
    document.addEventListener("visibilitychange", watch);
    return () => {
      window.clearInterval(interval);
      window.clearTimeout(followUp);
      document.removeEventListener("visibilitychange", watch);
    };
  }, [checkFileSession, syncPreferences, completion, saveStatus]);

  return (
    <div className="@container min-h-screen bg-[var(--color-bg)] text-[var(--color-text)]"
      onKeyDownCapture={handleControlKey} onKeyUpCapture={handleControlKey}>
      <header className="flex items-center gap-3 px-6 py-4 narrow:gap-2 narrow:px-2 narrow:py-1 border-b-[1.5px] border-[var(--color-border)]">
        <span className="type-h3">番茄钟</span>
        <span className="type-label text-[var(--color-text-muted)] narrow:hidden">FOCUS TIMER</span>
        <Button variant="ghost" onClick={toggleTheme} className="ml-auto narrow:px-1.5 narrow:py-1">
          {theme === "light" ? "切到暗色" : "切到亮色"}
        </Button>
      </header>

      <main className="max-w-[34rem] mx-auto px-6 narrow:px-2 py-section-md [@media(max-height:42rem)]:py-r3 narrow:py-r2 flex flex-col items-center compact:grid compact:grid-cols-[12rem_1fr] compact:gap-x-r3 compact:justify-items-center">
        <div className="flex border-[1.5px] border-[var(--color-border)] rounded-[var(--radius-button)] overflow-hidden mb-8 [@media(min-height:36rem)]:mb-section-sm narrow:mb-r2 compact:mb-0">
          {MODES.map((m) => (
            <button
              key={m}
              {...control()}
              onClick={() => { if (mode !== m) switchMode(m); }}
              aria-pressed={mode === m}
              className={
                "px-5 py-2 narrow:px-2 narrow:py-1 type-body-sm transition-none " +
                (mode === m
                  ? "bg-[var(--color-accent)] text-[var(--color-accent-fg)]"
                  : "bg-transparent text-[var(--color-text-muted)] hover:text-[var(--color-text)]")
              }
            >
              {MODE_NAMES[m]}
            </button>
          ))}
        </div>

        <div
          className="timer-ring @container relative grid place-items-center w-[clamp(10rem,46svh,16rem)] max-w-full aspect-square rounded-[var(--radius-full)] mb-section-sm [@media(max-height:42rem)]:mb-r3 narrow:mb-r2 compact:row-[1/4] compact:col-start-1 compact:w-48 compact:[--text-4xl:var(--text-3xl)]"
          style={{
            background: `conic-gradient(var(--color-accent) ${progress * 360}deg, var(--color-surface-raised, var(--color-border)) 0deg)`,
          }}
        >
          <div ref={timerDisplay} className="grid content-center place-items-center gap-y-px @min-[12rem]:gap-y-1 size-[87.5%] rounded-[var(--radius-full)] bg-[var(--color-surface)]">
            {deadline !== null ? <FinishTime deadline={deadline} today={week[0].day} /> : (
              <span id="next-step" className={hintStyle}>
                {finished ? "建议" : "随后可"}{MODE_NAMES[nextMode]} {durations[nextMode]} 分钟
              </span>
            )}
            <span role="timer" aria-label={`${name}剩余时间`} aria-describedby={finishHint}
              aria-live="off" className="type-display tabular-nums">
              {time}
            </span>
            <span ref={statusLabel} role="status" aria-live={finished ? "off" : "polite"} aria-atomic="true" className="type-label text-[var(--color-text-muted)]">
              {status}
            </span>
            <span aria-live="polite" aria-atomic="true" className="sr-only">
              {finished && announce && `${status}。可以开始${MODE_NAMES[nextMode]}。`}
            </span>
          </div>
        </div>

        {/* Keep the extra Replay button from pushing focused fields down a row at large text sizes. */}
        <div className="flex flex-wrap justify-center gap-3 mb-4 compact:mb-0 narrow:gap-x-1 narrow:[&>button]:px-[4px]">
          <Button {...control(running || paused ? undefined : finished ? nextMode : mode)}
            ref={primaryAction} variant="cta" className="scroll-my-2" aria-describedby={finishHint ?? "next-step"} onClick={() => handleTimer()}>
            {action}
          </Button>
          {finished && (
            <Button {...control(mode)} ref={replayButton} variant="ghost" onClick={() => handleTimer(true)}>
              重来
            </Button>
          )}
          <Button
            {...control()}
            variant="ghost"
            title={discarded ? `找回${MODE_NAMES[discarded.mode]} ${formatTime(Math.ceil(discarded.remainingMs / 1000))}，保持暂停` : undefined}
            onClick={() => {
              if (!discarded) switchMode(mode);
              else if (undoDiscard()) primaryAction.current?.focus();
            }}
          >
            {!discarded ? "重置" : discarded.mode === mode ? "撤销重置" : "撤销切换"}
          </Button>
        </div>

        <FocusHistory
          days={week} totals={totals} saveStatus={saveStatus} onOpen={reviewLocalData}
          hasRecovery={!!recovery} onBackup={() => focusBackup.current?.()}
        />

        <div className="w-full compact:col-span-2 compact:mt-r3 flex flex-wrap items-center justify-between gap-1 pb-2 mb-4 border-b-[1.5px] border-[var(--color-border)]">
          <h2 className="type-h3">时长设置</h2>
          {durationChanged && (
            <span id="next-duration" className="type-body-sm text-[var(--color-text-muted)]">
              下轮{name} {durations[mode]} 分钟
            </span>
          )}
          {/* Committing a duration must not move the backup controls during a click. */}
          {hasCustomDurations && (
            <button
              {...control("defaults")}
              ref={defaultsButton}
              type="button"
              aria-label="恢复默认时长"
              className="type-body-sm min-h-7 underline underline-offset-4 cursor-pointer"
              onClick={() => {
                resetDurations();
                focusDuration.current?.focus();
              }}
            >
              恢复默认
            </button>
          )}
        </div>

        <div className="w-full compact:col-span-2 grid grid-cols-1 gap-4">
          {MODES.map((m) => (
            <div key={m} className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <label htmlFor={`duration-${m}`} className="type-body-sm w-10 narrow:basis-full">{MODE_NAMES[m]}</label>
              <input
                id={`duration-${m}`}
                ref={m === "focus" ? focusDuration : undefined}
                type="range"
                min={1}
                max={60}
                value={durations[m]}
                aria-label={`${MODE_NAMES[m]}时长`}
                aria-valuetext={`${durations[m]} 分钟`}
                aria-describedby={durationHint(m)}
                onChange={(e) => setDuration(m, Number(e.target.value))}
                className="min-w-0 flex-1 accent-[var(--color-accent)]"
              />
              <MinuteInput label={MODE_NAMES[m]} minutes={durations[m]} describedBy={durationHint(m)}
                onCommit={(minutes) => {
                  // A tap on Start or Defaults commits this local edit on blur.
                  const held = press.current;
                  if (held?.pointer && held.start === m) held.minutes = minutes;
                  if (held?.pointer && held.settings) held.settings = { ...held.settings, [m]: minutes };
                  setDuration(m, minutes);
                }} />
            </div>
          ))}
        </div>
        <LocalBackup
          ref={focusBackup}
          totals={totals} week={week} saveStatus={saveStatus} sessionForExport={sessionForExport} snapshot={snapshot}
          reviewSnapshot={reviewLocalData} applyBackup={applyBackup}
          recovery={recovery} dismissRecovery={dismissRecovery}
        />
      </main>
      {finished && announce && <CompletionReturn status={status} label={statusLabel} action={primaryAction} />}
    </div>
  );
}
