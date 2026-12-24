// "Copy to a drive" (Tools menu): where the copy goes, what goes along and
// whether it fits, the copy on its way, and changes that come back from an existing one. Moving
// the library is the same way with everything ticked. The sentences about drives and copies come
// finished from the library; what runs is its work, so this page can be left at any time.
import { ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, CopyJob, CopyPlan, Drive, DriveCopy, errorText, getPlan, makeMain, openCopy, PlanPart } from "../api";
import { sizeText } from "../adding";
import { copyText, driveFor, jobNumbers, jobPercent, jobTitle, leftText, letterOf, namedIn, pluggable, running, safely, startText, stepText, timeText } from "../carry";
import { copies, useCopies } from "../copies";
import { middleEllipsis } from "../labels";
import { library, useLibrary } from "../library";
import { copyText as toClipboard } from "./Detail";
import { FolderChooser } from "./FolderChooser";
import { Modal } from "./Modal";
import { PathText } from "./PathText";

type Toast = (m: string) => void;
type Props = { isCopy: boolean; onBack: () => void; onCloseLibrary: () => void; toast: Toast };

const num = (n: number) => n.toLocaleString("en-US");
const COPY_FOLDER = "Visual Library"; // the copy's own folder in a place the user chose
const INSIDE = ["app", "data", "runtime"]; // a folder that holds these is a library already

export function DrivePage({ isCopy, onBack, onCloseLibrary, toast }: Props) {
  const s = useCopies();
  useEffect(() => {
    copies.setShown(true);
    return () => copies.setShown(false);
  }, []);
  return (
    <main className="page drive">
      <div className="page-head">
        <h1>Copy to a drive</h1>
        <button className="btn ghost" onClick={onBack}>
          ← Back to the library
        </button>
      </div>
      {isCopy || s.isCopy ? <OnACopy toast={toast} /> : <Maker onCloseLibrary={onCloseLibrary} toast={toast} />}
    </main>
  );
}

/** Copies are made in the main library. When that one is gone for good, this one can take its place. */
function OnACopy({ toast }: { toast: Toast }) {
  const [asking, setAsking] = useState(false);
  const make = async () => {
    setAsking(false);
    try {
      await makeMain();
      await library.renew(); // the badge goes; the same page goes on
      await copies.refresh();
    } catch (e) {
      toast(errorText(e));
    }
  };
  return (
    <>
      <p>This is a copy. Make copies, and bring changes back, in the main library.</p>
      <p>
        <button className="link small" onClick={() => setAsking(true)}>
          The main library is gone? Make this one the main library…
        </button>
      </p>
      {asking && (
        <Modal title="Make this the main library?" look="closing" onClose={() => setAsking(false)} plain>
          <p>Do this only when the other one is gone for good, for example after a broken disk. If both are used as main libraries, changes can no longer be brought back.</p>
          <div className="row">
            <button className="btn" onClick={() => void make()}>
              Make it the main library
            </button>
            <button className="btn" onClick={() => setAsking(false)} autoFocus>
              Cancel
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}

/** One card per drive; a drive with several copies has one for each. */
type Place = { drive: Drive; copy: DriveCopy | null; folder: string };
const placesOf = (drives: Drive[]): Place[] => drives.flatMap((d): Place[] => (d.copies.length ? d.copies.map((c) => ({ drive: d, copy: c, folder: c.folder })) : [{ drive: d, copy: null, folder: d.suggest }]));

function Maker({ onCloseLibrary, toast }: { onCloseLibrary: () => void; toast: Toast }) {
  const { drives, job, error } = useCopies();
  const { back } = useLibrary();
  const [folder, setFolder] = useState<string | null>(null);
  const [ticks, setTicks] = useState<Record<string, boolean>>({}); // the parts the user ticked or unticked
  const [move, setMove] = useState(false);
  const [plan, setPlan] = useState<{ folder: string; move: boolean; p: CopyPlan } | null>(null);
  const [asking, setAsking] = useState(false);
  const [planError, setPlanError] = useState<string | null>(null);
  const [sizes, setSizes] = useState<PlanPart[] | null>(null); // with no drive plugged in: what size to buy
  const [browsing, setBrowsing] = useState(false);
  const [givingUp, setGivingUp] = useState(false);
  const [starting, setStarting] = useState(false);
  const busy = running(job);
  const places = useMemo(() => placesOf(drives || []), [drives]);
  const here = places.find((p) => p.folder === folder) || null;
  const drive = here?.drive || drives?.find((d) => folder && letterOf(d.root) === letterOf(folder)) || null;

  // a stick that is plugged in is the one meant; one that is unplugged is not chosen any more
  const jobFolder = job?.folder ?? null;
  useEffect(() => {
    if (!drives) return;
    if (jobFolder && !folder) return setFolder(jobFolder);
    if (folder && !drive && !busy) return setFolder(null);
    if (!folder) setFolder(places.find((p) => p.drive.ok && pluggable(p.drive))?.folder ?? null);
  }, [drives, places, folder, drive, busy, jobFolder]);
  const choose = (f: string) => {
    if (job && !busy) void copies.dismiss().catch(() => undefined); // how the last one ended has been read
    if (f === folder) return;
    setFolder(f);
    setTicks({});
  };

  // room was made on the drive meanwhile, or used up: the plan's answer is not right any more
  const mine = plan && plan.folder === folder && plan.move === move ? plan.p : null; // not another drive's
  const turned = !!mine && !!drive && mine.needed <= Math.max(0, drive.free - mine.keeps_free) !== mine.fits;
  const [turns, setTurns] = useState(0);
  useEffect(() => {
    if (turned) setTurns((n) => n + 1);
  }, [turned]);

  // the plan: asked again shortly after a change; the old numbers stay, dimmed, until the new ones are there
  const w = { with: Object.keys(ticks).filter((k) => ticks[k]), without: Object.keys(ticks).filter((k) => !ticks[k]), move };
  const wants = JSON.stringify(w);
  const there = JSON.stringify(here?.copy ?? null); // the copy on it changed (changes came back, an update ended)
  const which = drive && `${drive.name}|${drive.format}|${drive.size}`; // another stick, or this one formatted anew
  const last = useRef("");
  useEffect(() => {
    if (!folder || !drive || busy) return;
    const c = new AbortController();
    const wait = last.current === folder ? 300 : 0;
    last.current = folder;
    setAsking(true);
    setPlanError(null);
    const t = window.setTimeout(
      () =>
        getPlan(folder, w, c.signal).then(
          (p) => {
            setPlan({ folder, move, p });
            setAsking(false);
          },
          (e: unknown) => {
            if ((e as Error).name === "AbortError") return;
            setPlanError(errorText(e));
            setAsking(false);
          },
        ),
      wait,
    );
    return () => {
      window.clearTimeout(t);
      c.abort();
    };
  }, [folder, which, wants, there, busy, back, turns]); // eslint-disable-line react-hooks/exhaustive-deps

  // nothing plugged in: how big is it? Worked out for a folder on this PC, where nothing is written
  const nothing = !!drives && !drives.some((d) => d.ok && pluggable(d));
  const disk = drives?.find((d) => d.ok && !pluggable(d))?.suggest;
  useEffect(() => {
    if (!nothing || folder || !disk || sizes || busy) return;
    const c = new AbortController();
    getPlan(disk, { with: [], without: [], move: false }, c.signal).then(
      (p) => setSizes(p.parts),
      () => undefined,
    );
    return () => c.abort();
  }, [nothing, folder, disk, sizes, busy]);

  const say = (e: unknown) => toast(errorText(e));
  const start = async (discard = false) => {
    if (!folder || starting || busy || asking) return;
    setStarting(true);
    setGivingUp(false);
    await copies.start({ folder, ...w, discard_changes: discard }).catch(say);
    setStarting(false);
    window.document.querySelector(".page.drive")?.scrollTo({ top: 0 }); // the progress is the first thing on the page
  };

  const tick = (ids: string[], on: boolean) => setTicks((t) => ({ ...t, ...Object.fromEntries(ids.map((i) => [i, on])) }));
  const changes = mine?.mode === "update" && mine.changes && lossOf(mine.changes) ? mine.changes : null;
  return (
    <>
      <p className="lead">
        {move
          ? "The whole library goes to another drive or folder, originals included, and works from there. This one stays until you delete it yourself."
          : "Take the library with you, or keep a second copy. This library stays as it is."}
        {move && !busy && (
          <button className="link" onClick={() => setMove(false)}>
            Make a copy instead
          </button>
        )}
      </p>
      {job && <JobCard j={job} drive={drives?.find((d) => letterOf(d.root) === letterOf(job.folder)) || null} onCloseLibrary={onCloseLibrary} toast={toast} />}
      {error && <p className="error">{error}</p>}
      <section className="block drive-where" aria-labelledby="drive-where">
        <h2 id="drive-where">Where</h2>
        {!drives && !error && (
          <p className="muted">
            <span className="spinner" aria-hidden /> Looking for drives…
          </p>
        )}
        {nothing && <p>No USB drive found. Plug one in and it appears here.</p>}
        {nothing && !folder && sizes && <WhatSize parts={sizes} />}
        <fieldset className="drive-cards" disabled={busy} aria-label="Where it goes">
          {places.map((p) => (
            <Card key={p.folder} p={p} on={p.folder === folder} name={p.drive.copies.length > 1} onPick={() => choose(p.folder)} />
          ))}
          {folder && !here && drive && (
            <label className="drive-card on">
              <input type="radio" name="place" checked readOnly />
              <span className="drive-name">Another folder</span>
              <span className="small drive-path" title={folder}>
                {middleEllipsis(folder, 60)}
              </span>
            </label>
          )}
          {drives && (
            <button type="button" className="btn drive-other" onClick={() => setBrowsing(true)}>
              Another folder…
            </button>
          )}
        </fieldset>
      </section>

      {folder && !job && (
        <div className={asking ? "dim" : undefined} aria-busy={asking}>
          {planError ? (
            <p className="error" role="alert">
              {planError}
            </p>
          ) : !mine ? (
            <p className="muted">
              <span className="spinner" aria-hidden /> Working out what goes along…
            </p>
          ) : mine.problem ? (
            <p className="warn" role="alert">
              <PathText text={mine.problem} />
            </p>
          ) : (
            <>
              {changes ? (
                <Changes p={mine} folder={folder} onGiveUp={() => setGivingUp(true)} onFailed={say} />
              ) : (
                <>
                  <WhatGoes p={mine} move={move} ticks={ticks} said={here?.drive.warning} onTick={tick} />
                  <Go p={mine} free={drive?.free ?? mine.free} starting={starting} wait={asking || starting} text={startText(mine, move)} onLeave={(ids) => tick(ids, false)} onStart={() => void start()} />
                </>
              )}
            </>
          )}
        </div>
      )}
      {!job && !move && (
        <p className="drive-move">
          <button className="link" onClick={() => (setMove(true), setTicks({}))}>
            Move the library instead…
          </button>
        </p>
      )}

      {browsing && (
        <OtherFolder
          onClose={() => setBrowsing(false)}
          onChoose={(f) => {
            setBrowsing(false);
            choose(f);
          }}
        />
      )}
      {givingUp && changes && (
        <Modal title="Give up these changes?" look="closing" onClose={() => setGivingUp(false)} plain>
          <p>
            {lossOf(changes) === 1 ? "One change" : `${num(lossOf(changes))} changes`} made on the copy on {letterOf(folder!)} will not come into this library. The copy is then brought up to date.
          </p>
          <div className="row">
            {/* the one that loses nothing is the prominent one */}
            <button className="btn primary" onClick={() => setGivingUp(false)} autoFocus>
              Keep them
            </button>
            <button className="btn" onClick={() => void start(true)}>
              Give them up and update
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}

/** A drive to choose: what it is, its room, and the copy on it; greyed with the reason when it cannot be one. */
function Card({ p, on, name, onPick }: { p: Place; on: boolean; name: boolean; onPick: () => void }) {
  const d = p.drive;
  return (
    <label className={"drive-card" + (on ? " on" : "") + (d.ok ? "" : " off")}>
      <input type="radio" name="place" checked={on} onChange={onPick} disabled={!d.ok} />
      <span className="drive-name">{d.name}</span>
      <span className="small muted">{[d.what, d.format].filter(Boolean).join(" · ")}</span>
      {d.size > 0 && (
        <>
          <span className="bar" aria-hidden>
            <span style={{ width: `${(100 * (d.size - d.free)) / d.size}%` }} />
          </span>
          <span className="small">
            {sizeText(d.free)} free of {sizeText(d.size)}
          </span>
        </>
      )}
      {p.copy && (
        <span className="small drive-has">
          {copyText(p.copy)}
          {!!p.copy.changes && ` · ${num(p.copy.changes)} ${p.copy.changes === 1 ? "change" : "changes"} not here yet`}
        </span>
      )}
      {name && (
        <span className="small drive-path" title={p.folder}>
          {middleEllipsis(p.folder, 44)}
        </span>
      )}
      {d.problem ? <span className="small drive-why">{d.problem}</span> : d.warning && <span className="small muted">{d.warning}</span>}
    </label>
  );
}

const fullSize = (p: PlanPart) => ["books", "films", "games"].includes(p.id) || p.id.startsWith("folders/");
const sum = (l: PlanPart[], of: (p: PlanPart) => number) => l.reduce((n, p) => n + of(p), 0);

/** Without a drive at hand: what one would have to hold. Every file takes some room more than its size. */
function WhatSize({ parts }: { parts: PlanPart[] }) {
  const size = (p: PlanPart) => p.bytes + p.files * 65536;
  const taken = parts.filter((p) => p.id !== "descriptions"); // not p.choice: a copy on this disk may leave parts out
  const all = sum(taken, size);
  const small = all - sum(taken.filter(fullSize), size);
  let text = `With everything the copy takes about ${sizeText(all)}: a drive of ${driveFor(all)} holds it.`;
  if (driveFor(small) !== driveFor(all))
    text += ` Without the full-size books, pictures and videos it takes about ${sizeText(small)}, and ${driveFor(small)} is enough; you still see and search everything.`;
  return <p className="muted">{text.replace(/ (?=[KMGT]B)/g, "\u00a0")}</p>; // "12.9 GB" stays in one line
}

/** How much an update of the copy would lose: its changes, and the marks that wait for their pictures. */
const lossOf = (c: NonNullable<CopyPlan["changes"]>) => c.changes + (c.waiting_total || 0);

/** Changes made on the copy come home before it is updated: an update would lose them. */
function Changes({ p, folder, onGiveUp, onFailed }: { p: CopyPlan; folder: string; onGiveUp: () => void; onFailed: (e: unknown) => void }) {
  const c = p.changes!;
  const [busy, setBusy] = useState(false);
  const only = !c.changes; // nothing but marks whose pictures are not here
  const bring = async () => {
    if (busy) return;
    setBusy(true);
    await copies.bringBack(folder).catch(onFailed);
    setBusy(false);
  };
  return (
    <section className="block drive-changes" aria-labelledby="drive-changes">
      <h2 id="drive-changes">Changed on this copy</h2>
      <Lines lines={c.lines} />
      <More title="Changed on both sides" lines={c.both_sides} total={c.both_sides_total} />
      <More title="These wait: their pictures are not in this library" lines={c.waiting} total={c.waiting_total} open={only} />
      {p.warning && <p className="small muted">{p.warning}</p>}
      <div className="row">
        {c.readable && (
          <button className="btn primary" onClick={() => void bring()} aria-disabled={busy || undefined}>
            Bring them back
          </button>
        )}
        <button className="link" onClick={onGiveUp}>
          Update anyway and give up these changes…
        </button>
      </div>
      {c.readable && <p className="small muted">{only ? "They come in once their pictures are in this library. An update of the copy would lose them." : "Then the copy can be updated."}</p>}
    </section>
  );
}

function Lines({ lines }: { lines?: string[] }) {
  if (!lines?.length) return null;
  return (
    <ul className="drive-lines">
      {lines.map((l, i) => (
        <li key={i}>{l}</li>
      ))}
    </ul>
  );
}

function More({ title, lines, total, open }: { title: string; lines?: string[]; total?: number; open?: boolean }) {
  if (!lines?.length) return null;
  const n = Math.max(total ?? 0, lines.length);
  return (
    <details className="drive-more" open={open}>
      <summary>
        {title} ({num(n)})
      </summary>
      <Lines lines={n > lines.length ? [...lines, `and ${num(n - lines.length)} more`] : lines} />
    </details>
  );
}

/** What goes along: the parts to choose from, and the ones that always go. */
function WhatGoes({ p, move, ticks, said, onTick }: { p: CopyPlan; move: boolean; ticks: Record<string, boolean>; said?: string | null; onTick: (ids: string[], on: boolean) => void }) {
  const choice = p.parts.filter((x) => x.choice !== "always");
  const always = p.parts.filter((x) => x.choice === "always");
  const on = (x: PlanPart) => ticks[x.id] ?? x.choice === "on";
  const old = p.mode !== "new"; // something of it is there already
  return (
    <section className="block drive-parts" aria-labelledby="drive-parts">
      <h2 id="drive-parts">{move ? "Everything goes along" : "What to take"}</h2>
      {choice.length > 0 && (
        <ul className="part-list">
          {choice.map((x) => (
            <li key={x.id}>
              <label>
                <input type="checkbox" checked={on(x)} onChange={(e) => onTick([x.id], e.target.checked)} />
                <span className="part-title">{x.title}</span>
                <span className="part-size">{sizeText(x.bytes_there)}</span>
                <span className="small muted part-why">
                  {x.why}
                  {old && on(x) && (x.left_bytes ? ` ${sizeText(x.left_bytes)} of it still has to go.` : " It is there already.")}
                </span>
              </label>
            </li>
          ))}
        </ul>
      )}
      <details className="drive-more">
        <summary>
          {move ? "The parts" : "Always: the app, your lists and tags, and all small pictures"} <span className="part-size">{sizeText(sum(always, (x) => x.bytes_there))}</span>
        </summary>
        <ul className="part-list plain">
          {always.map((x) => (
            <li key={x.id}>
              <span className="part-title">{x.title}</span>
              <span className="part-size">{sizeText(x.bytes_there)}</span>
              <span className="small muted part-why">{x.why}</span>
            </li>
          ))}
        </ul>
      </details>
      {p.ntfs_saves > 0 && <p className="small muted">Formatted as NTFS the drive would need {sizeText(p.ntfs_saves)} less for it (formatting erases everything on the drive).</p>}
      {p.warning && p.warning !== said && <p className="small muted">{p.warning}</p>}
    </section>
  );
}

type GoProps = { p: CopyPlan; free: number; starting: boolean; wait: boolean; text: string; onLeave: (ids: string[]) => void; onStart: () => void };

/** The sum against the free room, the time it takes, and the page's one big button: always in sight at the bottom. */
function Go({ p, free, starting, wait, text, onLeave, onStart }: GoProps) {
  const room = Math.max(0, free - p.keeps_free);
  // what is copied; p.needed is the room at the fullest moment, which can hold a passing copy of the database too
  const work = sum(
    p.parts.filter((x) => x.choice !== "off"),
    (x) => (p.mode === "new" ? x.bytes_there : x.left_bytes),
  );
  const named = p.fits ? [] : namedIn(p.hint, p.parts);
  return (
    <section className={"drive-go" + (p.fits ? "" : " full")} aria-label="Room and time">
      <div className="bar big" aria-hidden>
        <span style={{ width: `${room ? Math.min(100, (100 * p.needed) / room) : 100}%` }} />
      </div>
      <div className="drive-go-row">
        <div>
          <p>
            {work ? `${sizeText(work)} ${p.mode === "new" ? "to copy" : "still to copy"}` : "Nothing new to copy"}, {sizeText(free)} free on {letterOf(p.folder)}
          </p>
          {p.fits ? (
            <p className="small muted">{timeText(p.minutes, p.about)}</p>
          ) : (
            <p className="warn" role="alert">
              {sizeText(Math.max(1, p.needed - room))} too much{p.keeps_free > 2e9 ? ` (${sizeText(p.keeps_free)} always stay free there for Windows)` : ""}. {p.hint}
            </p>
          )}
        </div>
        {named.length > 0 && (
          <button className="btn" onClick={() => onLeave(named.map((x) => x.id))}>
            Leave {named.length === 1 ? "it" : "them"} out
          </button>
        )}
        <button className="btn primary" onClick={onStart} disabled={!p.fits} aria-disabled={wait || undefined}>
          {starting ? "Starting…" : text}
        </button>
      </div>
    </section>
  );
}

/** The copy on its way, or how the last one ended. It is the library's own work: it goes on when the page is left. */
function JobCard({ j, drive, onCloseLibrary, toast }: { j: CopyJob; drive: Drive | null; onCloseLibrary: () => void; toast: Toast }) {
  const [asked, setAsked] = useState("");
  const busy = running(j);
  useEffect(() => setAsked(""), [j.state]);
  const act = (what: string, f: () => Promise<void>) => async () => {
    if (asked) return;
    setAsked(what);
    await f().catch((e: unknown) => {
      toast(errorText(e));
      setAsked("");
    });
  };
  const again = act("go", () => copies.goOn(j));
  const percent = jobPercent(j);
  const at = letterOf(j.folder);
  const plugged = !!drive && pluggable(drive);
  const ok = j.state === "done";
  let body: ReactNode;
  if (busy)
    body = (
      <>
        <div className="add-head">
          <p aria-live="polite">{stepText(j)}</p>
          <span className="tabular nowrap">{[percent === null ? "" : `${percent}%`, leftText(j.seconds_left)].filter(Boolean).join(" · ")}</span>
        </div>
        <div className={"bar big" + (percent === null ? " endless" : "")} role="progressbar" aria-label={jobTitle(j)} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent ?? undefined}>
          <span style={percent === null ? undefined : { width: `${percent}%` }} />
        </div>
        {j.kind !== "bring_back" && (
          <p className="small muted drive-now">
            {jobNumbers(j)}
            {j.name && <span title={j.name}>{middleEllipsis(j.name, 90)}</span>}
          </p>
        )}
        <div className="add-head add-close">
          <p className="small muted">You can go on using the library.{plugged && " Leave the drive plugged in."}</p>
          {j.kind !== "bring_back" && (
            <button className="btn" onClick={() => void act("stop", copies.stop)()} aria-disabled={!!asked || j.state === "stopping" || undefined}>
              Pause
            </button>
          )}
        </div>
      </>
    );
  else
    body = (
      <>
        <p className={j.state === "failed" ? "warn" : undefined} role={j.state === "failed" ? "alert" : "status"}>
          <PathText text={j.error || j.text} />
        </p>
        {j.kind === "bring_back" ? <Lines lines={j.report?.lines} /> : <More title="What was done" lines={j.report?.lines} />}
        <More title="Changed on both sides" lines={j.report?.both_sides} total={j.report?.both_sides_total} />
        <More title="These wait: their pictures are not in this library" lines={j.report?.waiting} total={j.report?.waiting_total} />
        {ok && plugged && j.kind !== "bring_back" && <p className="small muted">{safely(at)}</p>}
        <div className="row">
          {!ok && (
            <button className="btn primary" onClick={() => void again()} aria-disabled={!!asked || undefined}>
              {j.kind === "bring_back" ? "Bring them back" : j.kind === "update" ? "Go on with the update" : j.kind === "move" ? "Go on with the move" : "Go on with the copy"}
            </button>
          )}
          {ok && j.kind === "move" && (
            <button className="btn primary" onClick={onCloseLibrary}>
              Close the library
            </button>
          )}
          {ok && j.kind !== "bring_back" && (
            <button className="btn" onClick={() => void openFolder(j.folder, toast)}>
              Open the folder
            </button>
          )}
          <button className="btn ghost" onClick={() => void act("away", copies.dismiss)()}>
            {ok ? "OK" : "Not now"}
          </button>
        </div>
      </>
    );
  return (
    <section className="add-card drive-job" aria-labelledby="drive-job">
      <h2 id="drive-job">{jobTitle(j)}</h2>
      {body}
    </section>
  );
}

/** Shows the copy in File Explorer; a library that cannot do that hands over its path. */
async function openFolder(folder: string, toast: Toast): Promise<void> {
  try {
    await openCopy(folder);
  } catch (e) {
    if (e instanceof ApiError && e.status === 400) return toast(e.message); // it is not there any more
    toast((await toClipboard(folder)) ? `Copied ${folder}. Paste it into File Explorer's address line.` : folder);
  }
}

/** Another place than a whole drive: a new folder of the copy's own in it, unless it is a library already. */
function OtherFolder({ onChoose, onClose }: { onChoose: (folder: string) => void; onClose: () => void }) {
  const [open, setOpen] = useState<{ path: string; own: boolean } | null>(null);
  const [opening, setOpening] = useState(false);
  const to = open && (open.own ? open.path : `${open.path.replace(/\\$/, "")}\\${COPY_FOLDER}`);
  return (
    <Modal title="Another folder" look="watch-dialog" onClose={onClose}>
      <FolderChooser
        onOpening={setOpening}
        onChange={(v) => {
          const names = v?.folders.map((f) => f.name.toLowerCase()) || [];
          setOpen(v?.path ? { path: v.path, own: INSIDE.every((n) => names.includes(n)) } : null);
        }}
      />
      <div className="watch-chosen" aria-live="polite">
        {!to ? (
          <p className="muted">Open the drive or folder the copy goes into.</p>
        ) : (
          <>
            <p className="watch-name" title={to}>
              {middleEllipsis(to, 72)}
            </p>
            <p className="small muted">{open!.own ? "There is a library in this folder." : `The copy gets a folder of its own in it, called “${COPY_FOLDER}”.`}</p>
          </>
        )}
      </div>
      <div className="row">
        <button className="btn primary" disabled={!to} onClick={() => to && !opening && onChoose(to)}>
          Use this place
        </button>
        <button className="btn" onClick={onClose}>
          Cancel
        </button>
      </div>
    </Modal>
  );
}
