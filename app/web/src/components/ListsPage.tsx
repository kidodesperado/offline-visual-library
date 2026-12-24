// The Lists tab: Favourites and the user's lists as cards, like a catalogue
// shelf (the cover is the first picture in My order), and a card that makes a new list. It is
// the way in when the sidebar is hidden.
import { useState } from "react";
import { Cover, ListKey } from "../api";
import { colorOf, FAV_NAME, useListActions, useLists } from "../lists";
import { listHref } from "../route";
import { NameBox } from "./MyLists";

function count(n: number, hidden: number): string {
  const s = `${n.toLocaleString("en-US")} ${n === 1 ? "picture" : "pictures"}`;
  return hidden ? `${s} · ${hidden.toLocaleString("en-US")} not shown` : s;
}

function Card({ k, name, color, cover, n, hidden }: { k: ListKey; name: string; color: string | null; cover: Cover; n: number; hidden: number }) {
  const acts = useListActions();
  return (
    <a
      className="work-card list-card"
      href={listHref(String(k))}
      onClick={(e) => {
        if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
        e.preventDefault();
        acts.open(k);
      }}
      title={`Open ${k === "fav" ? FAV_NAME : name}`}
    >
      <span className="work-cover">{cover?.thumb ? <img src={cover.thumb} alt="" loading="lazy" decoding="async" /> : <span className="work-nocover">{k === "fav" ? "Press F on a picture" : "Empty"}</span>}</span>
      <span className="work-title">
        {k === "fav" ? (
          <span className="lp-heart" aria-hidden>
            ♥
          </span>
        ) : (
          <span className="list-dot" style={{ background: colorOf(color || "c1") }} aria-hidden />
        )}{" "}
        {name}
      </span>
      <span className="work-meta">{count(n, hidden)}</span>
    </a>
  );
}

export function ListsPage() {
  const st = useLists();
  const acts = useListActions();
  const [adding, setAdding] = useState(false);
  const lists = st.data?.lists || [];
  return (
    <div className="page shelf lists-page">
      <div className="shelf-head">
        <h1>Lists</h1>
        {st.data && <span className="muted">{`${lists.length.toLocaleString("en-US")} ${lists.length === 1 ? "list" : "lists"} and Favourites`}</span>}
        <div className="spacer" />
        <button className="btn" onClick={() => setAdding(true)} title="Make a new list">
          + New list
        </button>
      </div>
      <p className="muted small lists-help">Keep pictures you want to come back to: press F for Favourites, L to put a picture in a list, or drag pictures onto a list in the sidebar.</p>
      {st.error && !st.data ? (
        <div className="empty">
          <p>{st.error}</p>
        </div>
      ) : !st.data ? (
        <p className="muted">Loading…</p>
      ) : (
        <div className="shelf-grid wide">
          <Card k="fav" name={FAV_NAME} color={null} cover={st.data.fav.cover} n={st.data.fav.count} hidden={st.data.fav.hidden} />
          {lists.map((l) => (
            <Card key={l.id} k={l.id} name={l.name} color={l.color} cover={l.cover} n={l.count} hidden={l.hidden} />
          ))}
          {adding ? (
            <div className="work-card list-card new">
              <span className="work-cover">
                <span className="work-nocover">New list</span>
              </span>
              <NameBox
                initial=""
                label="Name of the new list"
                placeholder="Name, e.g. To draw"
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
            <button className="work-card list-card new" onClick={() => setAdding(true)} title="Make a new list">
              <span className="work-cover">
                <span className="work-nocover list-plus" aria-hidden>
                  +
                </span>
              </span>
              <span className="work-title">New list</span>
              <span className="work-meta">‘To draw’, ‘Liked’, …</span>
            </button>
          )}
        </div>
      )}
    </div>
  );
}
