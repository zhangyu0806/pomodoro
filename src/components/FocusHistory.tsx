import { useRef, useState } from "react";
import { recorded, sumDays, type FocusDay, type Totals } from "../history";
import { useFocusFallback } from "../hooks/useFocusFallback";
import type { SaveStatus } from "../storage";

interface Props {
  days: FocusDay[];
  totals: Totals;
  saveStatus: SaveStatus;
  hasRecovery: boolean;
  onBackup: () => void;
  onOpen: () => void;
}

function isoDate(day: string) {
  const [year, month, date] = day.split("-");
  return `${year}-${month.padStart(2, "0")}-${date.padStart(2, "0")}`;
}

// Gaps between focus days can leave a whole week empty even when the
// browser still holds records. A clock rollback can also put a day ahead.
function OtherRecords({ days, totals }: Pick<Props, "days" | "totals">) {
  const saved = recorded(totals);
  const outside = saved
    .filter(({ day }) => !days.some(entry => entry.day === day))
    .map(entry => ({ ...entry, day: isoDate(entry.day) }))
    .sort((a, b) => b.day.localeCompare(a.day));
  const undated = totals.rounds - sumDays(saved).rounds;
  return (
    <>
      {outside.length > 0 && (
        <>
          <h3 id="other-dates" className="mt-r3 mb-r2 type-body-sm font-medium">近 7 天以外的记录</h3>
          <ul aria-labelledby="other-dates" className="type-body-sm tabular-nums">
            {outside.map(({ day, rounds, minutes }) => (
              <li key={day} className="flex flex-wrap justify-between gap-x-3 py-2 border-t border-[var(--color-border)]">
                <time dateTime={day}>{day}</time>
                <span>{rounds} 轮 · {minutes} 分钟</span>
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="mt-2 type-body-sm text-[var(--color-text-muted)]">
        {undated > 0 ? `按完成日统计。累计中有 ${undated} 轮没有日期明细。` : "按完成日统计，仅含有日期的记录。"}
      </p>
    </>
  );
}

export function FocusHistory({ days, totals, saveStatus, hasRecovery, onOpen, onBackup }: Props) {
  const [open, setOpen] = useState(false);
  const historyButton = useRef<HTMLButtonElement>(null);
  const shortcut = useFocusFallback(historyButton);
  const unsaved = saveStatus !== "saved";
  const today = days[0];
  const { rounds: count, minutes } = sumDays(days);
  const peak = Math.max(1, ...days.map((day) => day.minutes));

  return (
    <>
      <div className={
        "flex flex-wrap items-center justify-center gap-x-3 gap-y-1 compact:mb-r3 type-body-sm tabular-nums text-[var(--color-text-muted)] " +
        (open ? "mb-r3" : "mb-section-md")
      }>
        <div aria-live="polite" aria-atomic="true" className="w-full text-center empty:sr-only">
          {(unsaved || hasRecovery) && (
            <p role={unsaved ? "note" : undefined}>
              {unsaved && (saveStatus === "temporary" ? "进度仅在本页保留，不会同步。" : "本地存储不可用，进度可能未同步。")}
              {hasRecovery && "本页有未保存的进度。"}
              刷新或关闭前请导出备份。
              <button type="button" ref={shortcut} onClick={onBackup} aria-controls="local-backup"
                className="py-1 underline cursor-pointer text-[var(--color-text)]">查看备份</button>
            </p>
          )}
        </div>
        <span className="narrow:text-center narrow:text-balance">今日专注 {today.rounds} 轮 · {today.minutes} 分钟</span>
        <span>累计 {totals.rounds} 轮</span>
        <button
          ref={historyButton}
          type="button"
          aria-expanded={open}
          aria-controls="focus-history"
          onClick={() => {
            if (!open) onOpen();
            setOpen(!open);
          }}
          className="flex items-center gap-1 py-1 text-[var(--color-text)] hover:text-[var(--color-accent)]"
        >
          近 7 天
          <svg aria-hidden="true" width="12" height="12" viewBox="0 0 12 12" className={open ? "rotate-180" : ""}>
            <path d="M2 4l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.5" />
          </svg>
        </button>
      </div>
      <section id="focus-history" hidden={!open} className="w-full compact:col-span-2 mb-section-sm">
        <table className="w-full type-body-sm tabular-nums">
          <caption className="text-left type-h3 pb-r2">近 7 天共 {count} 轮 · {minutes} 分钟</caption>
          <thead className="text-[var(--color-text-muted)]">
            <tr>
              <th scope="col" className="font-normal text-left pb-2">日期</th>
              <th scope="col" className="font-normal text-right pb-2 whitespace-nowrap">轮数</th>
              <th scope="col" className="font-normal text-right pb-2">专注时长</th>
            </tr>
          </thead>
          <tbody>
            {days.map(({ day, rounds, minutes }, index) => {
              const [, month, date] = day.split("-");
              return (
                <tr key={day} className="border-t border-[var(--color-border)]">
                  <th scope="row" className="font-normal text-left py-2 narrow:text-balance">
                    <time dateTime={isoDate(day)}>
                      {index === 0 ? "今天" : `${month}月${date}日`}
                    </time>
                  </th>
                  <td className="text-right">{rounds}</td>
                  <td className="w-3/5 pl-4 narrow:w-1/2 narrow:pl-0">
                    <div className="flex items-center gap-2">
                      <div aria-hidden="true" className="flex-1 h-1.5 rounded-[var(--radius-full)] bg-[var(--color-border)]">
                        <div className="h-full rounded-[var(--radius-full)] bg-[var(--color-accent)]"
                          style={{ width: `${minutes / peak * 100}%` }} />
                      </div>
                      <span className="min-w-16 text-right">{minutes} 分钟</span>
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {open && <OtherRecords days={days} totals={totals} />}
      </section>
    </>
  );
}
