// Search by colour: a popover with swatches, a custom colour, how close the match must
// be, and the chosen colours (up to 3) by name. Replaces the bare system colour picker.
import { useCallback, useEffect, useRef, useState } from "react";
import { CLOSENESS, colorName, SWATCHES } from "../labels";

type Props = {
  colors: string[];
  near: string;
  onAdd: (hex: string) => void;
  onRemove: (hex: string) => void;
  onNear: (near: string) => void;
};

export function ColorPopover({ colors, near, onAdd, onRemove, onNear }: Props) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const full = colors.length >= 3;

  useEffect(() => {
    if (!open) return;
    // the first colour takes the focus, without scrolling a narrow window sideways
    root.current?.querySelector<HTMLButtonElement>(".swatch-btn:not(:disabled), .seg-btn")?.focus({ preventScroll: true });
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent) {
        if (e.key !== "Escape") return;
        e.preventDefault();
        setOpen(false);
        root.current?.querySelector<HTMLButtonElement>(".color-btn")?.focus();
        return;
      }
      if (root.current && !root.current.contains(e.target as Node)) setOpen(false);
    };
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", close);
    return () => {
      window.removeEventListener("pointerdown", close);
      window.removeEventListener("keydown", close);
    };
  }, [open]);

  // the system picker's "change" fires once, when it closes (React's onChange fires while dragging)
  const addRef = useRef(onAdd);
  addRef.current = onAdd;
  const off = useRef<(() => void) | null>(null);
  const customRef = useCallback((el: HTMLInputElement | null) => {
    off.current?.();
    off.current = null;
    if (!el) return;
    const onChange = () => addRef.current(el.value.toUpperCase());
    el.addEventListener("change", onChange);
    off.current = () => el.removeEventListener("change", onChange);
  }, []);

  return (
    <div className="color-pop" ref={root}>
      <button className={"btn ghost color-btn" + (colors.length ? " on" : "")} onClick={() => setOpen((o) => !o)} aria-haspopup="dialog" aria-expanded={open} title="Search by colour">
        {colors.length ? (
          colors.map((c) => <span key={c} className="color-dot" style={{ background: c }} />)
        ) : (
          <span className="color-dot wheel" />
        )}
        <span className="color-word">Colour</span>
      </button>
      {open && (
        <div className="popover color-menu" role="dialog" aria-label="Search by colour">
          <div className="color-grid" role="group" aria-label="Colours">
            {SWATCHES.map((hex) => {
              const on = colors.includes(hex);
              return (
                <button
                  key={hex}
                  className={"swatch-btn" + (on ? " on" : "")}
                  style={{ background: hex }}
                  disabled={full && !on}
                  aria-pressed={on}
                  aria-label={colorName(hex)}
                  title={colorName(hex)}
                  onClick={() => (on ? onRemove(hex) : onAdd(hex))}
                />
              );
            })}
          </div>
          <label className={"btn ghost small custom-color" + (full ? " disabled" : "")} title={full ? "Up to 3 colours" : "Pick any colour"}>
            Custom colour…
            <input type="color" ref={customRef} disabled={full} aria-label="Pick any colour" />
          </label>
          <div className="color-near">
            <span className="small muted">How close</span>
            <div className="seg" role="radiogroup" aria-label="How close the colour must be">
              {CLOSENESS.map((c) => (
                <button key={c.value} role="radio" aria-checked={near === c.value} className={"seg-btn" + (near === c.value ? " on" : "")} onClick={() => onNear(c.value)}>
                  {c.label}
                </button>
              ))}
            </div>
          </div>
          {colors.length > 0 ? (
            <div className="color-chosen">
              {colors.map((c) => (
                <button key={c} className="chip removable" onClick={() => onRemove(c)} title={`Remove ${colorName(c)} (${c})`}>
                  <span className="chip-swatch" style={{ background: c }} />
                  {colorName(c)} <span aria-hidden>✕</span>
                </button>
              ))}
            </div>
          ) : (
            <p className="small muted color-help">Pick up to 3 colours: pictures that have all of them are shown, closest first.</p>
          )}
        </div>
      )}
    </div>
  );
}
