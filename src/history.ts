export type FocusDay = { day: string; rounds: number; minutes: number };
export type Totals = {
  rounds: number;
  daily?: FocusDay; // Keep the v1 field for the most recent completion date.
  history?: FocusDay[];
};

const DAYS = 7;

export function dayKey(date: Date) {
  return `${date.getFullYear()}-${date.getMonth() + 1}-${date.getDate()}`;
}

function validDay(entry: FocusDay | undefined, available: number): entry is FocusDay {
  if (!entry || typeof entry.day !== "string" ||
      !Number.isSafeInteger(entry.rounds) || entry.rounds < 1 || entry.rounds > available ||
      !Number.isSafeInteger(entry.minutes) || entry.minutes < entry.rounds ||
      entry.minutes > entry.rounds * 60) return false;
  const [year, month, day] = entry.day.split("-").map(Number);
  return year >= 1000 && dayKey(new Date(year, month - 1, day)) === entry.day;
}

function pack(rounds: number, [daily, ...history]: FocusDay[]): Totals {
  return { rounds, daily, history: history.length ? history : undefined };
}

export function restoreTotals(saved?: Totals): Totals {
  const rounds = saved && Number.isSafeInteger(saved.rounds) && saved.rounds >= 0 ? saved.rounds : 0;
  const history = Array.isArray(saved?.history) ? saved.history : [];
  const days: FocusDay[] = [];
  let available = rounds;
  for (const entry of [saved?.daily, ...history]) {
    if (!validDay(entry, available) || days.some((other) => other.day === entry.day)) continue;
    days.push({ day: entry.day, rounds: entry.rounds, minutes: entry.minutes });
    available -= entry.rounds;
    if (days.length === DAYS) break;
  }
  return pack(rounds, days);
}

export function recorded({ daily, history }: Totals): FocusDay[] {
  return daily ? [daily, ...(history ?? [])] : [];
}

export function creditFocus(totals: Totals, deadline: number, minutes: number): Totals {
  const day = dayKey(new Date(deadline));
  const records = recorded(totals);
  const previous = records.find((d) => d.day === day);
  const completed = {
    day, rounds: (previous?.rounds ?? 0) + 1, minutes: (previous?.minutes ?? 0) + minutes,
  };
  const older = records.filter((d) => d.day !== day).slice(0, DAYS - 1);
  return pack(totals.rounds + 1, [completed, ...older]);
}

export function recentDays(today: string, totals: Totals): FocusDay[] {
  const [year, month, day] = today.split("-").map(Number);
  const date = new Date(year, month - 1, day);
  const records = recorded(totals);
  return Array.from({ length: DAYS }, () => {
    const day = dayKey(date);
    // Calendar days can span 23 or 25 hours when local daylight saving changes.
    date.setDate(date.getDate() - 1);
    return recordOn(records, day);
  });
}

function recordOn(records: FocusDay[], day: string) {
  return records.find((entry) => entry.day === day) ?? { day, rounds: 0, minutes: 0 };
}

export function sumDays(days: FocusDay[]) {
  return {
    rounds: days.reduce((total, day) => total + day.rounds, 0),
    minutes: days.reduce((total, day) => total + day.minutes, 0),
  };
}

// The seven retained records may span more than the seven visible calendar days.
export function previewHistory(week: FocusDay[], current: Totals, incoming: Totals) {
  const records = recorded(incoming);
  const next = week.map(({ day }) => recordOn(records, day));
  const reduced = recorded(current)
    .map(before => ({ before, after: records.find(entry => entry.day === before.day) }))
    .filter(({ before, after }) => !after || after.rounds < before.rounds || after.minutes < before.minutes);
  const recentDates = new Set(week.map(entry => entry.day));
  return {
    today: next[0], ...sumDays(next),
    recent: reduced.filter(({ before }) => recentDates.has(before.day)),
    outside: reduced.filter(({ before }) => !recentDates.has(before.day)),
  };
}
