// A dialog over the app: Tab stays inside, Esc and a click outside close it, no
// key reaches the app behind, and the focus goes back to where it was. `locked`: it wants an answer,
// so neither Esc nor a click outside closes it. `plain`: no Close button in its head, the ones below
// say what closing means. The first button with autoFocus takes the keyboard.
import { ReactNode, useEffect, useRef, useState } from "react";

type Props = {
  title: string;
  onClose: () => void;
  locked?: boolean;
  plain?: boolean;
  look?: string; // a class for its width and its content
  children: ReactNode;
};

export function Modal({ title, onClose, locked = false, plain = locked, look = "", children }: Props) {
  const root = useRef<HTMLDivElement>(null);
  const [back] = useState(() => document.activeElement as HTMLElement | null);
  const now = useRef({ onClose, locked });
  now.current = { onClose, locked };

  useEffect(() => {
    if (!root.current?.contains(document.activeElement)) root.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      const box = root.current;
      if (!box) return;
      const t = e.target as HTMLElement | null;
      const inBox = !!t && box.contains(t);
      if (e.key === "Tab") {
        const all = Array.from(box.querySelectorAll<HTMLElement>("button:not([disabled]):not([tabindex='-1']), input:not([disabled]), summary")).filter((x) => x.checkVisibility({ visibilityProperty: true }));
        const i = inBox ? all.indexOf(t!) : -1;
        e.preventDefault();
        all[(i + (e.shiftKey ? -1 : 1) + all.length) % all.length]?.focus();
      } else if (e.key === "Escape" && !box.querySelector(".name-list")) {
        // an open list of names closes first
        e.preventDefault();
        e.stopPropagation();
        if (!now.current.locked) now.current.onClose();
      } else if (!inBox) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      back?.focus?.({ preventScroll: true });
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="keys-backdrop" onPointerDown={(e) => e.target === e.currentTarget && !locked && onClose()}>
      <div className={`tag-dialog modal ${look}`} role="dialog" aria-modal="true" aria-label={title} ref={root} tabIndex={-1} onKeyDown={(e) => e.stopPropagation()}>
        <div className="keys-head">
          <h2>{title}</h2>
          {!plain && (
            <button className="btn ghost" onClick={onClose} title="Close (Esc)">
              Close
            </button>
          )}
        </div>
        {children}
      </div>
    </div>
  );
}
