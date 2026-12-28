import { useEffect, useState } from "react";
import { flushSync } from "react-dom";

interface Props {
  label: string;
  minutes: number;
  onCommit: (minutes: number) => void;
}

export function MinuteInput({ label, minutes, onCommit }: Props) {
  const [draft, setDraft] = useState<string | null>(null);
  // A slider change or a newer setting from another tab supersedes the draft.
  useEffect(() => setDraft(null), [minutes]);

  return (
    <label className="flex items-center gap-1 type-body-sm text-[var(--color-text-muted)]">
      <input
        type="number"
        inputMode="numeric"
        min={1}
        max={60}
        required
        aria-label={`${label}分钟数`}
        value={draft ?? minutes}
        onFocus={(event) => event.currentTarget.select()}
        onChange={(event) => setDraft(event.currentTarget.value)}
        onKeyDown={(event) => {
          if (event.key === "Escape") setDraft(null);
          if (event.key === "Enter" && event.currentTarget.reportValidity()) event.currentTarget.blur();
        }}
        onBlur={(event) => {
          const input = event.currentTarget;
          if (draft !== null && input.validity.valid && input.valueAsNumber !== minutes) {
            // A single tap can leave this field and export before React flushes the edit.
            // Keep the pressed control under the pointer if the settings wrap on blur.
            const pressed = document.querySelector("button:active, summary:active");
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
