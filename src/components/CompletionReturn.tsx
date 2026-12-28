import { useLayoutEffect, useRef, useState, type RefObject } from "react";
import { useFocusFallback } from "../hooks/useFocusFallback";

interface Props {
  status: string;
  label: RefObject<HTMLSpanElement | null>;
  action: RefObject<HTMLButtonElement | null>;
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
      // Once seen, scrolling away from the timer should not bring it back.
      if (seen(label.current) || seen(action.current)) {
        setVisible(false);
        return;
      }
      const focused = document.activeElement;
      // Hold keyboard focus in place unless a resize has put it offscreen.
      const inside = element.contains(focused);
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
    return () => {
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
