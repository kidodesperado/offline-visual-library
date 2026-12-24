// Stats page: the pictures as the grid counts them (by Source and Type, each row
// opens those pictures), what is hidden and why, works per shelf, disk use and processing.
import { useEffect, useState } from "react";
import { ApiError, get, Progress, Stats } from "../api";
import { SOURCE_LABELS, STEP_LABELS, valueLabel } from "../labels";
import { EMPTY, href, navigate, workHref } from "../route";
import { DiskUse } from "./DiskUse";

const WORK_ROWS: { key: string; label: string; shelf: string }[] = [
  { key: "book", label: "Books", shelf: "/books" },
  { key: "film", label: "Films", shelf: "/films" },
  { key: "series", label: "Series", shelf: "/films" },
  { key: "game", label: "Games", shelf: "/games" },
];

// why pictures are not in the grid, in plain words
const HIDDEN_LABELS: Record<string, string> = {
  split: "Pages shown as the pictures cut from them",
  spread: "Pages and pieces shown in their two-page spread",
  text_page: "Pages of text",
  empty_page: "Empty pages",
  skipped: "Pages you skipped",
  page_only: "Pictures you replaced by the whole page",
  dropped: "Pictures you dropped",
  replaced: "Pictures replaced by your own boxes",
};

const IMPORT_MODE: Record<string, string> = {
  move: "New files are moved into the library folder",
  copy: "New files are copied into the library folder (the originals stay where they were)",
};

function n(x: number): string {
  return x.toLocaleString("en-US");
}

type Props = { progress: Progress | null; version?: string | null; isCopy?: boolean; onBack: () => void; toast: (m: string) => void };

export function StatsPage({ progress, version = null, isCopy = false, onBack, toast }: Props) {
  const [s, setS] = useState<Stats | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // numbers older than a minute are shown at once while the server counts again; ask again until
    // the new ones are in, so the grid totals are never left stale
    const c = new AbortController();
    let timer = 0;
    let tries = 0;
    const load = () =>
      get<Stats>("/api/stats", c.signal).then(
        (r) => {
          setS(r);
          if (r.refreshing && ++tries < 120) timer = window.setTimeout(load, 1000);
        },
        (e: unknown) => {
          if ((e as Error).name !== "AbortError") setError(e instanceof ApiError ? e.message : String(e));
        },
      );
    load();
    return () => {
      c.abort();
      window.clearTimeout(timer);
    };
  }, []);

  if (error) return <main className="page"><p className="error">{error}</p></main>;
  if (!s) return <main className="page"><p className="muted">Counting… (adding up disk use takes a few seconds)</p></main>;

  const rows = s.shown || [];
  const shown = rows.reduce((a, r) => a + r.shown, 0);
  const hidden = rows.reduce((a, r) => a + r.hidden, 0);
  const works = WORK_ROWS.filter((w) => s.works[w.key]);
  const open = (source: string | null, type: string | null) =>
    navigate(href("grid", { ...EMPTY, tag: [source ? `Source:${source}` : "", type ? `Type:${type}` : ""].filter(Boolean) }));

  return (
    <main className="page stats">
      <div className="page-head">
        <h1>Statistics</h1>
        <span className="muted small">
          {version ? `Visual Library ${version} · ` : ""}counted {Math.round(s.age_s)} s ago{s.refreshing ? " · counting again…" : ""}
        </span>
        <button className="btn ghost" onClick={onBack}>
          ← Back to the library
        </button>
      </div>
      <div className="cards">
        <button className="stat" onClick={() => navigate("/")} title="Every picture and video the grid shows">
          <span className="stat-n">{n(shown)}</span>
          <span className="muted">pictures and videos in the grid</span>
        </button>
        <div className="stat" title="Kept in the library but not shown on their own (see below)">
          <span className="stat-n">{n(hidden)}</span>
          <span className="muted">hidden: pages shown as their pictures, spreads, text pages</span>
        </div>
        <button className="stat" onClick={() => navigate("/books")} title="Open the catalogue">
          <span className="stat-n">{n(Object.values(s.works).reduce((a, b) => a + b, 0))}</span>
          <span className="muted">books, films, series and games</span>
        </button>
        <div className="stat">
          <span className="stat-n">{s.disk_gb.total?.toFixed(1)} GB</span>
          <span className="muted">the whole library folder</span>
        </div>
      </div>

      <div className="columns">
        <section className="block">
          <h3>Pictures by source and type</h3>
          <table className="table links">
            <thead>
              <tr>
                <th>Source</th>
                <th>Type</th>
                <th className="num" title="Shown in the grid">Shown</th>
                <th className="num" title="Kept but not shown on their own">Hidden</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr
                  key={`${r.source_kind}/${r.source}/${r.type}`}
                  tabIndex={0}
                  onClick={() => open(r.source, r.type)}
                  onKeyDown={(e) => e.key === "Enter" && open(r.source, r.type)}
                  title="Show these pictures"
                >
                  <td>{r.source ? valueLabel("Source", r.source) : SOURCE_LABELS[r.source_kind] || r.source_kind}</td>
                  <td>{r.type ? valueLabel("Type", r.type) : "—"}</td>
                  <td className="num">{n(r.shown)}</td>
                  <td className="num muted">{r.hidden ? n(r.hidden) : ""}</td>
                </tr>
              ))}
              <tr className="total-row">
                <td>Total</td>
                <td />
                <td className="num">{n(shown)}</td>
                <td className="num muted">{n(hidden)}</td>
              </tr>
            </tbody>
          </table>
          {!!Object.keys(s.hidden_reasons || {}).length && (
            <>
              <h3>Why pictures are hidden</h3>
              <table className="table">
                <tbody>
                  {Object.entries(s.hidden_reasons || {})
                    .sort((a, b) => b[1] - a[1])
                    .map(([k, v]) => (
                      <tr key={k}>
                        <td>{HIDDEN_LABELS[k] || k}</td>
                        <td className="num">{n(v)}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </>
          )}
          <h3>Books, films and games</h3>
          <table className="table links">
            <tbody>
              {works.map((w) => (
                <tr key={w.key} tabIndex={0} onClick={() => navigate(w.shelf)} onKeyDown={(e) => e.key === "Enter" && navigate(w.shelf)} title={`Open the ${w.label} shelf`}>
                  <td>{w.label}</td>
                  <td className="num">{n(s.works[w.key])}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <h3>Original files</h3>
          <table className="table">
            <thead>
              <tr>
                <th>Source</th>
                <th className="num">Files</th>
                <th className="num">Size</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(s.sources).map(([k, v]) => (
                <tr key={k}>
                  <td>{k === "books" ? "Books" : SOURCE_LABELS[k] || k}</td>
                  <td className="num">{n(v.files)}</td>
                  <td className="num">{v.gb.toFixed(2)} GB</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>

        <section className="block">
          <DiskUse toast={toast} />
          {IMPORT_MODE[s.import_mode] && <p className="muted small">{IMPORT_MODE[s.import_mode]}.</p>}
          <h3>Processing</h3>
          <table className="table">
            <thead>
              <tr>
                <th>Step</th>
                <th className="num">Done</th>
                <th className="num">Waiting</th>
                <th className="num">Failed</th>
              </tr>
            </thead>
            <tbody>
              {progress &&
                Object.entries(progress.queue).map(([k, q]) => (
                  <tr key={k}>
                    <td>{STEP_LABELS[k] || k}</td>
                    <td className="num">{n(q.done)}</td>
                    <td className="num">{n(q.queued + q.running)}</td>
                    <td className={"num" + (q.failed ? " error" : "")}>{n(q.failed)}</td>
                  </tr>
                ))}
            </tbody>
          </table>
          <h3>Needs attention</h3>
          <table className="table">
            <tbody>
              <tr>
                <td>Damaged originals</td>
                <td className="num">{s.flags.broken_original ?? 0}</td>
              </tr>
              <tr>
                <td>{isCopy ? "Full-size files that are not on this copy" : "Originals missing from the folder"}</td>
                <td className="num">{s.flags.source_missing ?? 0}</td>
              </tr>
              <tr>
                <td>Known only by their description (no picture file)</td>
                <td className="num">{s.flags.metadata_only ?? 0}</td>
              </tr>
            </tbody>
          </table>
          {!!s.book_notes?.length && (
            <>
              <h3>Books without pages</h3>
              <table className="table links">
                <tbody>
                  {s.book_notes.map((b) => (
                    <tr
                      key={b.title}
                      tabIndex={b.work_id ? 0 : undefined}
                      onClick={() => b.work_id && navigate(workHref(b.work_id))}
                      onKeyDown={(e) => e.key === "Enter" && b.work_id && navigate(workHref(b.work_id))}
                      title={b.work_id ? "Open this book's page" : undefined}
                    >
                      <td>{b.title}</td>
                      <td className="muted small">{b.note}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </section>
      </div>
    </main>
  );
}
