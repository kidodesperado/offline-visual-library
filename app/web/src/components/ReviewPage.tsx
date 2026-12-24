// Book review screen: every book's pages with their pictures outlined,
// and the user's decisions: accept, reference book, no text pages, join / keep apart two
// facing pages, and per page or spread: page only, skip, draw boxes, drop a found picture.
// Every decision is stored on the server and survives re-runs.
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  BookReview,
  Box,
  get,
  ItemChoice,
  post,
  postJson,
  ReviewBook,
  ReviewPage as Page,
  ReviewRegion,
  ReviewSpread,
} from "../api";
import { valueLabel } from "../labels";
import { toCheckCount } from "../view";

/** `refresh` moves on when new files came in. */
type Props = { bookId: number | null; refresh: number; onOpenBook: (id: number | null) => void; onOpenWork: (id: number) => void; toast: (m: string) => void };

const REASONS: Record<string, string> = {
  split: "Shown as its pictures",
  spread: "Shown in its spread",
  text_page: "Text page (hidden)",
  empty_page: "Empty page (hidden)",
  skipped: "Skipped",
  page_only: "Page only",
  dropped: "Dropped",
  replaced: "Replaced by your boxes",
};

// regions hidden by the user's decisions (red); others are hidden automatically (grey)
const MINE = new Set(["skipped", "page_only", "dropped", "replaced"]);

// a page's state in a word, on its corner
const BADGES: Record<string, string> = {
  split: "Pictures",
  spread: "In spread",
  text_page: "Text",
  empty_page: "Empty",
  skipped: "Skipped",
  page_only: "Whole page",
};

function errorText(e: unknown): string {
  return e instanceof ApiError ? e.message : String(e);
}

export function ReviewPage({ bookId, refresh, onOpenBook, onOpenWork, toast }: Props) {
  return bookId === null ? <BookList refresh={refresh} onOpenBook={onOpenBook} /> : <BookView id={bookId} onBack={() => onOpenBook(null)} onOpenWork={onOpenWork} toast={toast} />;
}

// ------------------------------------------------------------------ the list of books

const LIST_FILTERS = [
  { key: "all", label: "All" },
  { key: "todo", label: "Not reviewed" },
  { key: "done", label: "Reviewed" },
  { key: "broken", label: "Can't be opened" }, // damaged, or protected with a password
] as const;
type ListSort = "title" | "pages" | "pictures" | "status";

function BookList({ refresh, onOpenBook }: { refresh: number; onOpenBook: (id: number) => void }) {
  const [books, setBooks] = useState<ReviewBook[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<(typeof LIST_FILTERS)[number]["key"]>("all");
  const [find, setFind] = useState("");
  const [sort, setSort] = useState<ListSort>("title");
  useEffect(() => {
    const c = new AbortController();
    get<{ books: ReviewBook[] }>("/api/books", c.signal).then(
      (r) => setBooks(r.books),
      (e: unknown) => (e as Error).name !== "AbortError" && setError(errorText(e)),
    );
    return () => c.abort();
  }, [refresh]);
  if (error && !books) return <main className="page"><p className="error">{error}</p></main>;
  if (!books) return <main className="page"><p className="muted">Loading the books…</p></main>;
  const count = (k: string) =>
    books.filter((b) => (k === "todo" ? !b.accepted : k === "done" ? !!b.accepted : k === "broken" ? b.broken : true)).length;
  const words = find.trim().toLowerCase();
  const shown = books
    .filter((b) => (filter === "todo" ? !b.accepted : filter === "done" ? !!b.accepted : filter === "broken" ? b.broken : true))
    .filter((b) => !words || b.title.toLowerCase().includes(words))
    .sort((a, b) =>
      sort === "pages"
        ? b.pages - a.pages
        : sort === "pictures"
          ? b.regions - a.regions
          : sort === "status"
            ? Number(!!a.accepted) - Number(!!b.accepted) || b.changes - a.changes || a.title.localeCompare(b.title)
            : a.title.localeCompare(b.title, "en", { sensitivity: "base" }),
    );
  const head = (key: ListSort, label: string, num = false) => (
    <th className={num ? "num" : undefined} aria-sort={sort === key ? (key === "title" ? "ascending" : "descending") : undefined}>
      <button className={"th-sort" + (sort === key ? " on" : "")} onClick={() => setSort(key)} title={`Sort by ${label.toLowerCase()}`}>
        {label}
      </button>
    </th>
  );
  return (
    <main className="page review">
      <div className="page-head">
        <h1>Review books</h1>
      </div>
      <p className="muted small review-intro">
        Check how each book was cut into pictures. Open a book to fix a page: keep the whole page, skip it, draw the pictures
        yourself or drop one. Your decisions are kept when the books are processed again.
      </p>
      {books.length === 0 ? (
        <p className="muted">No books in the library yet.</p>
      ) : (
        <>
          <div className="review-filters">
            <input className="shelf-find" type="search" placeholder="Find a book…" value={find} onChange={(e) => setFind(e.target.value)} aria-label="Find a book by its title" />
            {LIST_FILTERS.filter((f) => f.key !== "broken" || count("broken") > 0).map((f) => (
              <button key={f.key} className={"chip" + (filter === f.key ? " active" : "")} aria-pressed={filter === f.key} onClick={() => setFilter(f.key)}>
                {f.label} <span className="count">{count(f.key)}</span>
              </button>
            ))}
          </div>
          <table className="review-table">
            <thead>
              <tr>
                <th aria-label="Cover" />
                {head("title", "Book")}
                <th>Type</th>
                {head("pages", "Pages", true)}
                <th className="num" title="Pages shown, whole or as their pictures">Kept</th>
                {head("pictures", "Pictures", true)}
                <th className="num" title="Pages read as text and hidden">Text pages</th>
                <th className="num" title="Two facing pages shown as one picture">Spreads</th>
                {head("status", "Status")}
                <th aria-hidden />
              </tr>
            </thead>
            <tbody>
              {shown.map((b) => (
                <tr key={b.id} onClick={() => onOpenBook(b.id)} tabIndex={0} onKeyDown={(e) => e.key === "Enter" && onOpenBook(b.id)} title="Open this book to check its pages">
                  <td className="cover-cell">{b.cover?.thumb ? <img src={b.cover.thumb} alt="" loading="lazy" className="value-pic" /> : <span className="cover-none" />}</td>
                  <td className="book-cell">
                    <span className="book-title">{b.title}</span>
                    {b.broken && <span className="pill warn">Can't be opened</span>}
                    {b.broken && b.problem && <span className="small muted book-problem">{b.problem}</span>}
                  </td>
                  <td>{b.source ? valueLabel("Source", b.source) : ""}</td>
                  <td className="num">{b.pages}</td>
                  <td className="num">{b.kept}</td>
                  <td className="num">{b.regions}</td>
                  <td className="num">{b.text_pages}</td>
                  <td className="num">{b.spreads}</td>
                  <td>
                    {b.accepted ? <span className="pill done">Reviewed {b.accepted}</span> : <span className="pill todo">Not reviewed</span>}
                    {b.changes ? <span className="muted small"> · {b.changes} change{b.changes > 1 ? "s" : ""}</span> : null}
                  </td>
                  <td className="chev" aria-hidden>
                    ›
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {shown.length === 0 && <p className="muted">No book matches.</p>}
        </>
      )}
    </main>
  );
}

// ------------------------------------------------------------------ one book

type Entry = { kind: "page"; page: Page } | { kind: "spread"; spread: ReviewSpread };

const FILTERS = [
  { key: "all", label: "All" },
  { key: "pictures", label: "With pictures" },
  { key: "hidden", label: "Hidden pages" },
  { key: "changed", label: "Changed by you" },
  { key: "check", label: "To check" },
] as const;

function changed(d: ItemChoice): boolean {
  return !!(d.mode || d.boxes?.length || d.drop?.length);
}

function BookView({ id, onBack, onOpenWork, toast }: { id: number; onBack: () => void; onOpenWork: (id: number) => void; toast: (m: string) => void }) {
  const [b, setB] = useState<BookReview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["key"]>("all");
  const [editing, setEditingState] = useState<Entry | null>(null);
  const editingKey = useRef<string | null>(null); // which page the editor shows now (a late save must not jump back)
  const setEditing = useCallback((e: Entry | null) => {
    editingKey.current = e ? (e.kind === "page" ? "p" + e.page.id : "s" + e.spread.id) : null;
    setEditingState(e);
  }, []);
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    (signal?: AbortSignal) =>
      get<BookReview>(`/api/books/${id}/review`, signal).then(setB, (e: unknown) => {
        if ((e as Error).name !== "AbortError") setError(errorText(e));
      }),
    [id],
  );
  useEffect(() => {
    const c = new AbortController();
    load(c.signal);
    return () => c.abort();
  }, [load]);

  const entries: Entry[] = useMemo(() => {
    if (!b) return [];
    const spreadsAt = new Map(b.spreads.filter((s) => s.reason !== "gone").map((s) => [s.left, s]));
    const out: Entry[] = [];
    for (const p of b.pages) {
      const s = spreadsAt.get(p.n);
      if (s) out.push({ kind: "spread", spread: s });
      out.push({ kind: "page", page: p });
    }
    return out;
  }, [b]);

  const keyOf = (e: Entry) => (e.kind === "page" ? "p" + e.page.id : "s" + e.spread.id);
  const shown = entries.filter((e) => {
    const x = e.kind === "page" ? e.page : e.spread;
    if (filter === "pictures") return x.regions.some((r) => !r.hidden);
    if (filter === "hidden") return e.kind === "page" && x.hidden && !["split", "spread"].includes(x.reason || "");
    if (filter === "changed") return changed(x.decision);
    if (filter === "check") return false; // the pairs and stages to check are listed instead
    return true;
  });

  const decideBook = (body: Record<string, unknown>, done: string) => {
    setBusy(true);
    postJson(`/api/books/${id}/review`, body)
      .then(() => {
        toast(done);
        return load();
      }, (e: unknown) => toast(errorText(e)))
      .finally(() => setBusy(false));
  };
  const decidePair = useCallback(
    (left: number, right: number, join: boolean | null) => {
      setBusy(true);
      postJson(`/api/books/${id}/pair`, { left, right, join })
        .then(() => {
          toast(join === null ? `Pages ${left}-${right} decided automatically again` : join ? "Joined: applies at the next update" : "Kept apart: applies at the next update");
          return load();
        })
        .catch((e: unknown) => toast(errorText(e)))
        .finally(() => setBusy(false));
    },
    [id, load, toast],
  );
  const decideEvolution = (a: number, b: number, related: boolean) => {
    setBusy(true);
    postJson(`/api/books/${id}/evolution`, { a, b, related })
      .then(() => {
        toast(related ? "Grouped as stages of one design" : "Marked as not related");
        return load();
      }, (e: unknown) => toast(errorText(e)))
      .finally(() => setBusy(false));
  };
  const applyNow = () => {
    post("/api/update?do_import=false").then(
      () => toast("Processing started: Add (top right) shows how far it is"),
      (e: unknown) => toast(errorText(e)),
    );
  };

  // the last thing to check was decided: back to all pages (an empty "To check" list helps no one)
  const nothingToCheck = !!b && toCheckCount(b) === 0;
  useEffect(() => {
    if (nothingToCheck && filter === "check") setFilter("all");
  }, [nothingToCheck, filter]);

  if (error) return <main className="page"><p className="error">{error}</p></main>;
  if (!b) return <main className="page"><p className="muted">Loading the book…</p></main>;
  const c = b.counts;
  const reference = b.source === "Book (reference)";
  const textShown = b.decision.text_pages === "show";
  const pairsShown = new Set<string>();
  const toCheck = toCheckCount(b);
  const reveal = () =>
    post(`/api/items/${id}/reveal`).then(
      () => toast("Opened in File Explorer"),
      (e: unknown) => toast(errorText(e)),
    );
  return (
    <main className="page review">
      <nav className="crumbs small" aria-label="Where you are">
        <button className="link" onClick={onBack}>
          Review books
        </button>
        <span className="sep" aria-hidden>›</span>
        <span>{b.title}</span>
      </nav>
      <div className="page-head">
        <div className="review-title">
          {b.cover?.thumb && <img src={b.cover.thumb} alt="" className="review-cover value-pic" />}
          <div>
            <h1>{b.title}</h1>
            <p className="review-counts">
              {c.pages} pages → {c.kept} kept, {c.regions} pictures, {c.text_pages} text page{c.text_pages === 1 ? "" : "s"} hidden
              {c.empty_pages ? `, ${c.empty_pages} empty` : ""}
              {c.skipped ? `, ${c.skipped} skipped` : ""}
              {c.spreads ? ` · ${c.spreads} two-page spread${c.spreads === 1 ? "" : "s"}` : ""}
            </p>
            {b.problem && <p className="error small">{b.problem}</p>}
          </div>
        </div>
        <div className="row">
          {b.work_id && (
            <button className="btn" onClick={() => onOpenWork(b.work_id!)} title="The book's pictures and pages in book order">
              Browse this book
            </button>
          )}
          <button className="btn ghost" onClick={reveal} title="The book file in File Explorer">
            Show in Explorer
          </button>
          <button className="btn ghost" onClick={onBack}>
            ← All books
          </button>
        </div>
      </div>
      <div className="review-actions">
        <button className={"btn" + (b.decision.accepted ? " active" : "")} disabled={busy}
          onClick={() => decideBook({ accepted: !b.decision.accepted }, b.decision.accepted ? "Marked as not reviewed" : "Marked as reviewed")}
          title={b.decision.accepted ? "Click to mark it as not reviewed again" : "You checked this book's pages"}>
          {b.decision.accepted ? `✓ Reviewed ${b.decision.accepted}` : "Mark as reviewed"}
        </button>
        <div className="seg-field">
          <span className="muted small">Book type</span>
          <div className="seg" role="group" aria-label="Book type">
            <button className={"seg-btn" + (!reference ? " on" : "")} aria-pressed={!reference} disabled={busy} onClick={() => reference && decideBook({ reference: false }, "Now an artbook")} title="Art of a film, game or artist: filed under Artbook">
              Artbook
            </button>
            <button className={"seg-btn" + (reference ? " on" : "")} aria-pressed={reference} disabled={busy} onClick={() => !reference && decideBook({ reference: true }, "Now a reference book")} title="Encyclopedias, magazines, how-to books: filed under Reference book">
              Reference book
            </button>
          </div>
          {b.decision.reference !== undefined ? (
            <button className="link small" disabled={busy} onClick={() => decideBook({ reference_auto: true }, "Book type guessed from the title again")} title="Forget your choice and guess the type from the title">
              Guess from the title
            </button>
          ) : (
            <span className="muted small">guessed from the title</span>
          )}
        </div>
        <div className="seg-field">
          <span className="muted small">Text pages</span>
          <div className="seg" role="group" aria-label="Text pages">
            <button className={"seg-btn" + (!textShown ? " on" : "")} aria-pressed={!textShown} disabled={busy} onClick={() => textShown && decideBook({ text_pages: false }, "Text pages hidden again")} title="Pages of text are left out of the pictures">
              Hidden
            </button>
            <button className={"seg-btn" + (textShown ? " on" : "")} aria-pressed={textShown} disabled={busy} onClick={() => !textShown && decideBook({ text_pages: true }, "Text pages shown")} title="Show them if the reader mistook pictures for text">
              Shown
            </button>
          </div>
        </div>
        {b.needs_update && (
          <span className="review-pending">
            Some changes apply at the next update{b.pending + b.due ? ` (${b.pending + b.due} step${b.pending + b.due === 1 ? "" : "s"} to do)` : ""}.
            <button className="btn small" onClick={applyNow}>Process now</button>
          </span>
        )}
      </div>

      <div className="review-filters">
        {FILTERS.filter((f) => f.key !== "check" || toCheck > 0).map((f) => (
          <button key={f.key} className={"chip" + (filter === f.key ? " active" : "")} aria-pressed={filter === f.key} onClick={() => setFilter(f.key)}>
            {f.label}
            {f.key === "check" && <span className="count">{toCheck}</span>}
          </button>
        ))}
        <span className="muted small">{filter === "check" ? "spreads and design stages the reader was unsure about" : `${shown.length} shown · click a page to change it`}</span>
      </div>

      {filter === "check" && (b.possible.length > 0 || Object.keys(b.pairs).length > 0) && (
        <section className="review-pairs">
          <h2>Two-page spreads to check</h2>
          <ul>
            {b.possible.map((p) => {
              const k = `${p.left}-${p.right}`;
              pairsShown.add(k);
              return <PairRow key={k} left={p.left} right={p.right} note={`seam match ${Math.round(p.score * 100)}%`} join={b.pairs[k]} busy={busy} onDecide={decidePair} />;
            })}
            {Object.entries(b.pairs)
              .filter(([k]) => !pairsShown.has(k))
              .map(([k, join]) => {
                const [l, r] = k.split("-").map(Number);
                return <PairRow key={k} left={l} right={r} note="your decision" join={join} busy={busy} onDecide={decidePair} />;
              })}
          </ul>
        </section>
      )}

      {filter === "check" && b.evolution.length > 0 && (
        <section className="review-pairs">
          <h2>Design stages to check</h2>
          <p className="muted small">Are these the same design at different stages (sketch, value study, final)?</p>
          <ul className="evo-list">
            {b.evolution.map((p) => (
              <li key={`${p.a}-${p.b}`}>
                <a href={`/item/${p.a}`} target="_blank" rel="noreferrer" className="evo-thumb" title={`Open p. ${p.a_page ?? "?"}`}>
                  <img src={`/api/items/${p.a}/thumb`} alt={`p. ${p.a_page ?? "?"}`} loading="lazy" />
                </a>
                <a href={`/item/${p.b}`} target="_blank" rel="noreferrer" className="evo-thumb" title={`Open p. ${p.b_page ?? "?"}`}>
                  <img src={`/api/items/${p.b}/thumb`} alt={`p. ${p.b_page ?? "?"}`} loading="lazy" />
                </a>
                <span className="muted small">
                  {p.a_page === p.b_page ? `p. ${p.a_page ?? "?"} · picture 1 and picture 2` : `p. ${p.a_page ?? "?"} and p. ${p.b_page ?? "?"}`}
                </span>
                <button className="btn small" disabled={busy} onClick={() => decideEvolution(p.a, p.b, true)}>Same design</button>
                <button className="btn small" disabled={busy} onClick={() => decideEvolution(p.a, p.b, false)}>Not related</button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <div className="review-grid">
        {shown.map((e) => (
          <PageCard key={keyOf(e)} entry={e} onOpen={setEditing} onPair={decidePair} />
        ))}
      </div>
      {editing && (
        <Editor
          entry={editing}
          busy={busy}
          joinable={editing.kind === "page" && !editing.page.spread ? joinable(b, editing.page.n) : []}
          onClose={() => setEditing(null)}
          onPair={decidePair}
          onStep={(d) => {
            // through the pages the filter shows; from a page that left it, the nearest one that way
            const all = entries.map(keyOf);
            const at = all.indexOf(keyOf(editing));
            const pos = new Map(all.map((k, n) => [k, n]));
            const list = shown.map((e) => ({ e, n: pos.get(keyOf(e)) ?? 0 }));
            const next = d > 0 ? list.find((x) => x.n > at) : [...list].reverse().find((x) => x.n < at);
            if (next) setEditing(next.e);
          }}
          onSaved={async (msg) => {
            toast(msg);
            const was = keyOf(editing);
            const fresh = await get<BookReview>(`/api/books/${id}/review`);
            setB(fresh);
            if (editingKey.current !== was) return; // the user moved on (or closed) meanwhile
            const same = editing.kind === "page" ? fresh.pages.find((p) => p.id === editing.page.id) : fresh.spreads.find((s) => s.id === editing.spread.id);
            setEditing(same ? (editing.kind === "page" ? { kind: "page", page: same as Page } : { kind: "spread", spread: same as ReviewSpread }) : null);
          }}
        />
      )}
    </main>
  );
}

function PairRow({ left, right, note, join, busy, onDecide }: {
  left: number;
  right: number;
  note: string;
  join: boolean | undefined;
  busy: boolean;
  onDecide: (l: number, r: number, join: boolean | null) => void;
}) {
  return (
    <li>
      <span>
        Pages {left}–{right} <span className="muted small">({note})</span>
      </span>
      <button className={"btn small" + (join === true ? " active" : "")} disabled={busy} onClick={() => onDecide(left, right, true)}>Join</button>
      <button className={"btn small" + (join === false ? " active" : "")} disabled={busy} onClick={() => onDecide(left, right, false)}>Keep separate</button>
      {join !== undefined && (
        <button className="btn ghost small" disabled={busy} onClick={() => onDecide(left, right, null)}>Automatic</button>
      )}
    </li>
  );
}

/** The neighbours a page (not in a spread) can be joined with: they exist, are in no spread
 * and in no joined pair of the user's. */
function joinable(b: BookReview, n: number): number[] {
  const byN = new Map(b.pages.map((p) => [p.n, p]));
  const joined = (m: number) => Object.entries(b.pairs).some(([k, j]) => j && k.split("-").map(Number).includes(m));
  if (byN.get(n)?.reason === "skipped") return []; // a skipped page pairs with nothing
  return [n - 1, n + 1].filter((m) => {
    const p = byN.get(m);
    return p && !p.spread && p.reason !== "skipped" && !joined(m) && !joined(n);
  });
}

function Outline({ r }: { r: ReviewRegion }) {
  // red: hidden by your decision; grey dotted: hidden automatically (for example a piece shown in its spread)
  const [x, y, w, h] = r.box;
  const cls = "outline" + (r.hidden ? (MINE.has(r.reason || "") ? " off" : " auto") : "") + (r.key.startsWith("m") ? " mine" : "");
  return <span className={cls} style={{ left: `${x * 100}%`, top: `${y * 100}%`, width: `${w * 100}%`, height: `${h * 100}%` }} title={r.hidden ? REASONS[r.reason || ""] || r.reason || "" : "Picture"} />;
}

const PageCard = memo(function PageCard({ entry, onOpen, onPair }: {
  entry: Entry;
  onOpen: (e: Entry) => void;
  onPair: (l: number, r: number, join: boolean | null) => void;
}) {
  const x = entry.kind === "page" ? entry.page : entry.spread;
  const label = entry.kind === "page" ? `p. ${entry.page.n}` : `Spread ${entry.spread.left}–${entry.spread.right}`;
  const shownRegions = x.regions.filter((r) => !r.hidden).length;
  const status = x.hidden ? BADGES[x.reason || ""] || REASONS[x.reason || ""] || x.reason : shownRegions ? "Page and pictures" : "Whole page";
  const dim = x.hidden && x.reason !== "split";
  return (
    <div className={"review-card" + (entry.kind === "spread" ? " spread" : "") + (dim ? " dim" : "") + (changed(x.decision) ? " changed" : "")}>
      <button className="review-thumb" onClick={() => onOpen(entry)} title={`${label}: ${REASONS[x.reason || ""] || status}. Click to change it.`}>
        <span className="review-pic">
          {x.thumb ? <img src={x.thumb} alt={label} loading="lazy" draggable={false} /> : <span className="tile-missing">No thumbnail yet</span>}
          {x.thumb && x.regions.map((r) => <Outline key={r.id} r={r} />)}
        </span>
        <span className="review-badge">{status}</span>
        {changed(x.decision) && <span className="review-badge changed">Changed</span>}
      </button>
      <div className="review-meta">
        <b>{label}</b>
        {shownRegions > 0 && <span> · {shownRegions} picture{shownRegions === 1 ? "" : "s"}</span>}
        {entry.kind === "spread" && (
          <button className="btn ghost small" onClick={() => onPair(entry.spread.left, entry.spread.right, false)}>Keep pages separate</button>
        )}
      </div>
    </div>
  );
});

// ------------------------------------------------------------------ the page editor

type Drag = { kind: "new" | "move" | "size"; index: number; x0: number; y0: number; start: Box };

const r5 = (v: number) => Math.round(v * 1e5) / 1e5; // the server keeps 5 decimals

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(Math.max(v, lo), hi);
}

function clampBox([x, y, w, h]: Box): Box {
  const nx = clamp(x, 0, 0.99);
  const ny = clamp(y, 0, 0.99);
  return [r5(nx), r5(ny), r5(clamp(w, 0, 1 - nx)), r5(clamp(h, 0, 1 - ny))];
}

function iou(a: Box, b: Box): number {
  const ix = Math.max(0, Math.min(a[0] + a[2], b[0] + b[2]) - Math.max(a[0], b[0]));
  const iy = Math.max(0, Math.min(a[1] + a[3], b[1] + b[3]) - Math.max(a[1], b[1]));
  const i = ix * iy;
  const u = a[2] * a[3] + b[2] * b[3] - i;
  return u > 0 ? i / u : 0;
}

const covers = (drop: Box[], box: Box) => drop.some((b) => iou(b, box) >= 0.5); // as the server matches them

function norm(d: ItemChoice): string {
  return JSON.stringify({ mode: d.mode || null, boxes: d.mode ? [] : d.boxes || [], drop: d.mode || d.boxes?.length ? [] : d.drop || [] });
}

/** The largest size of a w:h frame inside the element (the page is never stretched). */
function useFit(w: number, h: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<[number, number]>([0, 0]);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const fit = () => {
      const cw = el.clientWidth - 32;
      const ch = el.clientHeight - 32;
      const k = Math.max(0, Math.min(cw / Math.max(w, 1), ch / Math.max(h, 1)));
      setSize([Math.floor(w * k), Math.floor(h * k)]);
    };
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, [w, h]);
  return { ref, size };
}

function Editor({ entry, busy, joinable, onClose, onStep, onSaved, onPair }: {
  entry: Entry;
  busy: boolean;
  joinable: number[];
  onClose: () => void;
  onStep: (d: number) => void;
  onSaved: (msg: string) => Promise<void>;
  onPair: (l: number, r: number, join: boolean | null) => void;
}) {
  const x = entry.kind === "page" ? entry.page : entry.spread;
  const title = entry.kind === "page" ? `Page ${entry.page.n}` : `Spread ${entry.spread.left}–${entry.spread.right}`;
  const found = x.regions.filter((r) => !r.key.startsWith("m"));
  const saved = norm(x.decision);
  const [mode, setMode] = useState<ItemChoice["mode"] | null>(x.decision.mode || null);
  const [boxes, setBoxes] = useState<Box[]>(x.decision.boxes || []);
  const [drop, setDrop] = useState<Box[]>(x.decision.drop || []);
  const [drawing, setDrawing] = useState(false);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const frame = useRef<HTMLDivElement>(null);
  const { ref: stage, size } = useFit(x.w || 1, x.h || 1);

  useEffect(() => {
    // another page, or this one saved: start from what the server keeps
    setMode(x.decision.mode || null);
    setBoxes(x.decision.boxes || []);
    setDrop(x.decision.drop || []);
    setDrawing(false);
    setErr(null);
  }, [x.id, saved]); // eslint-disable-line react-hooks/exhaustive-deps

  const current: ItemChoice = {
    ...(mode ? { mode } : {}),
    ...(boxes.length && !mode ? { boxes } : {}),
    ...(drop.length && !mode && !boxes.length ? { drop } : {}),
  };
  const dirty = norm(current) !== saved;
  const leave = useCallback(
    (go: () => void) => {
      if (saving) return; // wait for the save
      if (!dirty || window.confirm("Leave without saving your changes to this page?")) go();
    },
    [dirty, saving],
  );

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest?.("textarea, select, input:not([type=radio]):not([type=checkbox])")) return;
      if (e.key === "Escape") leave(onClose);
      else if (e.key === "ArrowRight") leave(() => onStep(1));
      else if (e.key === "ArrowLeft") leave(() => onStep(-1));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, onStep, leave]);

  const at = (e: React.PointerEvent): [number, number] => {
    const r = frame.current!.getBoundingClientRect();
    return [clamp((e.clientX - r.left) / r.width, 0, 1), clamp((e.clientY - r.top) / r.height, 0, 1)];
  };
  const onDown = (e: React.PointerEvent) => {
    if (!drawing || e.button !== 0) return;
    const [px, py] = at(e);
    frame.current!.setPointerCapture(e.pointerId);
    setMode(null);
    setBoxes((bs) => {
      setDrag({ kind: "new", index: bs.length, x0: px, y0: py, start: [px, py, 0, 0] });
      return [...bs, [px, py, 0, 0]];
    });
  };
  const startEdit = (e: React.PointerEvent, index: number, kind: "move" | "size") => {
    if (e.button !== 0) return;
    e.stopPropagation();
    const [px, py] = at(e);
    frame.current!.setPointerCapture(e.pointerId);
    setDrag({ kind, index, x0: px, y0: py, start: boxes[index] });
  };
  const onMove = (e: React.PointerEvent) => {
    if (!drag) return;
    const [px, py] = at(e);
    const [sx, sy, sw, sh] = drag.start;
    let nb: Box;
    if (drag.kind === "new") nb = clampBox([Math.min(drag.x0, px), Math.min(drag.y0, py), Math.abs(px - drag.x0), Math.abs(py - drag.y0)]);
    else if (drag.kind === "move") nb = [r5(clamp(sx + px - drag.x0, 0, 1 - sw)), r5(clamp(sy + py - drag.y0, 0, 1 - sh)), sw, sh]; // keeps its size
    else nb = clampBox([sx, sy, Math.max(sw + px - drag.x0, 0.01), Math.max(sh + py - drag.y0, 0.01)]);
    setBoxes((bs) => bs.map((b, i) => (i === drag.index ? nb : b)));
  };
  const onUp = () => {
    if (drag?.kind === "new") setBoxes((bs) => bs.filter((b) => b[2] >= 0.01 && b[3] >= 0.01));
    setDrag(null);
  };
  const toggleDrop = (r: ReviewRegion) => {
    if (boxes.length || mode) return;
    setDrop((d) => (covers(d, r.box) ? d.filter((b) => iou(b, r.box) < 0.5) : [...d, r.box.map(r5) as Box]));
  };

  const save = (choice: ItemChoice, msg: string) => {
    setSaving(true);
    setErr(null);
    postJson(`/api/review/items/${x.id}`, choice)
      .then(() => onSaved(msg))
      .catch((e: unknown) => setErr(errorText(e)))
      .finally(() => setSaving(false));
  };
  // pictures hidden automatically (a piece shown in its spread) are not the user's to drop here
  const autoHidden = (r: ReviewRegion) => r.hidden && !MINE.has(r.reason || "");
  const kept = found.filter((r) => !autoHidden(r) && !covers(drop, r.box)).length;
  const n = entry.kind === "page" ? entry.page.n : 0;

  return (
    <div className="review-editor" role="dialog" aria-label={title}>
      <div className="review-editor-bar">
        <b>{title}</b>
        <span className="muted small">{x.hidden ? REASONS[x.reason || ""] || x.reason : "Shown in the library"}</span>
        <div className="spacer" />
        <button className="btn ghost" disabled={saving} onClick={() => leave(() => onStep(-1))} title="Previous (←)">‹</button>
        <button className="btn ghost" disabled={saving} onClick={() => leave(() => onStep(1))} title="Next (→)">›</button>
        <button className="btn ghost" disabled={saving} onClick={() => leave(onClose)}>Close</button>
      </div>
      <div className="review-editor-body">
        <div className="review-stage" ref={stage}>
          <div
            ref={frame}
            className={"review-frame" + (drawing ? " drawing" : "")}
            onPointerDown={onDown}
            onPointerMove={onMove}
            onPointerUp={onUp}
            onPointerCancel={onUp}
            style={{ width: size[0], height: size[1] }}
          >
            <img src={x.image} alt={title} draggable={false} />
            {!boxes.length && !mode && found.map((r) => {
              const [bx, by, bw, bh] = r.box;
              const style = { left: `${bx * 100}%`, top: `${by * 100}%`, width: `${bw * 100}%`, height: `${bh * 100}%` };
              if (autoHidden(r)) return <span key={r.id} className="outline auto" style={style} title={REASONS[r.reason || ""] || r.reason || ""} />;
              if (drawing) return <span key={r.id} className={"outline" + (covers(drop, r.box) ? " off" : "")} style={style} />; // the press draws
              const off = covers(drop, r.box);
              return (
                <button key={r.id} className={"outline found" + (off ? " off" : "")} style={style}
                  onPointerDown={(e) => e.stopPropagation()}
                  onClick={(e) => {
                    e.stopPropagation();
                    toggleDrop(r);
                  }}
                  title={off ? "Dropped: click to keep" : "Click to drop this picture"} />
              );
            })}
            {!mode && boxes.map((b, i) => (
              <div key={i} className="outline mine edit" style={{ left: `${b[0] * 100}%`, top: `${b[1] * 100}%`, width: `${b[2] * 100}%`, height: `${b[3] * 100}%` }}
                onPointerDown={(e) => startEdit(e, i, "move")}>
                <span className="box-no">{i + 1}</span>
                <button className="box-x" title="Remove this box" onPointerDown={(e) => e.stopPropagation()}
                  onClick={(e) => {
                    e.stopPropagation();
                    setBoxes((bs) => bs.filter((_, k) => k !== i));
                  }}>×</button>
                <span className="box-size" onPointerDown={(e) => startEdit(e, i, "size")} />
              </div>
            ))}
          </div>
        </div>
        <aside className="review-tools">
          <h3>This {entry.kind === "page" ? "page" : "spread"}</h3>
          <label className="radio">
            <input type="radio" checked={!mode && !boxes.length} onChange={() => { setMode(null); setBoxes([]); setDrawing(false); }} />
            Pictures as found{found.length ? ` (${kept})` : ""}
          </label>
          <p className="muted small">Click a picture's outline to drop it (for example a logo or a cut-off piece). Grey dotted outlines are shown in the spread.</p>
          <label className="radio">
            <input type="radio" checked={mode === "page_only"} onChange={() => { setMode("page_only"); setDrawing(false); }} />
            Page only: the whole {entry.kind === "page" ? "page" : "spread"} is one picture
          </label>
          <label className="radio">
            <input type="radio" checked={mode === "skip"} onChange={() => { setMode("skip"); setDrawing(false); }} />
            Skip: leave it out of the library
          </label>
          <label className="radio">
            <input type="radio" checked={!mode && boxes.length > 0} onChange={() => { setMode(null); setDrawing(true); }} />
            My own boxes{boxes.length ? ` (${boxes.length})` : ""}
          </label>
          <button className={"btn" + (drawing ? " active" : "")} onClick={() => { setDrawing((d) => !d); setMode(null); }}>
            {drawing ? "Drawing: drag on the page" : "Draw a box"}
          </button>
          <p className="muted small">Drag a box to move it, its corner to resize it.</p>
          {joinable.length > 0 && mode !== "skip" && (
            <>
              <h3 className="tools-gap">Two-page spread</h3>
              <p className="muted small">This page and the next or previous one are one picture:</p>
              <div className="tools-row">
                {joinable.map((m) => (
                  <button key={m} className="btn small" disabled={busy} onClick={() => onPair(Math.min(m, n), Math.max(m, n), true)}>
                    Join with p. {m}
                  </button>
                ))}
              </div>
            </>
          )}
          {err && <p className="error small">{err}</p>}
          <div className="review-tools-end">
            <button className="btn" disabled={saving || !dirty} onClick={() => save(current, "Saved")}>Save</button>
            <button className="btn ghost" disabled={saving || !changed(x.decision)} onClick={() => save({}, "Back to automatic")}>
              Reset to automatic
            </button>
          </div>
        </aside>
      </div>
    </div>
  );
}
