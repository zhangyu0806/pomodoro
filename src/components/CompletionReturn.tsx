import { useLayoutEffect, useRef, useState, type RefObject } from "react";
import { useFocusFallback } from "../hooks/useFocusFallback";

interface Props {
  status: string;
  label: RefObject<HTMLSpanElement | null>;
  action: RefObject<HTMLButtonElement | null>;
}

function clearPlacement(element: HTMLElement) {
  element.removeAttribute("data-beside");
  element.style.left = "";
  element.style.maxWidth = "";
}

// In a short backup preview both screen edges may contain a decision or
// a day's totals. Use the space beside a visible action without moving it.
function besideBackup(element: HTMLElement, top: number, bottom: number) {
  const viewport = window.visualViewport;
  const left = viewport?.offsetLeft ?? 0;
  const right = left + (viewport?.width ?? document.documentElement.clientWidth);
  for (const button of document.querySelectorAll("[data-backup-actions] > button:last-of-type")) {
    const row = button.getBoundingClientRect();
    if (!row.width || row.top < top || row.bottom > bottom || row.right < left) continue;
    const space = right - row.right - 16;
    if (space < 64) continue;
    element.setAttribute("data-beside", "");
    element.style.left = `${row.right + 8}px`;
    element.style.maxWidth = `${space}px`;
    const height = element.offsetHeight;
    if (height <= row.height + 4 && element.scrollWidth <= element.clientWidth) {
      const center = row.top + (row.height - height) / 2;
      element.style.top = `${Math.max(top, Math.min(bottom - height, center))}px`;
      return true;
    }
  }
  clearPlacement(element);
  return false;
}

// The tab title may be hidden on a phone. Give someone reading history or
// editing settings a way back without moving their focus or scroll position.
export function CompletionReturn({ status, label, action }: Props) {
  const [visible, setVisible] = useState(true);
  const banner = useRef<HTMLDivElement>(null);
  const returnButton = useFocusFallback(action);
  useLayoutEffect(() => {
    const element = banner.current;
    if (!element || !visible) return;
    const viewport = window.visualViewport;
    let normalHeight = element.offsetHeight;
    const place = () => {
      const top = viewport?.offsetTop ?? 0;
      const bottom = top + (viewport?.height ?? window.innerHeight);
      const seen = (node: HTMLElement | null) => {
        const rect = node?.getBoundingClientRect();
        return rect && rect.top >= top && rect.bottom <= bottom;
      };
      const focused = document.activeElement;
      const inside = element.contains(focused);
      // A resize may expose the timer for a single layout. Never remove the
      // action under keyboard focus and send the user away from their review.
      if (!inside && (seen(label.current) || seen(action.current))) {
        setVisible(false);
        return;
      }
      if (besideBackup(element, top, bottom)) return;
      // Hold keyboard focus in place unless a resize has put it offscreen.
      if (inside && seen(element)) return;
      const field = !inside && focused && focused !== document.body && focused.getBoundingClientRect();
      // On a short screen neither edge may fit the full button beside a
      // focused textarea. Reduce the padding before covering the last line.
      const above = field ? field.top - top : bottom - top;
      const below = field ? bottom - field.bottom : 0;
      const room = Math.max(above, below);
      element.toggleAttribute("data-tight", room < normalHeight + 16);
      const height = element.getBoundingClientRect().height;
      const inset = Math.max(0, Math.min(8, (room - height) / 2));
      const atTop = above >= height + 16 || above >= below;
      element.style.top = `${atTop ? top + inset : bottom - height - inset}px`;
    };
    const resize = () => {
      clearPlacement(element);
      element.removeAttribute("data-tight");
      normalHeight = element.offsetHeight;
      place();
    };
    place();
    const controller = new AbortController();
    const { signal } = controller;
    // Avoid covering settings indefinitely, but never remove the button
    // while someone is reading it with a pointer or using the keyboard.
    let timeout: number;
    const expire = () => {
      window.clearTimeout(timeout);
      timeout = window.setTimeout(() => {
        if (!element.matches(":hover, :focus-within, :active")) setVisible(false);
      }, 12_000);
    };
    expire();
    element.addEventListener("pointerleave", expire, { signal });
    element.addEventListener("focusout", expire, { signal });
    window.addEventListener("scroll", place, { signal });
    window.addEventListener("resize", resize, { signal });
    window.addEventListener("focusin", place, { signal });
    viewport?.addEventListener("scroll", place, { signal });
    viewport?.addEventListener("resize", place, { signal });
    // A preview can open or close without scrolling or changing focus.
    const backup = document.getElementById("local-backup");
    const observer = new ResizeObserver(place);
    if (backup) observer.observe(backup);
    return () => {
      observer.disconnect();
      controller.abort();
      window.clearTimeout(timeout);
    };
  }, [label, action, visible]);

  if (!visible) return null;
  return (
    <div ref={banner} className="completion-return fixed z-10 left-1/2 -translate-x-1/2 w-max max-w-[calc(100%-1.5rem)]">
      <button
        ref={returnButton}
        type="button"
        aria-label={`${status}，回到计时`}
        className="flex flex-wrap items-center justify-center gap-x-3 px-3 py-2 narrow:py-1 rounded-[var(--radius-button)] border-[1.5px] border-[var(--color-accent)] bg-[var(--color-surface)] text-[var(--color-text)] shadow-[var(--shadow-md)] type-body-sm cursor-pointer"
        onClick={() => {
          action.current?.focus({ preventScroll: true });
          action.current?.scrollIntoView({ block: "center" });
          setVisible(false);
        }}
      >
        <span>{status}</span>
        <span className="underline underline-offset-4 narrow:hidden">回到计时</span>
        <svg aria-hidden="true" viewBox="0 0 16 16" className="hidden narrow:block size-[1em]" fill="none" stroke="currentColor" strokeWidth="1.5">
          <path d="M3 7 8 2l5 5M8 2v12" />
        </svg>
      </button>
    </div>
  );
}
