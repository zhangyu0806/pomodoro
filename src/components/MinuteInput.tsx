import { useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

interface Props {
  label: string;
  minutes: number;
  describedBy?: string;
  onCommit: (minutes: number) => void;
}

export function MinuteInput({ label, minutes, describedBy, onCommit }: Props) {
  const [draft, setDraft] = useState<string | null>(null);
  const firstPress = useRef<{ x: number; y: number } | null>(null);
  // Reset stale drafts before the field can accept input. A passive effect
  // can run after the first keystroke on a freshly loaded page.
  useLayoutEffect(() => setDraft(null), [minutes]);

  return (
    <label className="flex items-center gap-1 type-body-sm text-[var(--color-text-muted)]">
      <input
        type="number"
        inputMode="numeric"
        min={1}
        max={60}
        required
        aria-label={`${label}分钟数`}
        aria-describedby={describedBy}
        value={draft ?? minutes}
        onPointerDown={(event) => {
          firstPress.current = event.button === 0 && document.activeElement !== event.currentTarget
            ? { x: event.clientX, y: event.clientY } : null;
        }}
        onPointerCancel={() => { firstPress.current = null; }}
        onFocus={(event) => {
          if (!firstPress.current) event.currentTarget.select();
        }}
        onClick={(event) => {
          // WebKit collapses a selection made during pointer focus on release.
          // Leave drags and subsequent clicks free to place the caret.
          const start = firstPress.current;
          firstPress.current = null;
          if (start && Math.hypot(event.clientX - start.x, event.clientY - start.y) < 4) {
            event.currentTarget.select();
          }
        }}
        onChange={(event) => setDraft(event.currentTarget.value)}
        onKeyDown={(event) => {
          // Let the input method confirm or cancel its own pending digits.
          if (event.nativeEvent.isComposing) return;
          if (event.key === "Escape") setDraft(null);
          if (event.key === "Enter" && event.currentTarget.reportValidity()) event.currentTarget.blur();
        }}
        onBlur={(event) => {
          firstPress.current = null;
          const input = event.currentTarget;
          if (draft !== null && input.validity.valid && input.valueAsNumber !== minutes) {
            // A single tap can leave this field and export before React flushes the edit.
            // Keep the pressed control under the pointer if the settings wrap on blur.
            // Firefox can move focus before the control matches :active.
            const next = event.relatedTarget;
            const pressed = document.querySelector("button:active, summary:active") ??
              (next instanceof Element ? next.closest("button, summary") : null);
            const top = pressed?.getBoundingClientRect().top;
            flushSync(() => onCommit(input.valueAsNumber));
            if (pressed?.isConnected && top !== undefined) {
              const shift = pressed.getBoundingClientRect().top - top;
              if (shift) window.scrollBy({ top: shift, behavior: "instant" });
            }
          }
          setDraft(null);
        }}
        className="w-12 py-1 px-1 tabular-nums text-base text-center text-[var(--color-text)] bg-[var(--color-surface)] border-[1.5px] border-[var(--color-border)] rounded-[var(--radius-input)] focus:border-[var(--color-accent)] focus:outline-[var(--color-focus-ring)]"
      />
      分钟
    </label>
  );
}
