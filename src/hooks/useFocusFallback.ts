import { useCallback, type RefObject } from "react";

// A change from another window can remove a focused action without a click.
// React detaches the ref before the browser drops focus back onto the body.
export function useFocusFallback(
  target: RefObject<HTMLElement | null>,
  source?: RefObject<HTMLButtonElement | null>,
) {
  return useCallback((button: HTMLButtonElement | null) => {
    if (source) source.current = button;
    if (!button) return;
    return () => {
      if (source?.current === button) source.current = null;
      if (button !== document.activeElement) return;
      // Keep a visible action in view on short screens, but leave the page
      // in place if the user has already scrolled away from that action.
      const { top, bottom } = button.getBoundingClientRect();
      const inView = bottom > 0 && top < window.innerHeight;
      const move = () => {
        const next = target.current;
        if (button.isConnected || document.activeElement !== document.body || !next) return;
        next.focus({ preventScroll: true });
        if (inView && document.activeElement === next) {
          // Native focus can align to the very edge just before a line wraps.
          const bounds = next.getBoundingClientRect();
          if (bounds.top < 0 || bounds.bottom > window.innerHeight) {
            next.scrollIntoView({ block: "center" });
          }
        }
      };
      // Wait for the new label. Firefox file windows can ignore focus for
      // the rest of the storage event, so retry once at the next paint.
      queueMicrotask(() => {
        move();
        if (document.activeElement === document.body) requestAnimationFrame(move);
      });
    };
  }, [target, source]);
}
