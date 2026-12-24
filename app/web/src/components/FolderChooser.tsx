// The app's own folder chooser (the copy to a drive uses it too, 4.10): a browser never
// tells a page where a folder lies. The places of this computer at the left, the way to the open
// folder and its folders at the right, and a box for a pasted path. The open folder is the chosen
// one. Keyboard: arrows and letters move, Enter opens, Backspace goes up.
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { errorText, FolderLink, FolderView, getFolder } from "../api";

type Props = {
  start?: string; // the folder shown first ("": only the places)
  onChange: (open: FolderView | null) => void; // what is in it is counted a moment later, and told again; null while the box holds a path that was not opened
  onOpening?: (another: boolean) => void; // another folder is on its way: the open one is not what the user means
};

/** Up, down, Home, End and a page at a time in a list of buttons; the new place, or -1 for another key. */
function moved(key: string, at: number, length: number): number {
  const to = { ArrowDown: at + 1, ArrowUp: at - 1, PageDown: at + 10, PageUp: at - 10, Home: 0, End: length - 1 }[key];
  return to === undefined || !length ? -1 : Math.max(0, Math.min(length - 1, to));
}

export function FolderChooser({ start = "", onChange, onOpening }: Props) {
  const [view, setView] = useState<FolderView | null>(null);
  const [slow, setSlow] = useState(false); // opening takes longer than a moment (a drive that wakes up)
  const [error, setError] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [row, setRow] = useState(0); // the folder in the list that Tab reaches
  const [place, setPlace] = useState(0);
  const list = useRef<HTMLUListElement>(null);
  const places = useRef<HTMLUListElement>(null);
  const asking = useRef<AbortController | null>(null);
  const focusList = useRef(false); // the list takes the focus once the folder is shown
  const letters = useRef({ text: "", at: 0 });
  const told = useRef(onChange);
  told.current = onChange;
  // the chosen folder is the open one, unless the box holds another path that was not opened yet
  const box = useRef("");
  const byBox = useRef(""); // what the box held when the open folder was opened with it
  const now = useRef<FolderView | null>(null);
  const tell = useCallback(() => {
    const typed = box.current.trim();
    told.current(now.current?.path == null || (typed && typed !== byBox.current) ? null : now.current);
  }, []);
  const write = (t: string) => {
    box.current = t;
    setText(t);
    tell();
  };
  const opening = useRef(onOpening);
  opening.current = onOpening;
  const id = useId();

  const open = useCallback((path: string, how: { from?: string | null; list?: boolean; typed?: string } = {}) => {
    asking.current?.abort();
    const c = new AbortController();
    asking.current = c;
    const wait = window.setTimeout(() => setSlow(true), 250);
    const show = (v: FolderView) => {
      setView(v);
      now.current = v;
      byBox.current = how.typed || "";
      tell();
    };
    setError(null);
    opening.current?.(true);
    getFolder(path, false, c.signal)
      .then(
        (v) => {
          focusList.current = !!how.list;
          setRow(Math.max(0, v.folders.findIndex((f) => f.path === how.from))); // going up: the folder one comes from
          show(v);
          // opened first, counted then: a large folder takes a second to count
          if (v.path !== null && !v.counts) getFolder(v.path, true, c.signal).then((w) => show({ ...v, counts: w.counts, looks_like: w.looks_like, problem: w.problem }), () => undefined);
        },
        (e: unknown) => {
          if ((e as Error).name !== "AbortError") setError(errorText(e));
        },
      )
      .finally(() => {
        window.clearTimeout(wait);
        if (asking.current !== c) return;
        setSlow(false);
        opening.current?.(false);
      });
  }, [tell]);
  useEffect(() => {
    open(start);
    return () => asking.current?.abort();
  }, [open, start]);

  // the keyboard begins on the places, unless something beside the chooser has the focus already
  const there = view !== null;
  useEffect(() => {
    if (there && document.activeElement?.contains(places.current)) places.current?.querySelector<HTMLElement>("button")?.focus();
  }, [there]);
  // the list's buttons are new ones after opening a folder: the focus goes to the first (or the one one came from)
  useEffect(() => {
    if (!focusList.current || !view) return;
    focusList.current = false;
    const rows = list.current?.querySelectorAll<HTMLElement>("button");
    (rows?.[row] || list.current)?.focus();
  }, [view]); // eslint-disable-line react-hooks/exhaustive-deps

  const click = (f: FolderLink, from?: string | null) => {
    write("");
    open(f.path, { list: true, from });
  };
  const up = () => view?.parent && click({ name: "", path: view.parent }, view.path);

  const onListKey = (e: React.KeyboardEvent) => {
    if (e.ctrlKey || e.altKey || e.metaKey) return;
    const folders = view?.folders || [];
    let to = moved(e.key, row, folders.length);
    if (e.key === "Backspace") {
      e.preventDefault();
      return void up();
    }
    if (to < 0 && e.key.length === 1 && e.key !== " ") {
      // letters jump to the next folder that begins with them
      const quick = e.timeStamp - letters.current.at < 700;
      const word = (quick ? letters.current.text : "") + e.key.toLowerCase();
      letters.current = { text: word, at: e.timeStamp };
      const same = word.length === 1 ? 1 : 0; // one letter: the next one, not this one again
      for (let i = 0; i < folders.length && to < 0; i++) {
        const k = (row + same + i) % folders.length;
        if (folders[k].name.toLowerCase().startsWith(word)) to = k;
      }
    }
    if (to < 0) return;
    e.preventDefault();
    setRow(to);
    list.current?.querySelectorAll<HTMLElement>("button")[to]?.focus();
  };
  const onPlaceKey = (e: React.KeyboardEvent) => {
    const to = e.key.startsWith("Page") ? -1 : moved(e.key, place, view?.places.length || 0);
    if (to < 0) return;
    e.preventDefault();
    setPlace(to);
    places.current?.querySelectorAll<HTMLElement>("button")[to]?.focus();
  };
  const go = (raw: string) => {
    const path = raw.trim().replace(/^"(.*)"$/, "$1"); // Explorer's "Copy as path" puts quotes around it
    if (path) open(path, { typed: raw.trim() });
  };

  // the place that the open folder lies in (the longest one that fits: Downloads, not its drive)
  const here = view?.path?.toLowerCase() || "";
  const inPlace = (view?.places || []).filter((p) => (here + "\\").startsWith(p.path.toLowerCase().replace(/\\?$/, "\\"))).sort((a, b) => b.path.length - a.path.length)[0];
  const last = view?.crumbs[view.crumbs.length - 1];

  return (
    <div className="fc">
      <ul className="fc-places" aria-label="Places" ref={places} onKeyDown={onPlaceKey}>
        {(view?.places || []).map((p, i) => (
          <li key={p.path}>
            <button type="button" className={"fc-row" + (p === inPlace ? " on" : "")} aria-current={p === inPlace ? "true" : undefined} tabIndex={i === place ? 0 : -1} onFocus={() => setPlace(i)} onClick={() => click(p)} title={p.path}>
              <span className="fc-name">{p.name}</span>
            </button>
          </li>
        ))}
      </ul>
      <div className={"fc-main" + (slow ? " slow" : "")} aria-busy={slow}>
        <nav className="fc-way" aria-label="Where you are">
          <button type="button" className="icon-btn" onClick={up} disabled={!view?.parent} aria-label="Up one folder" title="Up one folder (Backspace)">
            ↑
          </button>
          <ol>
            {(view?.crumbs || []).map((c) => (
              <li key={c.path}>
                {c === last ? (
                  <span aria-current="location" title={c.path}>
                    {c.name}
                  </span>
                ) : (
                  <button type="button" onClick={() => click(c)} title={c.path}>
                    {c.name}
                  </button>
                )}
              </li>
            ))}
          </ol>
        </nav>
        <ul className="fc-folders" aria-label={last ? `Folders in ${last.name}` : "Folders"} ref={list} tabIndex={-1} onKeyDown={onListKey}>
          {(view?.folders || []).map((f, i) => (
            <li key={f.path}>
              <button type="button" className="fc-row" tabIndex={i === row ? 0 : -1} onFocus={() => setRow(i)} onClick={() => click(f)} title={f.name}>
                <svg className="fc-icon" viewBox="0 0 16 16" aria-hidden>
                  <path d="M1.5 3.5h4.6l1.5 1.8h6.9v7.7h-13z" />
                </svg>
                <span className="fc-name">{f.name}</span>
              </button>
            </li>
          ))}
          {view && !view.folders.length && <li className="fc-none small muted">{view.path === null ? "Choose a place at the left." : "No folders in it."}</li>}
          {!!view?.more && <li className="fc-none small muted">{view.more.toLocaleString("en-US")} more. Paste a folder's path below to open one of them.</li>}
        </ul>
        {slow && (
          <p className="fc-slow small" role="status">
            <span className="spinner" aria-hidden /> Opening…
          </p>
        )}
      </div>
      <div className="fc-path">
        <label className="small muted" htmlFor={id}>
          Or paste a folder path
        </label>
        <input
          id={id}
          type="text"
          spellCheck={false}
          autoComplete="off"
          value={text}
          aria-invalid={!!error}
          aria-describedby={error ? `${id}-why` : undefined}
          onChange={(e) => {
            write(e.target.value);
            setError(null);
          }}
          onPaste={(e) => {
            const t = e.clipboardData.getData("text/plain");
            const { selectionStart, selectionEnd } = e.currentTarget;
            const over = selectionStart === 0 && selectionEnd === text.length; // over all of the old text
            if (!t.trim() || (text.trim() && !over)) return; // into other text: Enter opens it
            e.preventDefault();
            write(t.trim());
            go(t);
          }}
          onKeyDown={(e) => {
            if (e.key !== "Enter") return;
            e.preventDefault();
            go(text);
          }}
        />
        <button type="button" className="btn small" onClick={() => go(text)} disabled={!text.trim()}>
          Open
        </button>
        {error && (
          <p className="small error" id={`${id}-why`} role="alert">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}
