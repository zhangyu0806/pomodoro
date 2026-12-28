import { useCallback, type RefObject } from "react";

// A change from another window can remove a focused action without a click.
// React detaches the ref before the browser drops focus back onto the body.
export function useFocusFallback(target: RefObject<HTMLElement | null>) {
  return useCallback((button: HTMLButtonElement | null) => {
    if (!button) return;
    return () => {
      if (button !== document.activeElement) return;
      const move = () => {
        if (!button.isConnected && document.activeElement === document.body) {
          target.current?.focus({ preventScroll: true });
        }
      };
      // Wait for the new label. Firefox file windows can ignore focus for
      // the rest of the storage event, so retry once at the next paint.
      queueMicrotask(() => {
        move();
        if (document.activeElement === document.body) requestAnimationFrame(move);
      });
    };
  }, [target]);
}
