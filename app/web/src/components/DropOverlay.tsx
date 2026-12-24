// Files from outside the app, dropped on the window or pasted. While files are
// dragged over it the window shows where they can go: one picture to Find similar or into the
// library, anything else (several files, folders, videos, books) only into the library. The
// app's own pictures on their way to a list are never taken for files.
import { useEffect, useRef, useState } from "react";
import { dragKind, pastedName } from "../adding";
import { ITEMS_MIME } from "./Grid";

type Props = {
  adding: boolean; // the Add panel is open: a single pasted picture is added too
  reading: boolean; // the picture just given to Find similar is being read
  onSimilar: (file: File) => void;
  onAdd: (dt: DataTransfer, pasted?: boolean) => void; // reads dt at once: it is empty after the event
  onLink: () => void; // a link was dropped, not a file: the browser alone would open it over the library
};

type Over = { kind: "picture" | "files"; to: "similar" | "add" };

const MODAL = ".review-editor, .keys-backdrop, .tag-dialog"; // nothing is taken while one of these is open

export function DropOverlay({ adding, reading, onSimilar, onAdd, onLink }: Props) {
  const [over, setOver] = useState<Over | null>(null);
  const now = useRef({ adding, onSimilar, onAdd, onLink });
  now.current = { adding, onSimilar, onAdd, onLink };

  useEffect(() => {
    let own = false; // a picture of the app itself is dragged (the browser offers it as a file too)
    let gone = 0;
    const hide = () => {
      window.clearTimeout(gone);
      setOver(null);
    };
    const kindOf = (e: DragEvent) => {
      const dt = e.dataTransfer;
      if (own || !dt || !dt.types.includes("Files") || dt.types.includes(ITEMS_MIME)) return null;
      return dragKind(dt.items) || "files"; // no list of them yet: they are files all the same
    };
    /** Only a link comes along, as from galleries that lay something over their pictures. In a text field it is text. */
    const isLink = (e: DragEvent) => {
      const kinds = e.dataTransfer?.types || [];
      return !own && kinds.includes("text/uri-list") && !kinds.includes("Files") && !(e.target as Element | null)?.closest?.("input, textarea, [contenteditable]");
    };
    /** Where a drop at this point goes: one picture has two halves, so there is no dead spot. On the open panel it is always added. */
    const target = (e: DragEvent, kind: Over["kind"]): Over["to"] =>
      kind === "picture" && e.clientX < window.innerWidth / 2 && !(e.target as Element | null)?.closest?.(".add-panel") ? "similar" : "add";
    const move = (e: DragEvent) => {
      const kind = kindOf(e);
      if (!kind) return void (isLink(e) && e.preventDefault());
      e.preventDefault(); // allows the drop, and keeps the browser from opening the file
      const no = !!document.querySelector(MODAL);
      e.dataTransfer!.dropEffect = no ? "none" : "copy";
      if (no) return hide();
      const next: Over = { kind, to: target(e, kind) };
      setOver((o) => (o && o.kind === next.kind && o.to === next.to ? o : next));
      window.clearTimeout(gone);
      gone = window.setTimeout(hide, 900); // no news from the drag: it ended outside
    };
    const leave = (e: DragEvent) => {
      if (!e.relatedTarget && kindOf(e)) hide(); // out of the window
    };
    const drop = (e: DragEvent) => {
      const kind = kindOf(e);
      if (!kind) {
        if (!isLink(e)) return;
        e.preventDefault();
        return now.current.onLink();
      }
      e.preventDefault();
      hide();
      if (document.querySelector(MODAL)) return;
      const f = e.dataTransfer!.files[0];
      if (target(e, kind) === "similar" && f) now.current.onSimilar(f);
      else now.current.onAdd(e.dataTransfer!);
    };
    const paste = (e: ClipboardEvent) => {
      const dt = e.clipboardData;
      if (!dt?.files.length || document.querySelector(MODAL)) return; // text is pasted as usual
      // into a text field, text wins (Excel and Word also put a picture of the text on the clipboard)
      const typing = (e.target as HTMLElement | null)?.closest?.("input, textarea, [contenteditable]");
      if (typing && dt.types.includes("text/plain")) return;
      e.preventDefault();
      const f = dt.files[0];
      const picture = dt.files.length === 1 && f.type.startsWith("image/"); // as with a drop: anything else can only be added
      if (now.current.adding || !picture) return now.current.onAdd(dt, true);
      now.current.onSimilar(new File([f], pastedName(f.name, new Date()), { type: f.type, lastModified: f.lastModified }));
    };
    const start = () => {
      own = true;
    };
    const end = () => {
      own = false; // also when the pointer moves again: a tile that is gone tells no dragend
    };
    const all: [string, (e: never) => void][] = [
      ["dragstart", start],
      ["dragend", end],
      ["pointermove", end],
      ["dragenter", move],
      ["dragover", move],
      ["dragleave", leave],
      ["drop", drop],
      ["paste", paste],
    ];
    all.forEach(([k, f]) => window.addEventListener(k, f as EventListener));
    return () => {
      all.forEach(([k, f]) => window.removeEventListener(k, f as EventListener));
      window.clearTimeout(gone);
    };
  }, []);

  if (reading && !over)
    return (
      <div className="dropzone" aria-live="polite">
        <p>Reading the picture… (the first time takes about 20 seconds)</p>
      </div>
    );
  if (!over) return null;
  const on = (to: Over["to"]) => "drop-target" + (over.to === to ? " on" : "");
  return (
    <div className="drop-overlay" aria-hidden>
      {over.kind === "picture" && (
        <div className={on("similar")}>
          <svg className="drop-icon" viewBox="0 0 24 24">
            <circle cx="10" cy="10" r="6.5" />
            <path d="m15 15 6 6" />
          </svg>
          <p className="drop-title">Find similar</p>
          <p>Search the library for pictures like this one</p>
        </div>
      )}
      <div className={on("add")}>
        <svg className="drop-icon" viewBox="0 0 24 24">
          <rect x="3" y="3" width="18" height="18" rx="3" />
          <path d="M12 8v8M8 12h8" />
        </svg>
        <p className="drop-title">Add to the library</p>
        <p>{over.kind === "picture" ? "Keeps a copy; your file stays where it is" : "Keeps copies; your own files stay where they are"}</p>
      </div>
    </div>
  );
}
