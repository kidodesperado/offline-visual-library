// The list picker: one popover for L, the first Shift+L and every "Add to
// list…" button. A box finds or makes a list; each row toggles at once (the popover stays open,
// so a picture can go into several lists) and shows whether all, some ("3 of 12") or none of the
// pictures are in it. Esc closes and gives the focus back to what opened it.
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ApiError, ListKey, listMembership, Membership } from "../api";
import { colorOf, FAV_NAME, foldName, isReserved, lastList, MAX_NAME, useLists } from "../lists";

type Props = {
  ids: number[];
  anchor: DOMRect | null; // the control that opened it; null: near the top of the window
  onClose: () => void;
  onToggle: (key: ListKey, action: "add" | "remove", ids: number[]) => Promise<unknown>;
  onCreate: (name: string, ids: number[]) => Promise<unknown>;
};

type Row = { key: ListKey; name: string; color: string | null };

const W = 300;

export function ListPicker({ ids, anchor, onClose, onToggle, onCreate }: Props) {
  const st = useLists();
  const root = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  const [active, setActive] = useState(-1); // the row Enter acts on (-1: none; -2: chosen by the typed text)
  const [have, setHave] = useState<Membership | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pos, setPos] = useState<{ left: number; top: number }>({ left: -9999, top: -9999 });
  const n = ids.length;

  const load = () =>
    listMembership(ids).then(
      (m) => setHave(m),
      (e: unknown) => setError(e instanceof ApiError ? e.message : String(e)),
    );
  useEffect(() => {
    void load();
  }, [ids]); // eslint-disable-line react-hooks/exhaustive-deps

  // the focus goes back to the control (or the grid) that opened the picker
  useEffect(() => {
    const was = document.activeElement as HTMLElement | null;
    const back = was && was !== document.body ? was : null; // opened from a menu that is gone: the grid
    input.current?.focus();
    return () => {
      const now = document.activeElement;
      if (now && now !== document.body && !root.current?.contains(now)) return;
      (back && document.contains(back) ? back : document.getElementById("grid"))?.focus({ preventScroll: true });
    };
  }, []);

  // a click outside closes it
  useEffect(() => {
    const down = (e: PointerEvent) => {
      if (!root.current?.contains(e.target as Node)) onClose();
    };
    window.addEventListener("pointerdown", down, true);
    return () => window.removeEventListener("pointerdown", down, true);
  }, [onClose]);

  useLayoutEffect(() => {
    const h = root.current?.offsetHeight || 320;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    if (!anchor) {
      setPos({ left: Math.max(8, (vw - W) / 2), top: Math.max(8, Math.round(vh * 0.18)) });
      return;
    }
    const left = Math.min(Math.max(8, anchor.left), vw - W - 8);
    const below = anchor.bottom + 4;
    const top = below + h > vh - 8 ? anchor.top - h - 4 : below;
    setPos({ left, top: Math.max(8, Math.min(top, vh - h - 8)) }); // always inside the window
  }, [anchor, have, st.data]);

  const all: Row[] = useMemo(() => [{ key: "fav", name: FAV_NAME, color: null }, ...(st.data?.lists || []).map((l) => ({ key: l.id as ListKey, name: l.name, color: l.color }))], [st.data]);
  const needle = foldName(text);
  const rows = needle ? all.filter((r) => foldName(r.name).includes(needle)) : all;
  const typed = text.trim().replace(/\s+/g, " ");
  const canMake = !!typed && !all.some((r) => foldName(r.name) === needle) && !isReserved(typed) && typed.length <= MAX_NAME;
  const count = rows.length + (canMake ? 1 : 0);
  // Enter after typing: a new name makes the list (the arrows pick an existing one); a name that
  // exists acts on that list; a part of a name acts on the first list that has it
  const exact = needle ? rows.findIndex((r) => foldName(r.name) === needle) : -1;
  const current = active === -2 ? (exact >= 0 ? exact : canMake ? rows.length : rows.length ? 0 : -1) : active;
  const last = lastList(st);

  const inCount = (r: Row) => (have ? (r.key === "fav" ? have.fav : have.lists[String(r.key)] || 0) : 0);
  const toggle = async (r: Row) => {
    if (busy || !have) return;
    setBusy(true);
    setError(null);
    const action = have.total > 0 && inCount(r) === have.total ? "remove" : "add";
    // the tick shows at once; the answer (or an error) sets it right
    const n = action === "add" ? have.total : 0;
    setHave(r.key === "fav" ? { ...have, fav: n } : { ...have, lists: { ...have.lists, [String(r.key)]: n } });
    try {
      await onToggle(r.key, action, ids);
      await load();
    } finally {
      setBusy(false);
    }
  };
  const make = async () => {
    if (busy || !canMake) return;
    setBusy(true);
    try {
      await onCreate(typed, ids);
      setText("");
      setActive(-1);
      await load();
    } finally {
      setBusy(false);
    }
  };
  const act = (i: number) => (i < rows.length ? toggle(rows[i]) : make());

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      onClose();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const i = Math.min(count - 1, Math.max(0, (current < 0 ? -1 : current) + (e.key === "ArrowDown" ? 1 : -1)));
      setActive(i);
      root.current?.querySelectorAll<HTMLButtonElement>(".lp-row")[i]?.focus();
    } else if (e.key === "Enter" && e.target === input.current) {
      e.preventDefault();
      if (current >= 0 && current < count) void act(current);
    } else if (e.key === "Tab") {
      // the focus stays inside the picker
      const list = Array.from(root.current?.querySelectorAll<HTMLElement>("input, button:not([disabled])") || []);
      const i = list.indexOf(document.activeElement as HTMLElement);
      e.preventDefault();
      list[(i + (e.shiftKey ? -1 : 1) + list.length) % list.length]?.focus();
    }
    e.stopPropagation(); // no app key (F, L, V, arrows) reaches the page behind
  };

  return (
    <div className="list-picker" role="dialog" aria-label={n === 1 ? "Add to list" : `Add ${n} pictures to a list`} ref={root} style={{ left: pos.left, top: pos.top, width: W }} onKeyDown={onKey}>
      <input
        ref={input}
        className="lp-find"
        placeholder="Find or make a list…"
        value={text}
        maxLength={MAX_NAME + 20}
        onChange={(e) => {
          setText(e.target.value);
          setActive(e.target.value.trim() ? -2 : -1);
        }}
        aria-label="Find or make a list"
      />
      {n > 1 && <p className="lp-note small muted">{n.toLocaleString("en-US")} pictures</p>}
      <div className="lp-rows" role="menu" aria-label="Lists">
        {rows.map((r, i) => {
          const k = inCount(r);
          const on = have !== null && have.total > 0 && k === have.total;
          const some = k > 0 && !on;
          return (
            <button
              key={String(r.key)}
              role="menuitemcheckbox"
              aria-checked={on ? true : some ? "mixed" : false}
              className={"lp-row" + (i === current ? " active" : "")}
              onClick={() => void toggle(r)}
              onFocus={() => setActive(i)}
              disabled={!have}
              title={on ? `Remove from ${r.key === "fav" ? FAV_NAME : `"${r.name}"`}` : `Add to ${r.key === "fav" ? FAV_NAME : `"${r.name}"`}`}
            >
              {r.key === "fav" ? (
                <span className="lp-heart" aria-hidden>
                  ♥
                </span>
              ) : (
                <span className="list-dot" style={{ background: colorOf(r.color || "c1") }} aria-hidden />
              )}
              <span className="lp-name">{r.name}</span>
              {some && <span className="lp-some small muted">{`${k.toLocaleString("en-US")} of ${have!.total.toLocaleString("en-US")}`}</span>}
              <span className={"lp-mark" + (on ? " on" : some ? " some" : "")} aria-hidden>
                {on ? "✓" : some ? "–" : ""}
              </span>
            </button>
          );
        })}
        {canMake && (
          <button role="menuitem" className={"lp-row lp-make" + (current === rows.length ? " active" : "")} onClick={() => void make()} onFocus={() => setActive(rows.length)} disabled={busy}>
            <span aria-hidden>+</span>
            <span className="lp-name">Make list “{typed}”</span>
          </button>
        )}
        {needle && !rows.length && !canMake && <p className="small muted lp-none">{isReserved(typed) ? `${FAV_NAME} is built in.` : typed.length > MAX_NAME ? `A list name can be at most ${MAX_NAME} characters long.` : "No list matches."}</p>}
      </div>
      {error && <p className="small lp-error">{error}</p>}
      <p className="lp-foot small muted">{last ? `Shift+L adds to “${last.name}”` : "Type a name to make a new list"}</p>
    </div>
  );
}
