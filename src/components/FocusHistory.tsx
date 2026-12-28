import { useState } from "react";
import { sumDays, type FocusDay } from "../history";
import type { SaveStatus } from "../storage";

interface Props {
  days: FocusDay[];
  rounds: number;
  saveStatus: SaveStatus;
  onOpen: () => void;
}

export function FocusHistory({ days, rounds, saveStatus, onOpen }: Props) {
  const [open, setOpen] = useState(false);
  const today = days[0];
  const { rounds: count, minutes } = sumDays(days);
  const peak = Math.max(1, ...days.map((day) => day.minutes));

  return (
    <>
      <div className={
        "flex flex-wrap items-center justify-center gap-x-3 gap-y-1 compact:mb-r3 type-body-sm tabular-nums text-[var(--color-text-muted)] " +
        (open ? "mb-r3" : "mb-section-md")
      }>
        <span className="narrow:text-center narrow:text-balance">今日专注 {today.rounds} 轮 · {today.minutes} 分钟</span>
        <span>累计 {rounds} 轮</span>
        <button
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
        <div aria-live="polite" aria-atomic="true" className="w-full text-center empty:sr-only">
          {saveStatus !== "saved" && (
            <p role="note">
              {saveStatus === "temporary" ? "进度仅在本页保留，不会同步。" : "本地存储不可用，进度可能未同步。"}
              刷新或关闭前请导出备份。
            </p>
          )}
        </div>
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
              const [year, month, date] = day.split("-");
              return (
                <tr key={day} className="border-t border-[var(--color-border)]">
                  <th scope="row" className="font-normal text-left py-2 narrow:text-balance">
                    <time dateTime={`${year}-${month.padStart(2, "0")}-${date.padStart(2, "0")}`}>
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
        <p className="mt-2 type-body-sm text-[var(--color-text-muted)]">按完成日统计，仅含有日期的记录。</p>
      </section>
    </>
  );
}
