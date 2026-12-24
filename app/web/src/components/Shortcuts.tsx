// The keyboard shortcuts: "?" or the "?" button shows every key of the app. Below them the way to Getting started.
import { useEffect, useRef } from "react";

const KEYS: { title: string; keys: [string, string][] }[] = [
  {
    title: "Anywhere",
    keys: [
      ["/", "Search (on a shelf: find a title)"],
      ["A", "Add files to the library"],
      ["V", "Black and white, to judge values"],
      ["Q", "Squint: blur the pictures so only big shapes and values show"],
      ["Shift+Q", "Squint strength: light, medium, strong"],
      ["\\", "Hide or show the filters"],
      ["?", "This list"],
    ],
  },
  {
    title: "Search box",
    keys: [
      ["Enter or ↓", "Go to the results"],
      ["Esc", "Clear the words"],
    ],
  },
  {
    title: "Pictures",
    keys: [
      ["← → ↑ ↓", "Move between pictures"],
      ["Home / End", "First / last picture"],
      ["Space", "Quick look"],
      ["Enter", "Open the picture"],
      ["Ctrl+Space, Ctrl+click", "Select or unselect"],
      ["Shift+click", "Select a range"],
      ["Esc", "Clear the selection"],
      ["- / =", "Smaller / larger pictures"],
    ],
  },
  {
    title: "Lists",
    keys: [
      ["F", "Favourite on or off"],
      ["L", "Add to a list (find or make one)"],
      ["Shift+L", "Add to (or remove from) the last list used"],
      ["Delete", "Remove from the list shown (the picture stays)"],
      ["", "On the selected pictures, else the focused or shown one"],
    ],
  },
  {
    title: "Quick look and the picture view",
    keys: [
      ["← → (or Page Up / Down)", "Previous / next picture"],
      ["Shift+← → (or [ ])", "Previous / next page of a book (picture view)"],
      ["I", "Hide or show the information panel"],
      ["Backspace", "Back to the picture you came from"],
      ["G", "Mid-grey surround"],
      ["N", "Three values (dark, mid, light)"],
      ["Z", "Zoom to 1:1 and back (picture view)"],
      ["+ / -", "Zoom in / out (picture view)"],
      ["S", "Find similar pictures (picture view)"],
      ["T", "Add a tag (picture view); Esc closes the box"],
      ["Esc", "Close (or back to fit when zoomed)"],
    ],
  },
];

export function Shortcuts({ onClose, onGuide }: { onClose: () => void; onGuide: () => void }) {
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const back = document.activeElement as HTMLElement | null;
    root.current?.querySelector<HTMLButtonElement>("button")?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" || e.key === "?") {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      } else if (e.key === "Tab") {
        e.preventDefault(); // the focus stays on the two buttons
        const [a, b] = Array.from(root.current?.querySelectorAll("button") || []);
        (document.activeElement === a ? b : a)?.focus();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      back?.focus?.();
    };
  }, [onClose]);
  return (
    <div className="keys-backdrop" onPointerDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="keys" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts" ref={root}>
        <div className="keys-head">
          <h2>Keyboard shortcuts</h2>
          <button className="btn ghost" onClick={onClose} title="Close (Esc)">
            Close
          </button>
        </div>
        <div className="keys-cols">
          {KEYS.map((g) => (
            <section key={g.title}>
              <h3>{g.title}</h3>
              <dl>
                {g.keys.map(([k, what]) => (
                  <div className="keys-row" key={k + what}>
                    <dt>
                      {k ? <kbd>{k}</kbd> : null}
                    </dt>
                    <dd>{what}</dd>
                  </div>
                ))}
              </dl>
            </section>
          ))}
        </div>
        <p className="small muted keys-foot">
          New here?{" "}
          <button className="link" onClick={onGuide}>
            Getting started
          </button>{" "}
          shows step by step how the library is used.
        </p>
      </div>
    </div>
  );
}
