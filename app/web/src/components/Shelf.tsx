// A catalogue shelf: the books, films, games or folders of the library as cover
// cards, with filter chips, a find box, a sort and keyboard moves (arrows, Enter opens, Space
// shows the covers large in quick look).
// The list comes whole from /api/works (a few hundred cards at most): sorting and finding
// happen here, so typing is instant. The shelf's choices live in the address (Back keeps them).
import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, get, ShelfData, WorkCard } from "../api";
import { folderHref, navigate, Shelf as ShelfName, workHref } from "../route";
import { fullUrl, valueKey } from "../view";
import { LookEntry, QuickLook } from "./QuickLook";

const NAMES: Record<ShelfName, { title: string; one: string; find: string }> = {
  books: { title: "Books", one: "book", find: "Find a book, author…" },
  films: { title: "Films and series", one: "film or series", find: "Find a film, director, year…" },
  games: { title: "Games", one: "game", find: "Find a game, developer, year…" },
  folders: { title: "Folders", one: "folder", find: "Find a folder…" },
};

const GROUPS: Partial<Record<ShelfName, { value: string; label: string }[]>> = {
  books: [
    { value: "artbook", label: "Artbooks" },
    { value: "reference", label: "Reference books" },
  ],
  films: [
    { value: "film", label: "Films" },
    { value: "series", label: "Series" },
  ],
};

const ORDERS = [
  { value: "title", label: "Title A–Z" },
  { value: "recent", label: "Recently added" },
  { value: "count", label: "Most pictures" },
  { value: "year", label: "Year, newest first" }, // films and games only: books and series have no year
];

const fold = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").replace(/\u0131/g, "i").toLowerCase();
const n = (x: number, one: string, many = one + "s") => `${x.toLocaleString("en-US")} ${x === 1 ? one : many}`;

/** A card's muted line; `countsOnly` for a work page's header (its title and credits say the rest). */
export function workLine(w: WorkCard, countsOnly = false): string {
  const c = w.counts;
  const parts: string[] = [];
  const about = (...x: (string | number | null | undefined)[]) => {
    if (!countsOnly) x.forEach((v) => v && parts.push(String(v)));
  };
  if (w.kind === "book") {
    if (w.broken) parts.push("Can't be opened"); // damaged, or protected with a password
    else if (w.note) parts.push("Its pages can't be shown"); // its page says why
    else if (!c.pages) parts.push("Not read yet");
    else parts.push(n(c.pages, "page"), n(c.pictures, "picture"));
  } else if (w.kind === "film" || w.kind === "series") {
    about(w.kind === "series" ? "Series" : w.year, w.credit);
    parts.push(n(c.stills ?? c.pictures, "still"));
  } else if (w.kind === "game") {
    about(w.year, w.credit);
    parts.push(n(c.screens ?? 0, "screen"));
    if (c.videos) parts.push(n(c.videos, "video"));
  } else {
    about(w.facet === "Collection" ? "Whole collection" : w.collection ? `In ${w.collection}` : "Folder");
    parts.push(n(c.pictures, "picture"));
  }
  return parts.join(" · ");
}

export const hrefOfWork = (w: WorkCard) => (w.id !== null ? workHref(w.id) : folderHref(w.name || w.title));

/** `refresh` moves on when new files came in: the shelf is read again in place. */
export function Shelf({ shelf, refresh }: { shelf: ShelfName; refresh: number }) {
  const [data, setData] = useState<ShelfData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const params = new URLSearchParams(window.location.search);
  const group = params.get("group") || "";
  const order = params.get("order") || "title";
  const urlFind = params.get("find") || "";
  const [find, setFind] = useState(urlFind);
  const scroller = useRef<HTMLDivElement>(null);
  const findRef = useRef<HTMLInputElement>(null);
  const names = NAMES[shelf];
  const groups = GROUPS[shelf] || [];
  const hasYear = shelf === "films" || shelf === "games";
  const [look, setLook] = useState<number | null>(null); // quick look over the covers

  useEffect(() => {
    const c = new AbortController();
    get<ShelfData>(`/api/works?shelf=${shelf}`, c.signal).then(
      (d) => {
        setData(d);
        setError(null);
      },
      (e: unknown) => {
        if ((e as Error).name !== "AbortError") setError(e instanceof ApiError ? e.message : String(e));
      },
    );
    return () => c.abort();
  }, [shelf, refresh]);

  // the shelf's choices go into the address (replace: typing makes no history entries)
  const setParam = (k: string, v: string) => {
    const p = new URLSearchParams(window.location.search);
    if (v) p.set(k, v);
    else p.delete(k);
    const s = p.toString();
    navigate(`/${shelf}${s ? "?" + s : ""}`, true);
  };
  // the address changed by something else (the tab clicked again, Back): the box follows it;
  // words being typed (not in the address yet) are not touched
  const sent = useRef(urlFind);
  useEffect(() => {
    if (urlFind !== sent.current) setFind(urlFind);
    sent.current = urlFind;
  }, [urlFind]);
  useEffect(() => {
    if (find === urlFind) return;
    const t = window.setTimeout(() => {
      sent.current = find.trim() ? find : "";
      setParam("find", sent.current);
    }, 250);
    return () => window.clearTimeout(t);
  }, [find]); // eslint-disable-line react-hooks/exhaustive-deps

  const shown = useMemo(() => {
    if (!data) return [];
    const needle = fold(find.trim());
    let list = data.works.filter((w) => (!group || w.group === group) && (!needle || fold([w.full_title || w.title, w.author, w.credit, w.year, w.collection].filter(Boolean).join(" ")).includes(needle)));
    const byTitle = (a: WorkCard, b: WorkCard) => a.title.localeCompare(b.title, "en", { sensitivity: "base", numeric: true });
    list = [...list].sort(
      order === "recent"
        ? (a, b) => (b.added_at || "").localeCompare(a.added_at || "") || byTitle(a, b)
        : order === "count"
          ? (a, b) => b.counts.pictures - a.counts.pictures || byTitle(a, b)
          : order === "year" && hasYear
            ? (a, b) => (b.year || 0) - (a.year || 0) || byTitle(a, b)
            : byTitle,
    );
    return list;
  }, [data, group, order, find, hasYear]);

  // Back from a work: the shelf scrolls to where it was (kept in this history entry, so a new
  // visit of the shelf starts at the top)
  const placed = useRef(false); // once: read again after an add, the shelf stays where it is
  useEffect(() => {
    if (!data || placed.current || !scroller.current) return;
    placed.current = true;
    const y = Number((window.history.state as { shelfScroll?: number } | null)?.shelfScroll || 0);
    if (y) scroller.current.scrollTop = y;
  }, [data]);
  const remember = () => {
    const y = scroller.current?.scrollTop || 0;
    window.history.replaceState({ ...((window.history.state as object | null) || {}), shelfScroll: y }, "");
  };

  const open = (w: WorkCard) => {
    remember();
    navigate(hrefOfWork(w));
  };

  // arrows move between cards, Enter opens (the card is a link), a letter types into the find box
  const onKey = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement;
    if (look !== null) return; // quick look has the keys
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (target.closest("input, select")) {
      if (e.key === "ArrowDown" && target === findRef.current) {
        e.preventDefault();
        scroller.current?.querySelector<HTMLElement>(".work-card")?.focus();
      }
      return;
    }
    const cards = Array.from(scroller.current?.querySelectorAll<HTMLElement>(".work-card") || []);
    const i = cards.indexOf(target);
    if (e.key === " " && !e.shiftKey && !e.repeat && i >= 0) {
      e.preventDefault(); // not a page scroll
      setLook(i); // Space on a card only: a focused button keeps its own Space
      return;
    }
    const vk = valueKey(e.key, { shift: e.shiftKey });
    if (vk === "toggle" || vk === "squint" || vk === "squintLevel") return; // V (black and white) and Q (squint) are views, not a find
    if (e.key.length === 1 && /\S/.test(e.key)) {
      findRef.current?.focus(); // the key lands in the box
      return;
    }
    if (!cards.length) return;
    const top = cards[0].offsetTop;
    const cols = Math.max(1, cards.filter((c) => c.offsetTop === top).length);
    let next: number | null = null;
    if (i < 0) next = ["ArrowRight", "ArrowDown", "ArrowLeft", "ArrowUp", "Home"].includes(e.key) ? 0 : null;
    else if (e.key === "ArrowRight") next = Math.min(cards.length - 1, i + 1);
    else if (e.key === "ArrowLeft") next = Math.max(0, i - 1);
    else if (e.key === "ArrowDown") next = Math.min(cards.length - 1, i + cols);
    else if (e.key === "ArrowUp") next = i - cols >= 0 ? i - cols : i;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = cards.length - 1;
    if (next !== null) {
      e.preventDefault();
      cards[next].focus();
      cards[next].scrollIntoView({ block: "nearest" });
    }
  };

  const total = data?.works.length ?? 0;
  const wide = shelf !== "books";
  // another list (find, group, order, a reload): the index means another card, so the look closes
  useEffect(() => setLook(null), [shown]);
  const lookEntries: LookEntry[] = useMemo(
    () =>
      shown.map((w, i) => ({
        id: w.cover?.id ?? -1 - i,
        kind: w.kind === "book" ? "book_page" : "image",
        title: w.title,
        thumb: w.cover?.thumb ?? null,
        w: w.cover?.w ?? null,
        h: w.cover?.h ?? null,
        where: [w.author, workLine(w)].filter(Boolean).join(" · "),
        full: w.cover ? fullUrl(w.cover.id, w.kind === "book" ? "book_page" : "image") : null,
      })),
    [shown],
  );
  // the look moves over the covers: the card behind follows, so closing leaves it focused
  const lookTo = (i: number) => {
    setLook(i);
    const card = scroller.current?.querySelectorAll<HTMLElement>(".work-card")[i];
    card?.scrollIntoView({ block: "nearest" });
  };
  const closeLook = () => {
    const i = look;
    setLook(null);
    if (i !== null) window.setTimeout(() => scroller.current?.querySelectorAll<HTMLElement>(".work-card")[i]?.focus({ preventScroll: true }));
  };

  return (
    <div className="page shelf" ref={scroller} onKeyDown={onKey}>
      <div className="shelf-head">
        <h1>{names.title}</h1>
        {data && <span className="muted">{shown.length === total ? n(total, names.one, shelf === "films" ? "films and series" : undefined) : `${shown.length} of ${total}`}</span>}
        <div className="spacer" />
        {groups.length > 0 && (
          <div className="seg" role="group" aria-label="Show">
            {[{ value: "", label: "All" }, ...groups].map((g) => (
              <button key={g.value} className={"seg-btn" + (group === g.value ? " on" : "")} aria-pressed={group === g.value} onClick={() => setParam("group", g.value)}>
                {g.label}
                {data && <span className="count">{(g.value ? data.works.filter((w) => w.group === g.value).length : total).toLocaleString("en-US")}</span>}
              </button>
            ))}
          </div>
        )}
        <input
          ref={findRef}
          className="shelf-find"
          type="search"
          placeholder={names.find}
          value={find}
          onChange={(e) => setFind(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") setFind("");
            if (e.key === "Enter" && shown.length === 1) open(shown[0]);
          }}
          aria-label={names.find}
        />
        <select className="select" value={hasYear || order !== "year" ? order : "title"} onChange={(e) => setParam("order", e.target.value === "title" ? "" : e.target.value)} aria-label="Sort">
          {ORDERS.filter((o) => o.value !== "year" || hasYear).map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      </div>
      {error && !data ? (
        <div className="empty">
          <p>{error}</p>
        </div>
      ) : !data ? (
        <p className="muted">Loading…</p>
      ) : total === 0 ? (
        <div className="empty">
          <p className="empty-title">No {shelf === "films" ? "films or series" : names.one + "s"} in the library yet.</p>
          <p>Press + Add (top right) to bring some in.</p>
          <div className="row">
            <button className="btn" onClick={() => navigate("/guide")}>
              Getting started
            </button>
          </div>
        </div>
      ) : shown.length === 0 ? (
        <div className="empty">
          <p>No {names.one} matches “{find.trim()}”.</p>
          <button
            className="btn"
            onClick={() => {
              setFind("");
              setParam("group", "");
            }}
          >
            Show all {names.title.toLowerCase()}
          </button>
        </div>
      ) : (
        <div className={"shelf-grid" + (wide ? " wide" : "")}>
          {shown.map((w) => (
            <a
              key={w.id ?? "f:" + w.name}
              className="work-card"
              href={hrefOfWork(w)}
              onClick={(e) => {
                if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
                e.preventDefault();
                open(w);
              }}
              title={w.full_title || w.title}
            >
              <span className="work-cover">
                {w.cover?.thumb ? <img src={w.cover.thumb} alt="" loading="lazy" decoding="async" /> : <span className="work-nocover">No cover</span>}
              </span>
              <span className="work-title">{w.title}</span>
              {w.author && <span className="work-author">{w.author}</span>}
              <span className="work-meta">{workLine(w)}</span>
            </a>
          ))}
        </div>
      )}
      {look !== null && lookEntries[look] && (
        <QuickLook
          entries={lookEntries}
          index={look}
          total={lookEntries.length}
          more={false}
          onIndex={lookTo}
          onClose={closeLook}
          onOpen={(i) => {
            setLook(null);
            open(shown[i]);
          }}
          openLabel={shelf === "folders" ? "Open folder" : shelf === "books" ? "Open book" : shelf === "games" ? "Open game" : "Open film"}
          onNeedMore={() => undefined}
        />
      )}
    </div>
  );
}
