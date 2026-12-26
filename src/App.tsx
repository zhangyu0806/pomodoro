import { Button } from "./components/Button";
import { usePreset } from "./hooks/usePreset";
import { useTimer, type Mode } from "./hooks/useTimer";

const MODES: Record<Mode, string> = {
  focus: "专注",
  short: "短休",
  long: "长休",
};

function format(total: number): string {
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export default function App() {
  const { toggleTheme, theme } = usePreset();
  const {
    mode, rounds, running, durations, switchMode, toggleTimer, setDuration, remaining, progress,
  } = useTimer();

  return (
    <div className="min-h-screen bg-[var(--color-bg)] text-[var(--color-text)]">
      <header className="flex items-center gap-3 px-6 py-4 border-b-[1.5px] border-[var(--color-border)]">
        <span className="type-h3">番茄钟</span>
        <span className="type-label text-[var(--color-text-muted)]">FOCUS TIMER</span>
        <Button variant="ghost" onClick={toggleTheme} className="ml-auto">
          {theme === "light" ? "切到暗色" : "切到亮色"}
        </Button>
      </header>

      <main className="max-w-[34rem] mx-auto px-6 py-section-md flex flex-col items-center">
        <div className="flex border-[1.5px] border-[var(--color-border)] rounded-[var(--radius-button)] overflow-hidden mb-section-sm">
          {(Object.keys(MODES) as Mode[]).map((m) => (
            <button
              key={m}
              onClick={() => switchMode(m)}
              aria-pressed={mode === m}
              className={
                "px-5 py-2 type-body-sm [transition:background-color_var(--duration-quick)_var(--ease-signature)] " +
                (mode === m
                  ? "bg-[var(--color-accent)] text-[var(--color-accent-fg)]"
                  : "bg-transparent text-[var(--color-text-muted)] hover:text-[var(--color-text)]")
              }
            >
              {MODES[m]}
            </button>
          ))}
        </div>

        <div
          className="relative grid place-items-center w-64 h-64 rounded-[var(--radius-full)] mb-section-sm"
          style={{
            background: `conic-gradient(var(--color-accent) ${progress * 360}deg, var(--color-surface-raised) 0deg)`,
          }}
        >
          <div className="grid place-items-center w-56 h-56 rounded-[var(--radius-full)] bg-[var(--color-surface)]">
            <span className="type-display tabular-nums">{format(remaining)}</span>
            <span className="type-label text-[var(--color-text-muted)] mt-1">{MODES[mode]}</span>
          </div>
        </div>

        <div className="flex gap-3 mb-section-md">
          <Button variant="cta" onClick={toggleTimer}>
            {running ? "暂停" : remaining === 0 ? "重来" : "开始"}
          </Button>
          <Button variant="ghost" onClick={() => switchMode(mode)}>
            重置
          </Button>
        </div>

        <div className="w-full flex items-center justify-between pb-2 mb-4 border-b-[1.5px] border-[var(--color-border)]">
          <span className="type-h3">时长设置</span>
          <span className="type-body-sm text-[var(--color-text-muted)]">
            已完成 {rounds} 个专注
          </span>
        </div>

        <div className="w-full grid gap-4">
          {(Object.keys(MODES) as Mode[]).map((m) => (
            <label key={m} className="flex items-center gap-4">
              <span className="type-body-sm w-12">{MODES[m]}</span>
              <input
                type="range"
                min={1}
                max={60}
                value={durations[m]}
                onChange={(e) => setDuration(m, Number(e.target.value))}
                className="flex-1 accent-[var(--color-accent)]"
              />
              <span className="type-body-sm tabular-nums w-14 text-right text-[var(--color-text-muted)]">
                {durations[m]} 分钟
              </span>
            </label>
          ))}
        </div>
      </main>
    </div>
  );
}
