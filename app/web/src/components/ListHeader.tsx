// A list's page header, like a work's: the colour dot, the name (click to
// rename it in place), how many pictures it shows and hides, and a menu (Rename, Colour,
// Delete list). Favourites has a heart and no menu: it is built in.
import { useState } from "react";
import { ListInfo } from "../api";
import { colorOf, FAV_NAME, useListActions } from "../lists";
import { ListMenu, NameBox } from "./MyLists";

type Props = { fav: boolean; list: ListInfo | null; count: number; hidden: number };

export function ListHeader({ fav, list, count, hidden }: Props) {
  const acts = useListActions();
  const [renaming, setRenaming] = useState(false);
  const [menu, setMenu] = useState<{ x: number; y: number } | null>(null);
  const n = `${count.toLocaleString("en-US")} ${count === 1 ? "picture" : "pictures"}`;
  const hid = hidden ? ` · ${hidden.toLocaleString("en-US")} not shown (no longer in the library)` : "";
  return (
    <section className="work-head list-head" aria-label={fav ? FAV_NAME : `List ${list?.name ?? ""}`}>
      <div className="work-head-main">
        <p className="work-kind">{fav ? "Built-in list" : "List"}</p>
        {fav ? (
          <h1 className="work-head-title">
            <span className="lp-heart" aria-hidden>
              ♥
            </span>{" "}
            {FAV_NAME}
          </h1>
        ) : renaming && list ? (
          <h1 className="work-head-title">
            <NameBox
              initial={list.name}
              label={`New name for ${list.name}`}
              color={list.color}
              onDone={async (name) => {
                if (name && name !== list.name && !(await acts.rename(list.id, name))) return false;
                setRenaming(false);
                return true;
              }}
              onCancel={() => setRenaming(false)}
            />
          </h1>
        ) : (
          <h1 className="work-head-title">
            <button className="list-title-btn" onClick={() => setRenaming(true)} title="Click to rename">
              <span className="list-dot big" style={{ background: colorOf(list?.color || "c1") }} aria-hidden />
              {list?.name ?? "…"}
            </button>
          </h1>
        )}
        <p className="work-head-meta">
          {n}
          {hid}
          {fav ? " · recently added first" : ""}
        </p>
      </div>
      {!fav && list && (
        <div className="work-head-actions">
          <button
            className="btn ghost"
            aria-haspopup="menu"
            aria-label={`More for ${list.name}`}
            title="Rename, colour or delete this list"
            onClick={(e) => {
              const r = e.currentTarget.getBoundingClientRect();
              setMenu({ x: r.right - 200, y: r.bottom + 4 });
            }}
          >
            ⋯ List
          </button>
          {menu && <ListMenu list={list} x={menu.x} y={menu.y} onClose={() => setMenu(null)} onRename={() => setRenaming(true)} />}
        </div>
      )}
    </section>
  );
}
