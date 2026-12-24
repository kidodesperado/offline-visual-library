// "My lists": the sidebar's first section. Favourites first (fixed), then the
// user's lists in their order with a colour dot and a count; "+ New list" makes one in place.
// A row opens its list; its menu (right-click, or the ⋯ button) renames, recolours, moves or
// deletes it; rows can be dragged to reorder them, and pictures dragged from the grid onto a
// row go into that list (a drop never removes anything).
import { useEffect, useRef, useState } from "react";
import { ListInfo, ListKey } from "../api";
import { colorOf, FAV_NAME, LIST_COLORS, MAX_NAME, useListActions, useLists } from "../lists";
import { ITEMS_MIME } from "./Grid"; // pictures dragged from the grid (application/x-vl-items)

const LIST_MIME = "application/x-vl-list"; // a list row dragged to a new place

/** The ids a drag from the grid carries, or null for any other drag. */
export function droppedIds(e: React.DragEvent): number[] | null {
  try {
    const v = JSON.parse(e.dataTransfer.getData(ITEMS_MIME) || "null");
    return Array.isArray(v) ? v.filter((x): x is number => Number.isInteger(x)) : null;
  } catch {
    return null;
  }
}
const carries = (e: React.DragEvent, mime: string) => Array.from(e.dataTransfer.types).includes(mime);

type Props = {
  current: string; // the list shown ("" none, "fav", or an id)
  open: Record<string, boolean>;
  setOpen: (f: (o: Record<string, boolean>) => Record<string, boolean>) => void;
};

export function MyLists({ current, open, setOpen }: Props) {
  const st = useLists();
  const acts = useListActions();
  const isOpen = open["lists"] ?? true;
  const lists = st.data?.lists || [];
  const [adding, setAdding] = useState(false);
  const [renaming, setRenaming] = useState<number | null>(null);
  const [menu, setMenu] = useState<{ list: ListInfo; x: number; y: number } | null>(null);
  const [over, setOver] = useState<string | null>(null); // the row a drag is over
  const [moveTo, setMoveTo] = useState<{ id: number; before: boolean } | null>(null);
  const dragging = useRef<number | null>(null);

  const dropOn = (key: ListKey) => ({
    onDragOver: (e: React.DragEvent) => {
      if (carries(e, ITEMS_MIME)) {
        e.preventDefault();
        e.dataTransfer.dropEffect = "copy";
        setOver(String(key));
      } else if (key !== "fav" && carries(e, LIST_MIME) && dragging.current !== null && dragging.current !== key) {
        e.preventDefault();
        e.dataTransfer.dropEffect = "move";
        const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
        setMoveTo({ id: key as number, before: e.clientY < r.top + r.height / 2 });
      }
    },
    onDragLeave: (e: React.DragEvent) => {
      if ((e.currentTarget as HTMLElement).contains(e.relatedTarget as Node | null)) return;
      setOver(null);
      setMoveTo(null);
    },
    onDrop: (e: React.DragEvent) => {
      setOver(null);
      if (carries(e, ITEMS_MIME)) {
        e.preventDefault();
        const ids = droppedIds(e);
        if (ids?.length) void acts.act(key, "add", ids);
      } else if (carries(e, LIST_MIME) && moveTo && dragging.current !== null) {
        e.preventDefault();
        const moved = dragging.current;
        const order = lists.map((l) => l.id).filter((id) => id !== moved);
        const at = order.indexOf(moveTo.id) + (moveTo.before ? 0 : 1);
        order.splice(at, 0, moved);
        void acts.reorder(order, moved);
      }
      setMoveTo(null);
    },
  });

  return (
    <section className="facet my-lists" aria-label="My lists">
      <button className="facet-head" onClick={() => setOpen((o) => ({ ...o, lists: !isOpen }))} aria-expanded={isOpen}>
        <span className="chev" aria-hidden>
          {isOpen ? "▾" : "▸"}
        </span>
        My lists
      </button>
      {isOpen && (
        <div className="facet-body list-rows">
          <div className={"list-row" + (current === "fav" ? " on" : "") + (over === "fav" ? " drop" : "")} {...dropOn("fav")}>
            <button className="list-open" onClick={() => acts.open("fav")} aria-current={current === "fav" ? "page" : undefined} title="Open Favourites (press F on a picture to add it)">
              <span className="lp-heart" aria-hidden>
                ♥
              </span>
              <span className="value-label">{FAV_NAME}</span>
              <span className="count">{(st.data?.fav.count ?? 0).toLocaleString("en-US")}</span>
            </button>
          </div>
          {st.data && !lists.length && <p className="list-hint small muted">Make lists like ‘To draw’ or ‘Liked’. Press L on any picture.</p>}
          {lists.map((l, i) => (
            <div
              key={l.id}
              className={"list-row" + (current === String(l.id) ? " on" : "") + (over === String(l.id) ? " drop" : "") + (moveTo?.id === l.id ? (moveTo.before ? " move-before" : " move-after") : "")}
              draggable={renaming !== l.id}
              onDragStart={(e) => {
                if ((e.target as HTMLElement).closest("input")) return;
                dragging.current = l.id;
                e.dataTransfer.setData(LIST_MIME, String(l.id));
                e.dataTransfer.effectAllowed = "move";
              }}
              onDragEnd={() => {
                dragging.current = null;
                setMoveTo(null);
              }}
              onContextMenu={(e) => {
                e.preventDefault();
                setMenu({ list: l, x: e.clientX, y: e.clientY });
              }}
              {...dropOn(l.id)}
            >
              {renaming === l.id ? (
                <NameBox
                  initial={l.name}
                  label={`New name for ${l.name}`}
                  onDone={async (name) => {
                    if (name && name !== l.name && !(await acts.rename(l.id, name))) return false;
                    setRenaming(null);
                    return true;
                  }}
                  onCancel={() => setRenaming(null)}
                  color={l.color}
                />
              ) : (
                <>
                  <button className="list-open" onClick={() => acts.open(l.id)} aria-current={current === String(l.id) ? "page" : undefined} title={`Open ${l.name}. Drag pictures here to add them; drag the row to move it.`}>
                    <span className="list-dot" style={{ background: colorOf(l.color) }} aria-hidden />
                    <span className="value-label">{l.name}</span>
                    <span className="count">{l.count.toLocaleString("en-US")}</span>
                  </button>
                  <button
                    className="icon-btn list-more"
                    aria-label={`More for ${l.name}`}
                    aria-haspopup="menu"
                    title="Rename, colour, move or delete"
                    onClick={(e) => {
                      const r = e.currentTarget.getBoundingClientRect();
                      setMenu({ list: l, x: r.left, y: r.bottom + 2 });
                    }}
                  >
                    ⋯
                  </button>
                </>
              )}
              {menu?.list.id === l.id && (
                <ListMenu
                  list={l}
                  x={menu.x}
                  y={menu.y}
                  onClose={() => setMenu(null)}
                  onRename={() => setRenaming(l.id)}
                  onMove={
                    lists.length > 1
                      ? (d) => {
                          const order = lists.map((x) => x.id);
                          const j = i + d;
                          if (j < 0 || j >= order.length) return;
                          [order[i], order[j]] = [order[j], order[i]];
                          void acts.reorder(order, l.id);
                        }
                      : undefined
                  }
                  first={i === 0}
                  last={i === lists.length - 1}
                />
              )}
            </div>
          ))}
          {adding ? (
            <div className="list-row">
              <NameBox
                initial=""
                label="Name of the new list"
                placeholder="New list name"
                onDone={async (name) => {
                  if (!name) {
                    setAdding(false);
                    return true;
                  }
                  const r = await acts.create(name);
                  if (!r) return false;
                  setAdding(false);
                  return true;
                }}
                onCancel={() => setAdding(false)}
              />
            </div>
          ) : (
            <button className="link small list-new" onClick={() => setAdding(true)} title="Make a new list">
              + New list
            </button>
          )}
        </div>
      )}
    </section>
  );
}

/** A name box in place: Enter saves, Esc cancels, leaving it saves a changed name. */
export function NameBox(props: { initial: string; label: string; placeholder?: string; color?: string; onDone: (name: string) => Promise<boolean>; onCancel: () => void }) {
  const [v, setV] = useState(props.initial);
  const busy = useRef(false);
  const closed = useRef(false); // saved or cancelled: a blur that follows does nothing
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    ref.current?.focus();
    ref.current?.select();
  }, []);
  const done = async (leaving = false) => {
    if (busy.current || closed.current) return;
    busy.current = true;
    const ok = await props.onDone(v.trim().replace(/\s+/g, " "));
    busy.current = false;
    if (ok) closed.current = true;
    else if (leaving) cancel(); // clicked elsewhere: the toast says why it was not saved; the focus stays where the user went
    else ref.current?.focus(); // Enter: the box stays for another name
  };
  const cancel = () => {
    if (closed.current) return;
    closed.current = true;
    props.onCancel();
  };
  return (
    <span className="name-box">
      {props.color && <span className="list-dot" style={{ background: colorOf(props.color) }} aria-hidden />}
      <input
        ref={ref}
        value={v}
        maxLength={MAX_NAME}
        placeholder={props.placeholder}
        aria-label={props.label}
        onChange={(e) => setV(e.target.value)}
        onKeyDown={(e) => {
          e.stopPropagation(); // letters are text here, not app keys
          if (e.key === "Enter") {
            e.preventDefault();
            void done();
          } else if (e.key === "Escape") {
            e.preventDefault();
            cancel();
          }
        }}
        onBlur={() => {
          if (busy.current || closed.current) return;
          if (v.trim() && v.trim() !== props.initial) void done(true);
          else cancel();
        }}
      />
    </span>
  );
}

/** A list's menu: Rename, Colour (8 swatches), Move up, Move down, Delete list. */
export function ListMenu(props: { list: ListInfo; x: number; y: number; onClose: () => void; onRename: () => void; onMove?: (d: -1 | 1) => void; first?: boolean; last?: boolean }) {
  const acts = useListActions();
  const ref = useRef<HTMLDivElement>(null);
  const { onClose } = props;
  useEffect(() => {
    const back = document.activeElement as HTMLElement | null;
    ref.current?.querySelector<HTMLButtonElement>("button")?.focus();
    const down = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) onClose();
    };
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("pointerdown", down, true);
    window.addEventListener("keydown", key, true);
    return () => {
      window.removeEventListener("pointerdown", down, true);
      window.removeEventListener("keydown", key, true);
      if (back && document.contains(back) && (document.activeElement === document.body || !document.activeElement)) back.focus();
    };
  }, [onClose]);
  const run = (f: () => void) => () => {
    onClose();
    f();
  };
  return (
    <div
      className="menu list-menu"
      role="menu"
      ref={ref}
      aria-label={`${props.list.name}: list menu`}
      style={{ left: Math.min(props.x, window.innerWidth - 220), top: Math.min(props.y, window.innerHeight - 260) }}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          const all = Array.from(ref.current?.querySelectorAll<HTMLButtonElement>("button:not([disabled])") || []);
          const i = all.indexOf(document.activeElement as HTMLButtonElement);
          all[(i + (e.key === "ArrowDown" ? 1 : -1) + all.length) % all.length]?.focus();
        }
      }}
    >
      <button role="menuitem" onClick={run(props.onRename)}>
        Rename
      </button>
      <div className="menu-swatches" role="group" aria-label="Colour">
        {Object.entries(LIST_COLORS).map(([k, c]) => (
          <button
            key={k}
            role="menuitemradio"
            aria-checked={props.list.color === k}
            className={"swatch-btn" + (props.list.color === k ? " on" : "")}
            style={{ background: c.hex }}
            title={c.name}
            aria-label={`Colour: ${c.name}`}
            onClick={run(() => void acts.recolor(props.list.id, k))}
          />
        ))}
      </div>
      {props.onMove && (
        <>
          <button role="menuitem" disabled={props.first} onClick={run(() => props.onMove!(-1))}>
            Move up
          </button>
          <button role="menuitem" disabled={props.last} onClick={run(() => props.onMove!(1))}>
            Move down
          </button>
        </>
      )}
      <button role="menuitem" className="menu-danger" onClick={run(() => void acts.remove(props.list.id))} title="The pictures stay in the library; Undo brings the list back">
        Delete list
      </button>
    </div>
  );
}

export const LIST_NAME_MAX = MAX_NAME;
