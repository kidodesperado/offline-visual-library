// "Add to the library": the panel behind the + Add button. From top to bottom: a
// place to drop or choose files, what is ready to be added, how far it is and what came of it;
// then the watched folders with Update, the descriptions, and the details for the curious. What
// goes on lives in uploads.ts, so the panel can be closed at any time.
import { useCallback, useEffect, useRef, useState } from "react";
import { AddBatch, AddInfo, errorText, post, Progress } from "../api";
import { arrived, batchDate, count, goesTo, Group, nameProblem, PlaceKind, resultLine, resultLines, resultTitle, sizeText, stepText, thingCount, things, whenText } from "../adding";
import { pathTail, STEP_LABELS } from "../labels";
import { adds, AddsState, Choice, Going, goings, useAdds } from "../uploads";
import { DescriptionsBlock } from "./Descriptions";
import { FileList } from "./FileList";
import { LimitButton } from "./LimitButton";
import { NameField } from "./NameField";
import { WatchDialog } from "./WatchDialog";
import { WatchedFolders } from "./WatchedFolders";

type Toast = (m: string, action?: { label: string; run: () => void }) => void;
type Props = {
  progress: Progress | null;
  onClose: () => void;
  onStarted: () => void; // Update was taken by the library
  onAsked: () => void; // the progress is worth reading again
  onShow: (batch: string) => void; // the grid with what an add brought in
  onGuide: () => void; // the page Getting started
  toast: Toast;
};

const num = (n: number) => n.toLocaleString("en-US");

/** The place to drop files, and the two buttons for those who would rather choose them. */
function DropArea({ small }: { small: boolean }) {
  const files = useRef<HTMLInputElement>(null);
  const folder = useRef<HTMLInputElement>(null);
  const [asking, setAsking] = useState(false); // the browser's folder window is open
  useEffect(() => {
    const el = folder.current;
    const off = () => setAsking(false);
    el?.addEventListener("cancel", off);
    return () => el?.removeEventListener("cancel", off);
  }, []);
  const chosen = (e: React.ChangeEvent<HTMLInputElement>) => {
    setAsking(false);
    if (e.target.files?.length) adds.files(e.target.files);
    e.target.value = ""; // the same files can be chosen again
  };
  return (
    <>
      <div className={"add-drop" + (small ? " small" : "")}>
        {small ? (
          <p>Drop more here, or</p>
        ) : (
          <>
            <p className="add-drop-title">Drop files or folders here</p>
            <p className="small muted">Pictures, videos, PDFs and other books</p>
          </>
        )}
        <div className="row">
          <button className={"btn add-files" + (small ? " small" : "")} onClick={() => files.current?.click()}>
            Choose files
          </button>
          <button
            className={"btn" + (small ? " small" : "")}
            onClick={() => {
              setAsking(true);
              folder.current?.click();
            }}
          >
            Choose a folder
          </button>
        </div>
        <input ref={files} type="file" multiple hidden onChange={chosen} aria-label="Files to add" />
        <input ref={folder} type="file" multiple hidden webkitdirectory="" onChange={chosen} aria-label="A folder to add" />
      </div>
      {asking && <p className="small">If the browser asks whether to “upload” the files: that means into your own library, on this computer. Nothing goes to the internet.</p>}
      {!small && <p className="small muted">Your own files stay where they are. The library keeps its own copy.</p>}
    </>
  );
}

/** The groups with the data file of a title in them: the library sorts those pictures by it. */
function withInfo(c: Choice): Set<string> {
  return new Set(c.files.filter((f) => /(^|\/)_info\.json$/i.test(f.path)).map((f) => groupOf(f.path)));
}
const groupOf = (path: string) => (path.includes("/") ? path.slice(0, path.indexOf("/")) : "").toLowerCase();

const PLACES: [PlaceKind, string][] = [
  ["folders", "Folders"],
  ["films", "Films and series"],
  ["games", "Games"],
];

type Said = { folders: Record<string, string>; kinds: Record<string, PlaceKind> };
type GroupsProps = { groups: Group[]; said: Said; info: AddInfo | null; data?: Set<string>; onName: (group: string, name: string) => void; onKind: (group: string, kind: PlaceKind) => void; onEnter: () => void };

/** One row per chosen folder (and one for loose files): what is in it, and where it goes. */
function Groups({ groups, said, info, data, onName, onKind, onEnter }: GroupsProps) {
  return (
    <ul className="add-groups">
      {groups.filter(thingCount).map((g) => {
        const title = g.name || "Loose files";
        const pics = things({ ...g, books: 0 }).join(", ");
        const { kind, name } = goesTo(g, said.folders, said.kinds);
        const titled = kind !== "folders";
        const names = (titled ? info?.titles?.[kind] : info?.folders) || [];
        return (
          <li key={g.name}>
            <p className="add-group" title={title}>
              {title}
            </p>
            {pics && (
              <div className="add-to">
                <span className="add-n">{pics}</span>
                <span className="add-way">
                  <select className="select small" value={kind} onChange={(e) => onKind(g.name, e.target.value as PlaceKind)} aria-label={`Where the pictures of ${title} go`}>
                    {PLACES.map(([k, text]) => (
                      <option key={k} value={k}>
                        {text}
                      </option>
                    ))}
                  </select>{" "}
                  ›
                </span>
                {name === null ? (
                  <span className="small muted">{num(g.titles)} titles, called what their folders are called</span>
                ) : (
                  <NameField
                    value={name}
                    onChange={(v) => onName(g.name, v)}
                    names={names}
                    label={titled ? `Title of the pictures of ${title}` : `Folder in the library for ${title}`}
                    problem={nameProblem(name, titled)}
                    onEnter={onEnter}
                  />
                )}
              </div>
            )}
            {g.books > 0 && (
              <div className="add-to">
                <span className="add-n">{count(g.books, "book")}</span>
                <span className="add-way">Books</span>
              </div>
            )}
            {pics && data?.has(g.name.toLowerCase()) && <p className="small muted add-note">Folders with an _info.json go to the film or game that it names.</p>}
          </li>
        );
      })}
    </ul>
  );
}

const badNames = (groups: Group[], said: Said) =>
  groups.some((g) => {
    const { kind, name } = goesTo(g, said.folders, said.kinds);
    return g.pictures + g.videos > 0 && name !== null && nameProblem(name, kind !== "folders");
  });

/** What was chosen: being looked at, ready to be added, or why it cannot be. */
function Ready({ c, info, onWatch, toast }: { c: Choice; info: AddInfo | null; onWatch: () => void; toast: Toast }) {
  const add = useRef<HTMLButtonElement>(null);
  const b = c.batch;
  useEffect(() => {
    // Enter confirms, unless the user is busy elsewhere (in a name's field, say)
    const at = document.activeElement;
    if (c.step === "ready" && (!at || at === document.body || at.matches(".panel, .add-drop button, .add-stop"))) add.current?.focus();
  }, [c.step]);
  if (c.step === "failed")
    return (
      <section className="add-card" aria-label="Nothing to add">
        <h3>{c.again ? "Not added yet" : "Nothing to add"}</h3>
        <p role="alert">{c.error}</p>
        {c.skipped.length > 1 && <FileList title={`${count(c.skippedTotal, "file")} can't be added`} rows={c.skipped} total={c.skippedTotal} />}
        <div className="row">
          {c.tooMany && (
            <button className="btn" onClick={onWatch}>
              Watch a folder…
            </button>
          )}
          {c.limit && <LimitButton limit={c.limit} onDone={() => adds.askAgain()} toast={toast} />}
          {c.again && !c.limit && (
            <button className="btn" onClick={() => adds.askAgain()}>
              Try again
            </button>
          )}
          <button className="btn ghost add-stop" onClick={() => adds.cancelChoice()}>
            {c.again ? "Cancel" : "OK"}
          </button>
        </div>
      </section>
    );
  if (c.step !== "ready" || !b)
    return (
      <section className="add-card" aria-label="Looking at the files">
        <p>
          <span className="spinner" aria-hidden /> {c.step === "reading" ? "Looking at the files…" : "Checking what can be added…"} <span className="tabular">{c.seen ? num(c.seen) : ""}</span>
        </p>
        <div className="row">
          <button className="btn ghost add-stop" onClick={() => adds.cancelChoice()}>
            Cancel
          </button>
        </div>
      </section>
    );
  const skipped = [...c.unread, ...b.skipped];
  const cannot = c.unread.length + b.skipped_total;
  const bad = badNames(b.groups, c);
  const confirm = () => !bad && adds.confirm();
  return (
    <section className="add-card" aria-label="Ready to add">
      <h3>Ready to add</h3>
      <p>
        {things(b.counts).join(", ")} · {sizeText(b.bytes)}
      </p>
      <Groups groups={b.groups} said={c} info={info} data={withInfo(c)} onName={(g, v) => adds.setFolder(g, v)} onKind={(g, k) => adds.setKind(g, k)} onEnter={confirm} />
      {cannot > 0 && <FileList title={`${count(cannot, "file")} can't be added`} rows={skipped} total={cannot} />}
      <div className="row add-foot">
        <button className="btn primary" ref={add} onClick={confirm} disabled={bad}>
          Add {count(thingCount(b.counts), "file")}
        </button>
        <button className="btn ghost" onClick={() => adds.cancelChoice()}>
          Cancel
        </button>
      </div>
    </section>
  );
}

/** The add on its way: one bar over the whole job, and words for what is happening. */
function Working({ g, progress, info, onCancel, toast }: { g: Going; progress: Progress | null; info: AddInfo | null; onCancel: (g: Going) => void; toast: Toast }) {
  const j = g.job;
  if (j?.step === "stopped") {
    const bad = j.badName && badNames(j.batch.groups, j);
    return (
      <section className="add-card" aria-label="Adding stopped">
        <h3 className="warn">Adding stopped</h3>
        <p role="alert">{j.error}</p>
        {j.badName ? (
          <Groups groups={j.batch.groups} said={j} info={info} onName={(n, v) => adds.setJobFolder(j.id, n, v)} onKind={(n, k) => adds.setJobKind(j.id, n, k)} onEnter={() => !bad && adds.retry(j.id)} />
        ) : j.over ? null : (
          <p className="small muted">
            {num(j.sent)} of {count(g.files, "file")} copied so far.
          </p>
        )}
        <div className="row">
          {j.over ? null : j.limit ? (
            <LimitButton limit={j.limit} onDone={() => adds.retry(j.id)} toast={toast} />
          ) : (
            <button className="btn primary" onClick={() => adds.retry(j.id)} disabled={bad}>
              {j.badName ? "Add" : "Try again"}
            </button>
          )}
          {!j.badName && j.sent > 0 && j.sent < g.files && (
            <button className="btn" onClick={() => void adds.takeArrived(j.id)}>
              Add these {num(j.sent)}
            </button>
          )}
          <button className="btn ghost" onClick={() => onCancel(g)}>
            {j.over ? "OK" : "Cancel"}
          </button>
        </div>
      </section>
    );
  }
  const step = stepText(g, !!progress?.update.running && progress.update.what !== "add");
  const left = g.phase === "processing" && progress?.eta_min ? `about ${num(Math.max(1, Math.round(progress.eta_min)))} min left · ` : "";
  return (
    <section className="add-card" aria-label="Adding">
      <div className="add-head">
        <h3>{g.batch.label || `Adding ${count(g.files, "file")}`}</h3>
        <span className="tabular">
          <span className="small muted">{left}</span>
          {g.percent}%
        </span>
      </div>
      <div className={"bar big" + (g.phase === "sorting" ? " busy" : "")} role="progressbar" aria-label={`Adding ${count(g.files, "file")}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={g.percent}>
        <span style={{ width: `${g.percent}%` }} />
      </div>
      <p className="add-now" title={j?.name || undefined}>
        <span className="tabular">{step}</span>
        {g.phase === "copying" && j?.name && <span className="muted"> · {pathTail(j.name, 46 - step.length)}</span>}
      </p>
      {g.phase === "sorting" && g.files >= 300 && <p className="small muted">With so many files this can take several minutes.</p>}
      <div className="add-head add-close">
        <p className="small muted">{j ? "You can close this panel; keep this window open." : "You can close this panel; it goes on."}</p>
        {(j || g.phase === "waiting") && (
          <button className="btn ghost small" onClick={() => onCancel(g)}>
            Cancel
          </button>
        )}
      </div>
    </section>
  );
}

/** What came of an add. */
function Report({ b, onShow, onAway }: { b: AddBatch; onShow: () => void; onAway: () => void }) {
  const r = b.result!;
  const some = thingCount(r.added) > 0 || r.failed.some((f) => f.kept);
  return (
    <section className="add-card" aria-label="Added">
      <div className="add-head">
        <h3 className="add-done">
          {some && <span aria-hidden>✓ </span>}
          {resultTitle(r)}
        </h3>
        <button className="icon-btn" onClick={onAway} aria-label="Put this report away" title="Put this report away">
          ✕
        </button>
      </div>
      {b.label && <p className="small muted">{b.label}</p>}
      {(b.known || []).map((k) => (
        <p key={k.kind} className="small">
          {k.text}: {num(k.pictures + (k.videos || 0))}
        </p>
      ))}
      {resultLines(r).map((l) =>
        l.rows.length ? (
          <FileList key={l.what} title={l.text} rows={l.rows} total={l.n} />
        ) : l.what === "already" && r.already_names?.length ? (
          <FileList key={l.what} title={l.text} rows={r.already_names.map((name) => ({ name, reason: "" }))} total={r.already} />
        ) : (
          <p key={l.what} className="small">
            <span className={l.what === "already" ? undefined : "warn"}>{l.text}</span>
            {l.why && <span className="add-why muted">{l.why}</span>}
          </p>
        ),
      )}
      {r.error && <p className="error small">{r.error}</p>}
      <div className="row">
        {some && (
          <button className="btn" onClick={onShow}>
            Show them
          </button>
        )}
        <button className="btn ghost" onClick={() => document.querySelector<HTMLButtonElement>(".add-files")?.click()}>
          Add more
        </button>
      </div>
    </section>
  );
}

/** An add that was cut off (the page was closed), or that the library could not finish. */
function CutOff({ b, toast }: { b: AddBatch; toast: Toast }) {
  const [busy, setBusy] = useState(false);
  const why = b.result?.error;
  const come = arrived(b);
  const inside = b.result ? thingCount(b.result.added) : 0;
  const go = () => {
    setBusy(true);
    adds.startCut(b.id).catch((e: unknown) => {
      setBusy(false);
      toast(errorText(e));
    });
  };
  return (
    <section className="add-card" aria-label="An add was cut off">
      <h3>{why ? "An add could not be finished" : "An add was cut off"}</h3>
      <p>{why || `${come.text}.`}</p>
      {why && inside > 0 && <p className="small">{inside === 1 ? "One of them is" : `${num(inside)} of them are`} in the library already.</p>}
      <div className="row">
        {b.result?.limit ? (
          <LimitButton limit={b.result.limit} onDone={go} toast={toast} />
        ) : (
          <button className="btn" onClick={go} disabled={busy}>
            {busy ? "Starting…" : why ? "Try again" : come.button}
          </button>
        )}
        <button className="btn ghost" onClick={() => void adds.forget(b.id).catch(() => undefined)} disabled={busy} title="Your own files stay where they are">
          Discard
        </button>
      </div>
    </section>
  );
}

/** What means something only to the curious: closed by default. */
function Details({ progress, older, onShow, onStarted, toast }: { progress: Progress | null; older: AddBatch[]; onShow: (id: string) => void; onStarted: () => void; toast: Toast }) {
  const queue = progress ? Object.entries(progress.queue).filter(([, q]) => !q.optional) : [];
  const waits = queue.some(([, q]) => q.queued + q.running > 0);
  const u = progress?.update;
  const works = !!u?.running || !!progress?.runner; // a process is at it
  const ing = u?.ingest as { done?: number; failed?: number; seconds?: number } | null | undefined;
  const last = progress?.last_import;
  return (
    <details className="panel-more">
      <summary>Details</summary>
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
          {queue.map(([k, q]) => {
            const total = q.done + q.queued + q.running;
            return (
              <tr key={k}>
                <td>
                  {STEP_LABELS[k] || k}
                  <div className="bar">
                    <span style={{ width: `${total ? (100 * q.done) / total : 100}%` }} />
                  </div>
                </td>
                <td className="num">{num(q.done)}</td>
                <td className="num">{num(q.queued + q.running)}</td>
                <td className={"num" + (q.failed ? " error" : "")}>{num(q.failed)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="muted small">
        {waits && !works ? "Some steps are waiting." : waits ? (progress?.eta_min ? `About ${num(Math.ceil(progress.eta_min))} min left.` : "Working…") : u?.running ? "New files are processed; finishing…" : "Everything is processed."}
        {ing && !u?.running && typeof ing.done === "number" ? ` The last run: ${num(ing.done)} steps done, ${num(ing.failed || 0)} failed${typeof ing.seconds === "number" ? `, in ${num(Math.round(ing.seconds))} s` : ""}.` : ""}
      </p>
      {waits && !works && (
        <button className="btn small" onClick={() => void post("/api/update?do_import=false").then(onStarted, (e: unknown) => toast(errorText(e)))}>
          Go on with them
        </button>
      )}
      {last && <p className="muted small">New files last came in {whenText(last.finished_at || last.started_at)}.</p>}
      {older.length > 0 && (
        <>
          <h4>Added before</h4>
          <ul className="add-before small">
            {older.map((b) => (
              <li key={b.id}>
                <span className="muted">{batchDate(b.id)}</span>
                <span>{resultLine(b.result!)}</span>
                {thingCount(b.result!.added) > 0 && (
                  <button className="link" onClick={() => onShow(b.id)}>
                    Show
                  </button>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </details>
  );
}

const DAY = 86400000;

export function AddPanel({ progress, onClose, onStarted, onAsked, onShow, onGuide, toast }: Props) {
  const s: AddsState = useAdds();
  const box = useRef<HTMLDivElement>(null);
  const [watching, setWatching] = useState(false);
  const [watched, setWatched] = useState(0);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  // the focus goes to the first button, and back to what opened the panel when it closes
  useEffect(() => {
    const was = document.activeElement as HTMLElement | null;
    (box.current?.querySelector<HTMLElement>(".add-files") || box.current)?.focus({ preventScroll: true });
    adds.setOpen(true);
    return () => {
      adds.setOpen(false);
      const at = document.activeElement;
      if (!at || at === document.body || box.current?.contains(at)) was?.focus?.({ preventScroll: true });
    };
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || document.querySelector(".keys-backdrop, .list-picker, .menu, .name-list")) return; // the top layer first
      e.preventDefault();
      e.stopPropagation();
      closeRef.current();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);
  // a button that goes away (or is switched off) takes the focus with it: the panel keeps the keyboard
  const last = useRef<Element | null>(null);
  useEffect(() => {
    if (document.activeElement === document.body && last.current && (!last.current.isConnected || last.current.matches(":disabled"))) box.current?.focus({ preventScroll: true });
  });

  const [first, ...next] = goings(s);
  const choice = s.choice;
  const batches = s.info?.batches || [];
  const cut = batches.filter((b) => s.cut.includes(b.id));
  const done = batches.filter((b) => b.state === "done" && b.result);
  const newest = done[0] && Date.now() - new Date(done[0].finished_at || done[0].created_at).getTime() < DAY ? done[0] : null;
  // the newest report stands in the panel for a day, or until files are chosen; one that names files that did
  // not come in, or have a problem, stands there until the user puts it away, whatever else goes on
  const reports = done.filter((b) => b.result!.failed.length > 0 || (b === newest && !choice && !first));
  const cancel = useCallback((g: Going) => void adds.cancel(g.id).catch((e: unknown) => toast(errorText(e))), [toast]);

  return (
    <>
      <div className="panel add-panel" role="dialog" aria-label="Add to the library" tabIndex={-1} ref={box} onFocus={(e) => (last.current = e.target)}>
        <div className="panel-head">
          <h2>Add to the library</h2>
          <button className="btn ghost" onClick={onClose} aria-label="Close" title="Close (Esc)">
            ✕
          </button>
        </div>
        {s.off ? (
          <p className="add-card">Restart the library to add files from here: the app was updated while it was open.</p>
        ) : (
          <>
            <DropArea small={!!(choice || first || reports.length || cut.length)} />
            {choice && <Ready c={choice} info={s.info} onWatch={() => setWatching(true)} toast={toast} />}
            {first && !first.elsewhere && <Working g={first} progress={progress} info={s.info} onCancel={cancel} toast={toast} />}
            {(first?.elsewhere ? [first, ...next] : next).map((g) =>
              g.job?.step === "stopped" ? (
                <Working key={g.id} g={g} progress={progress} info={s.info} onCancel={cancel} toast={toast} />
              ) : (
                <p key={g.id} className="add-next small">
                  <span>
                    {g.elsewhere ? `Another window is adding ${count(g.files, "file")}: ${num(g.sent)} copied` : `Next: ${count(g.files, "file")}`}
                    {g.job?.step === "copying" ? `, copying ${num(Math.min(g.files, g.sent + 1))}` : ""}
                  </span>
                  {!g.elsewhere && (
                    <button className="link" onClick={() => cancel(g)}>
                      Cancel
                    </button>
                  )}
                </p>
              ),
            )}
            {s.halted.length > 0 && <p className="add-next small">An add in another window has stopped.</p>}
            {cut.map((b) => (
              <CutOff key={b.id} b={b} toast={toast} />
            ))}
            {reports.map((b) => (
              <Report key={b.id} b={b} onShow={() => onShow(b.id)} onAway={() => void adds.forget(b.id).catch(() => undefined)} />
            ))}
          </>
        )}
        <WatchedFolders progress={progress} changed={watched} onWatch={() => setWatching(true)} onStarted={onStarted} toast={toast} />
        {progress?.descriptions && <DescriptionsBlock desc={progress.descriptions} onAsked={onAsked} onGuide={onGuide} />}
        <Details progress={progress} older={done.filter((b) => !reports.includes(b))} onShow={onShow} onStarted={onStarted} toast={toast} />
      </div>
      {watching && (
        <WatchDialog
          names={s.info?.folders || []}
          onClose={() => setWatching(false)}
          onDone={(w) => {
            setWatching(false);
            setWatched((n) => n + 1);
            toast(`Watching ${w.label}. Press Update to bring its files in.`);
          }}
        />
      )}
    </>
  );
}
