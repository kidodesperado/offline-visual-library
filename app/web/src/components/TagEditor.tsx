// Tag editing: the add box with its autocomplete (the detail view, and the
// selection bar's dialog) and the dialog that adds or removes one tag on many pictures.
// Values come from the library, most used first; a group (facet) can be picked, else a value
// is matched in every group and a new word goes to the user's own "My tags". Enter takes the
// suggestion the arrows chose, or one that is exactly what was typed; else it adds the typed
// word (the hint under the box says which). The box is a plain text field: keys typed with
// AltGr are characters here, never shortcuts.
import { useEffect, useId, useRef, useState } from "react";
import { ApiError, bulkTags, TagAction, TagFacet, TagFacets, tagFacets, TagResult, TagValue, tagValues } from "../api";
import { fold, valueLabel } from "../labels";

let facetsOnce: Promise<TagFacets> | null = null;

/** The groups a user may tag with (asked once per visit; a failure is asked again next time). */
export function useTagFacets(): TagFacets | null {
  const [f, setF] = useState<TagFacets | null>(null);
  useEffect(() => {
    let live = true;
    facetsOnce = facetsOnce || tagFacets();
    facetsOnce.then(
      (r) => live && setF(r),
      () => {
        facetsOnce = null;
      },
    );
    return () => {
      live = false;
    };
  }, []);
  return f;
}

type Pick = { facet: string; value: string };

type AdderProps = {
  /** add: any value (new ones too, where the group takes them); remove: values to take away */
  mode?: "add" | "remove";
  onPick: (p: Pick) => Promise<boolean> | boolean; // true: done (the box is cleared)
  onClose?: () => void; // Esc in the box (the detail view closes its box)
  busy?: boolean;
  label?: string;
};

export function TagAdder({ mode = "add", onPick, onClose, busy = false, label }: AdderProps) {
  const meta = useTagFacets();
  const [facet, setFacet] = useState(""); // "" = any group
  const [text, setText] = useState("");
  const [values, setValues] = useState<TagValue[]>([]);
  const [valuesFor, setValuesFor] = useState<string | null>(null); // the text and group they were asked for
  const [active, setActive] = useState(-1);
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const listId = useId();
  const free = meta?.free || "My tags";
  const chosen: TagFacet | undefined = meta?.facets.find((f) => f.facet === facet);
  const asked = (t: string, f: string) => `${f}\u0000${t.trim()}`;
  const fresh = valuesFor === asked(text, facet); // the suggestions fit what is typed now
  const sameAs = (v: TagValue, t: string) => fold(v.value) === fold(t) && (!facet || v.facet === facet);

  useEffect(() => input.current?.focus(), []);

  // suggestions for what is typed, a moment after the last key
  useEffect(() => {
    const c = new AbortController();
    const t = window.setTimeout(() => {
      tagValues(facet, text.trim(), c.signal).then(
        (r) => {
          setValues(r.values);
          setValuesFor(asked(text, facet));
          // only a value that is exactly what was typed is chosen for Enter; else the typed word
          setActive(text.trim() ? r.values.findIndex((v) => sameAs(v, text)) : -1);
        },
        (e: unknown) => {
          if ((e as Error).name !== "AbortError") setValues([]);
        },
      );
    }, 120);
    return () => {
      window.clearTimeout(t);
      c.abort();
    };
  }, [facet, text]);

  const submit = async (p: Pick | null) => {
    if (!p || busy) return;
    setError(null);
    try {
      const done = await onPick(p);
      if (done) {
        setText("");
        setActive(-1);
        setOpen(false); // the list opens again with the next key
        input.current?.focus();
      }
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };
  const typed = async (): Promise<Pick | null> => {
    const v = text.trim();
    if (!v) return null;
    if (mode === "add") return { facet: facet || free, value: v };
    // remove: a tag the pictures have, in whatever group it is (asked now if the list is behind)
    const list = fresh ? values : (await tagValues(facet, v).catch(() => ({ values: [] as TagValue[] }))).values;
    const hit = list.find((x) => sameAs(x, v));
    if (!hit) {
      setError(`No tag called "${v}"${facet ? ` in ${facet}` : ""}. Pick one from the list.`);
      return null;
    }
    return { facet: hit.facet, value: hit.value };
  };

  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown" && values.length) {
      e.preventDefault();
      setOpen(true);
      setActive((a) => (a + 1) % values.length);
    } else if (e.key === "ArrowUp" && values.length) {
      e.preventDefault();
      setActive((a) => (a <= 0 ? values.length - 1 : a - 1));
    } else if (e.key === "Enter") {
      e.preventDefault();
      const v = open && fresh && active >= 0 ? values[active] : null;
      if (v) void submit({ facet: v.facet, value: v.value });
      else void typed().then(submit);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation(); // the viewer behind stays open
      if (open && values.length && text) setOpen(false);
      else onClose?.();
    }
  };

  const shown = open ? values : [];
  const picked = open && fresh && active >= 0 ? values[active] : null; // what Enter takes

  return (
    <div className="tag-adder">
      <div className="tag-adder-row">
        <select
          className="select tag-facet"
          value={facet}
          onChange={(e) => {
            setFacet(e.target.value);
            input.current?.focus();
          }}
          aria-label="Group"
          title="The group the tag belongs to"
        >
          <option value="">Any group</option>
          {(meta?.facets || []).map((f) => (
            <option key={f.facet} value={f.facet}>
              {f.facet === free ? `${f.facet} (your own words)` : f.single ? `${f.facet} (one per picture)` : f.facet}
            </option>
          ))}
        </select>
        <input
          ref={input}
          className="tag-input"
          type="text"
          role="combobox"
          aria-label={label || (mode === "add" ? "Tag to add" : "Tag to remove")}
          aria-autocomplete="list"
          aria-expanded={shown.length > 0}
          aria-controls={listId}
          aria-activedescendant={shown.length && active >= 0 ? `${listId}-${active}` : undefined}
          placeholder={mode === "add" ? "Add a tag…" : "Tag to remove…"}
          value={text}
          maxLength={meta?.max_value || 60}
          readOnly={busy} // not disabled: a disabled box loses the focus, and the next key would go to the page
          aria-busy={busy}
          onChange={(e) => {
            setText(e.target.value);
            setOpen(true);
            setError(null);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => window.setTimeout(() => setOpen(false), 150)}
          onKeyDown={onKey}
        />
      </div>
      {/* the hint first: the list opens under it and never covers what Enter will do */}
      <p className="tag-hint muted small">
        {error ? (
          <span className="tag-error" role="alert">
            {error}
          </span>
        ) : picked && text.trim() ? (
          `Enter ${mode === "add" ? "adds" : "removes"} "${valueLabel(picked.facet, picked.value)}" (${picked.facet}).`
        ) : mode === "add" && text.trim() ? (
          chosen?.closed ? (
            `${chosen.facet} takes one of its listed values.`
          ) : (
            `Enter adds "${text.trim()}" to ${facet || free}${chosen?.single ? " (replaces the picture's other value)" : ""}.`
          )
        ) : mode === "add" ? (
          "↑ ↓ to choose, Enter to add, Esc to close."
        ) : (
          "↑ ↓ to choose, Enter to remove, Esc to close."
        )}
      </p>
      {shown.length > 0 && (
        <ul className="tag-options" role="listbox" id={listId} aria-label="Suggestions">
          {shown.map((v, i) => (
            <li
              key={v.facet + "\u0000" + v.value}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === active}
              className={i === active ? "on" : undefined}
              onPointerDown={(e) => {
                e.preventDefault(); // the box keeps the focus
                void submit({ facet: v.facet, value: v.value });
              }}
              onPointerEnter={() => setActive(i)}
            >
              <span className="tag-option-value">{valueLabel(v.facet, v.value)}</span>
              <span className="tag-option-facet">{v.facet}</span>
              <span className="tag-option-count" title={v.count ? `On ${v.count.toLocaleString("en-US")} picture${v.count === 1 ? "" : "s"}` : "On no picture yet"}>
                {v.count ? v.count.toLocaleString("en-US") : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

type BulkProps = {
  mode: TagAction; // add or remove
  ids: number[]; // the selected pictures
  total: number | null; // the results of the current filter
  filter: string; // their query string (/api/items reads the same)
  onDone: (r: TagResult) => void;
  onClose: () => void;
  onFailed?: () => void; // the change failed: the app refreshes in case part of it was saved
};

/** Add or remove one tag on the selected pictures, or on every result of the filter. */
export function BulkTags({ mode, ids, total, filter, onDone, onClose, onFailed }: BulkProps) {
  const [scope, setScope] = useState<"selected" | "all">("selected");
  const [pick, setPick] = useState<Pick | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const confirm = useRef<HTMLButtonElement>(null);
  const n = scope === "all" && total !== null ? total : ids.length;
  const canAll = total !== null && total > ids.length;
  const verb = mode === "add" ? "Add" : "Remove";

  // the opener, taken at the first render (before the box inside takes the focus); it gets the
  // focus back when the dialog closes
  const [back] = useState(() => document.activeElement as HTMLElement | null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  // a modal: Tab stays inside, Esc closes, and no key reaches the app behind (search, sizes,
  // shortcuts); only the tag box gets its keys (its list), buttons still click
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const box = root.current;
      if (!box) return;
      const t = e.target as HTMLElement | null;
      const inBox = !!t && box.contains(t);
      if (e.key === "Tab") {
        const all = Array.from(box.querySelectorAll<HTMLElement>("button:not([disabled]), input:not([disabled]), select:not([disabled])"));
        if (!all.length) return;
        const i = inBox ? all.indexOf(t!) : -1;
        const next = e.shiftKey ? (i <= 0 ? all.length - 1 : i - 1) : i < 0 || i === all.length - 1 ? 0 : i + 1;
        e.preventDefault();
        all[next].focus();
      } else if (e.key === "Escape" && !t?.classList.contains("tag-input")) {
        e.preventDefault();
        e.stopPropagation();
        closeRef.current();
      } else if (!t?.classList.contains("tag-input")) {
        e.stopPropagation(); // the app's keys stay quiet; a button's Enter or Space still clicks
        if (!inBox) e.preventDefault();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      back?.focus?.({ preventScroll: true });
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // a tag picked: the box goes away, the confirm button takes the focus (Enter confirms)
  useEffect(() => {
    if (pick) confirm.current?.focus();
  }, [pick]);

  const run = async () => {
    if (!pick || busy) return;
    setBusy(true);
    setError(null);
    try {
      const body = { facet: pick.facet, value: pick.value, action: mode };
      const r = await bulkTags(scope === "all" ? { ...body, filter, expect: total ?? undefined } : { ...body, ids });
      onDone(r); // also a change that stopped part way: its message says what was saved, with Undo
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
      setBusy(false);
      onFailed?.();
    }
  };

  const count = `${n.toLocaleString("en-US")} picture${n === 1 ? "" : "s"}`;
  return (
    <div className="keys-backdrop" onPointerDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="tag-dialog" role="dialog" aria-modal="true" aria-label={`${verb} a tag`} ref={root}>
        <div className="keys-head">
          <h2>
            {verb} a tag {mode === "add" ? "to" : "from"} {count}
          </h2>
          <button className="btn ghost" onClick={onClose} title="Close (Esc)">
            Close
          </button>
        </div>
        {canAll && (
          <div className="seg tag-scope" role="radiogroup" aria-label="Pictures">
            <button className={"seg-btn" + (scope === "selected" ? " on" : "")} role="radio" aria-checked={scope === "selected"} onClick={() => setScope("selected")}>
              Selected ({ids.length.toLocaleString("en-US")})
            </button>
            <button className={"seg-btn" + (scope === "all" ? " on" : "")} role="radio" aria-checked={scope === "all"} onClick={() => setScope("all")}>
              All results ({total!.toLocaleString("en-US")})
            </button>
          </div>
        )}
        {!pick && (
          <TagAdder
            mode={mode === "remove" ? "remove" : "add"}
            busy={busy}
            onClose={() => closeRef.current()}
            onPick={(p) => {
              setPick(p);
              setError(null);
              return true;
            }}
          />
        )}
        {pick && (
          <p className="tag-chosen">
            <span className={"chip static" + (mode === "add" ? " origin-manual" : "")}>
              <span className="chip-facet">{pick.facet}:</span> {valueLabel(pick.facet, pick.value)}
            </span>
            <button className="link small" onClick={() => setPick(null)} disabled={busy} title="Choose another tag">
              Change
            </button>
          </p>
        )}
        {error && (
          <p className="tag-error" role="alert">
            {error}
          </p>
        )}
        <div className="tag-dialog-foot">
          <span className="muted small">{mode === "add" ? "You can undo it from the message that follows." : "Tags from the source or added automatically stay hidden on these pictures; you can undo it."}</span>
          <button ref={confirm} className="btn primary" onClick={run} disabled={!pick || busy || n === 0} aria-busy={busy}>
            {busy ? "Working…" : pick ? `${verb} "${valueLabel(pick.facet, pick.value)}" ${mode === "add" ? "to" : "from"} ${count}` : `${verb} tag`}
          </button>
        </div>
      </div>
    </div>
  );
}
