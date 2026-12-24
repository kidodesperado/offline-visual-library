// "Getting started" (Tools menu): how the library is used, step by step. Something to look at, the search
// model, then a tour with an example of everything out of this library. It opens by itself while nothing is
// in the library. "Show me" leads to the place in the app, and a line under the top bar leads back.
import { ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { addSamples, errorText, Facets, get, getGuide, Guide, GuidePart, ItemsPage, Progress, ShelfData, startPart, stopPart } from "../api";
import { andList, resultLine, sizeText, stepText, things, thingCount } from "../adding";
import { busyGuide, doneCount, doneItself, exampleFilter, exampleWords, look, partOf, partView, readTicks, secondsLeft, Seen, setTick, StepId, stepsOf, Stop, TOUR, tour, useTour } from "../guide";
import { useLibrary } from "../library";
import { prefs } from "../prefs";
import { EMPTY, href, navigate, workHref } from "../route";
import { adds, goings, useAdds } from "../uploads";

type Props = {
  books: number; // how many books the library has
  progress: Progress | null;
  refresh: number; // moves on when files came in
  onBack: () => void;
  onAdd: () => void; // the Add panel
  onShow: (id: StepId, to: string) => void; // "Show me": the place, with a line that leads back
  onShowAdded: (batch: string) => void;
  toast: (m: string) => void;
};

const SAMPLES = "Sample pictures"; // what the library calls the add of them
const num = (n: number) => n.toLocaleString("en-US");

/** A step's tick. One that is done by itself cannot be taken away. */
function Tick({ title, on, fixed, onChange }: { title: string; on: boolean; fixed: boolean; onChange: (on: boolean) => void }) {
  const hint = fixed ? "Done" : on ? "Take the tick away" : "Tick this step";
  return <input type="checkbox" className="guide-tick" checked={on} aria-disabled={fixed || undefined} onChange={(e) => !fixed && onChange(e.target.checked)} aria-label={`Done: ${title}`} title={hint} />;
}

export function GuidePage({ books, progress, refresh, onBack, onAdd, onShow, onShowAdded, toast }: Props) {
  const [g, setG] = useState<Guide | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ticks, setTicks] = useState(() => readTicks(prefs));
  useEffect(() => prefs.subscribe(() => setTicks(readTicks(prefs))), []);
  const { back, health } = useLibrary();
  const [seen, setSeen] = useState<Record<string, Seen>>({}); // how the downloads went on

  const take = useCallback((x: Guide) => {
    const at = Date.now();
    setSeen((old) => Object.fromEntries(x.parts.map((p) => [p.id, p.state === "downloading" ? look(old[p.id] || [], at, p.done) : []])));
    setG(x);
    setError(null);
  }, []);
  const busy = busyGuide(g);
  useEffect(() => {
    const c = new AbortController();
    let timer = 0;
    const ask = () =>
      void getGuide(c.signal).then(
        (x) => {
          take(x);
          if (busyGuide(x)) timer = window.setTimeout(ask, 1000);
        },
        (e: unknown) => {
          if ((e as Error).name === "AbortError") return;
          setError(errorText(e));
          timer = window.setTimeout(ask, 5000);
        },
      );
    ask();
    return () => {
      c.abort();
      window.clearTimeout(timer);
    };
  }, [busy, refresh, back, take]);

  // back from "Show me": the step it was about is in sight again, and its button has the focus
  const [from] = useState(tour.get);
  const placed = useRef(false);
  useEffect(() => {
    if (!g || !from || placed.current) return;
    placed.current = true;
    const card = document.getElementById(`guide-${from}`);
    card?.scrollIntoView({ block: "center" });
    card?.querySelector("button")?.focus({ preventScroll: true });
  }, [g, from]);

  const tick = (id: StepId, on: boolean) => setTicks(setTick(prefs, id, on));
  if (!g)
    return (
      <main className="page guide">
        <Head onBack={onBack} />
        {error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>}
      </main>
    );
  const { done, all } = doneCount(g, ticks);
  const steps = stepsOf(g);
  const ready = partOf(g, "search")?.state === "ready";
  const tickOf = (id: StepId, title: string) => <Tick title={title} on={doneItself(g, id) || ticks.includes(id)} fixed={doneItself(g, id)} onChange={(on) => tick(id, on)} />;

  const show = async (s: Stop) => {
    try {
      const to = await placeFor(s.id, g);
      tick(s.id, true);
      if (to === null) onAdd();
      else onShow(s.id, to);
    } catch (e) {
      toast(errorText(e));
    }
  };
  /** Is there something to show for this step? */
  const shows = (id: StepId): boolean =>
    id === "drive" || id === "help" || (id === "descriptions" ? partOf(g, "descriptions")?.state === "ready" : !g.empty && (id !== "similar" || ready) && (id !== "books" || books > 0));

  return (
    <main className="page guide">
      <Head onBack={onBack} count={`${done} of ${all} done`} />
      <p className="lead">
        This is your own library of pictures from books, films, games and folders. You find them by words, by colour and by what they show. Everything stays on this PC, and
        once it is set up it needs no internet. The files you add are copied: your own stay where they are.
      </p>
      {error && <p className="error">{error}</p>}

      <section className="guide-step" id="guide-add" aria-labelledby="guide-add-title">
        <h2 id="guide-add-title">
          {tickOf("add", "Put something in")}
          <span className="guide-n">1</span> Put something in
        </h2>
        <p>Choose pictures, videos, books (PDF, EPUB, CBZ) or a whole folder, or drop them anywhere on this window.</p>
        <Samples g={g} onAdd={onAdd} onShowAdded={onShowAdded} onChanged={take} toast={toast} />
      </section>

      <section className="guide-step" id="guide-search" aria-labelledby="guide-search-title">
        <h2 id="guide-search-title">
          {tickOf("search", "Get the search model")}
          <span className="guide-n">2</span> Get the search model
        </h2>
        <p>
          Two AI models can help you to find things. Each one is downloaded once and then works without the internet; none of your pictures leaves this PC. Everything else in the
          library works without them.
        </p>
        <div className="guide-parts">
          {g.parts.map((p) => (
            <Part key={p.id} p={p} seen={seen[p.id] || []} progress={progress} onChanged={take} toast={toast} />
          ))}
        </div>
        {g.parts.some((p) => p.state === "downloading" || p.state === "waiting") && (
          <p className="small muted">You can leave this page: the download goes on. It stops when the library is closed, and goes on from there when you start it again here.</p>
        )}
      </section>

      <section aria-labelledby="guide-tour-title">
        <h2 id="guide-tour-title" className="guide-tour-title">
          Then have a look around
        </h2>
        <p className="muted">{g.empty ? "As soon as something is in the library, “Show me” takes you to an example." : "“Show me” takes you to an example in your library, and a line at the top brings you back."}</p>
        <ul className="guide-tour">
          {TOUR.filter((s) => steps.includes(s.id)).map((s) => (
            <li key={s.id} id={`guide-${s.id}`} className="guide-card">
              <h3>
                {tickOf(s.id, s.title)}
                {s.title}
                <span className="guide-keys">
                  {s.keys.map((k) => (
                    <kbd key={k}>{k}</kbd>
                  ))}
                </span>
              </h3>
              <p>{s.id === "drive" && g.is_copy ? "This library is a copy on a drive. Favourites, lists and tags that you change here can be brought back when the drive is plugged into the PC with the main library." : s.text}</p>
              {s.id === "help" && health?.root && (
                <p className="small muted guide-root">
                  The library’s folder: <span className="break">{health.root}</span>
                </p>
              )}
              {shows(s.id) ? (
                <button className="btn small" onClick={() => void show(s)} aria-label={`Show me: ${s.title}`}>
                  Show me
                </button>
              ) : s.id === "books" && !g.empty ? (
                <p className="small muted">There is no book in the library yet.</p>
              ) : null}
            </li>
          ))}
        </ul>
        <p className="muted small">You find this page again in the Tools menu.</p>
      </section>
    </main>
  );
}

function Head({ count, onBack }: { count?: string; onBack: () => void }) {
  return (
    <div className="page-head">
      <h1>Getting started</h1>
      {count && <span className="muted guide-count">{count}</span>}
      <button className="btn ghost" onClick={onBack}>
        ← Back to the library
      </button>
    </div>
  );
}

/** Where "Show me" leads: an address with an example out of this library; null: the Add panel. */
async function placeFor(id: StepId, g: Guide): Promise<string | null> {
  const samples = g.samples.ids.length > 0;
  if (id === "descriptions") return null;
  if (id === "drive") return "/drive";
  if (id === "help") return "/stats";
  if (id === "books") {
    const shelf = (await get<ShelfData>("/api/works?shelf=books")).works;
    const book = shelf.find((w) => w.id !== null && w.counts.pictures > 0 && !w.broken) || shelf.find((w) => w.id !== null);
    return book ? workHref(book.id!) : "/books";
  }
  if (id === "words") {
    const cards = samples ? [] : (await get<ItemsPage>("/api/items?limit=60")).items;
    return href("grid", { ...EMPTY, q: exampleWords(samples, partOf(g, "search")?.state === "ready", cards), sort: "relevance" });
  }
  if (id === "filters") {
    const facets = (await get<Facets>("/api/facets?per_facet=3")).groups.flatMap((x) => x.facets);
    return href("grid", { ...EMPTY, tag: exampleFilter(facets) });
  }
  if (id === "similar") {
    const like = g.samples.ids[0] ?? (await get<ItemsPage>("/api/items?limit=1&kind=image&kind=page_region")).items[0]?.id;
    return like === undefined ? "/" : href("grid", { ...EMPTY, like: String(like), sort: "relevance" });
  }
  return "/";
}

/** The two ways to begin: files of the user's own, or the sample pictures. */
function Samples({ g, onAdd, onShowAdded, onChanged, toast }: { g: Guide; onAdd: () => void; onShowAdded: (batch: string) => void; onChanged: (g: Guide) => void; toast: (m: string) => void }) {
  const s = useAdds();
  const [asked, setAsked] = useState(false);
  const { state, bytes } = g.samples;
  const last = s.info?.batches.find((b) => b.label === SAMPLES);
  const going = goings(s).find((x) => x.batch.label === SAMPLES);
  const adding = state === "adding" || !!going; // also while their thumbnails are made
  const some = thingCount(g.samples) > 0;
  const start = async () => {
    if (asked) return;
    setAsked(true);
    try {
      await addSamples();
      await adds.refresh(); // the store watches it from now on
    } catch (e) {
      toast(errorText(e));
    }
    await getGuide().then(onChanged, () => undefined);
    setAsked(false);
  };
  return (
    <>
      <div className="row">
        <button className={"btn big" + (g.empty ? " primary" : "")} onClick={onAdd}>
          Add my pictures
        </button>
        {!some || adding ? null : state === "all" || (state === "some" && last?.state === "done") ? (
          <button className="btn big" onClick={() => (last?.state === "done" ? onShowAdded(last.id) : navigate("/"))}>
            Show the sample pictures
          </button>
        ) : (
          <button className="btn big" onClick={() => void start()} aria-disabled={asked || undefined}>
            {asked ? "Starting…" : state === "some" ? "Add the other sample pictures" : "Try it with sample pictures"}
          </button>
        )}
      </div>
      {adding ? (
        <div className="guide-progress">
          <Bar label="Adding the sample pictures" percent={going?.percent ?? 0} />
          <p className="small" aria-live="polite">
            Adding the sample pictures{going ? `: ${stepText(going).replace(/^[A-Z]/, (x) => x.toLowerCase())}` : "…"}
          </p>
        </div>
      ) : last?.state === "done" && last.result && (last.result.failed.length > 0 || last.result.error) ? (
        <p className="small warn">
          {resultLine(last.result)}. {last.result.error}
        </p>
      ) : some && state !== "all" ? (
        <p className="small muted">
          The samples were made for this app: {andList(things(g.samples))}, {sizeText(bytes)}. They stay in the library, like everything you add.
        </p>
      ) : null}
    </>
  );
}

function Bar({ label, percent }: { label: string; percent: number }) {
  const p = Math.floor(Math.max(0, Math.min(100, percent)));
  return (
    <div className="bar big" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={p}>
      <span style={{ width: `${p}%` }} />
    </div>
  );
}

/** One of the two downloads. */
function Part({ p, seen, progress, onChanged, toast }: { p: GuidePart; seen: Seen; progress: Progress | null; onChanged: (g: Guide) => void; toast: (m: string) => void }) {
  const [asked, setAsked] = useState(false);
  const v = partView(p, secondsLeft(seen, p.bytes));
  const act = async (f: (id: GuidePart["id"]) => Promise<Guide>) => {
    if (asked) return;
    setAsked(true);
    await f(p.id).then(onChanged, async (e: unknown) => {
      toast(errorText(e));
      await getGuide().then(onChanged, () => undefined);
    });
    setAsked(false);
  };
  const why = `guide-why-${p.id}`;
  return (
    <section className="guide-part" aria-label={p.title}>
      <h3>
        {p.title}
        {p.recommended && p.state !== "ready" && <span className="pill">Recommended</span>}
        <span className="guide-size small muted">{p.state === "ready" ? <Ready /> : sizeText(p.bytes)}</span>
      </h3>
      <p>{p.text}</p>
      {p.state === "downloading" && <Bar label={`Downloading ${p.title}`} percent={(100 * p.done) / p.bytes} />}
      <div className="row guide-act">
        {v.button && (
          <button className={"btn" + (p.recommended && !v.off ? " primary" : "")} onClick={() => !v.off && void act(startPart)} aria-disabled={v.off || asked || undefined} aria-describedby={v.line ? why : undefined}>
            {asked ? "Starting…" : v.button}
          </button>
        )}
        {v.stop && (
          <button className="btn" onClick={() => void act(stopPart)} aria-disabled={asked || undefined} aria-label={`${v.stop}: ${p.title}`}>
            {asked ? "Stopping…" : v.stop}
          </button>
        )}
        {v.line && (
          <span className={"small guide-line" + (v.bad ? " warn" : "")} id={why}>
            {v.line}
          </span>
        )}
      </div>
      {p.state === "ready" && <Afterwards id={p.id} progress={progress} />}
    </section>
  );
}

const Ready = () => (
  <span className="guide-ready">
    <span aria-hidden>✓ </span>Ready
  </span>
);

/** The model is here; the pictures that were there before it go through it now. */
function Afterwards({ id, progress }: { id: GuidePart["id"]; progress: Progress | null }): ReactNode {
  const q = id === "search" ? progress?.queue.embed : undefined;
  const d = id === "descriptions" ? progress?.descriptions : undefined;
  if (q && q.queued + q.running > 0)
    return (
      <p className="small muted">
        It is looking at your pictures now: {num(q.done)} of {num(q.done + q.queued + q.running)}.
      </p>
    );
  if (d?.pictures) return <p className="small muted">{(d.described ?? 0) < d.pictures ? `${num(d.described ?? 0)} of ${num(d.pictures)} pictures are described.` : "All pictures are described."}</p>;
  return null;
}

/** After "Show me": what to try here, and the way back. */
export function TourLine({ onGuide }: { onGuide: boolean }) {
  const id = useTour();
  useEffect(() => {
    if (onGuide) tour.set(null); // back on the page (not when "Show me" there sets the next step)
  }, [onGuide]);
  const s = TOUR.find((x) => x.id === id);
  if (!s || onGuide) return null;
  return (
    <div className="bar-line tour-line" role="status">
      <p>
        <strong>{s.title}.</strong> {s.tryIt}
      </p>
      <button className="btn small" onClick={() => navigate("/guide")}>
        Back to Getting started
      </button>
      <button className="icon-btn" onClick={() => tour.set(null)} aria-label="Put this line away" title="Put this line away">
        ✕
      </button>
    </div>
  );
}
