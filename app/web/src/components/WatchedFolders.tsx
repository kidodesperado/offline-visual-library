// The Add panel's watched folders: where Update looks for new files, how many wait
// there, and the Update button. Folders are added in a dialog and removed here (with Undo);
// neither ever touches a file.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { addWatch, ApiError, errorText, getWatch, NameReason, post, Progress, removeWatch, SizeLimit, WatchData, WatchFolder } from "../api";
import { count, updateLine, updateText, watchText } from "../adding";
import { useLibrary } from "../library";
import { FileList } from "./FileList";
import { LimitButton } from "./LimitButton";

type Props = {
  progress: Progress | null;
  changed: number; // moves on when a folder was added in the dialog
  onWatch: () => void; // the dialog
  onStarted: () => void; // Update was taken by the library
  toast: (m: string, action?: { label: string; run: () => void }) => void;
};

let asked = false; // an Update was asked for while files are being added: it begins after them, also when the panel is closed meanwhile

function news(w: WatchFolder): { text: string; look: string } {
  if (!w.exists) return { text: "folder not found", look: " warn" };
  if (w.new_files === null) return { text: "counting…", look: "" };
  return w.new_files ? { text: `${w.new_files.toLocaleString("en-US")} new`, look: " some" } : { text: "nothing new", look: "" };
}

export function WatchedFolders({ progress, changed, onWatch, onStarted, toast }: Props) {
  const [data, setData] = useState<WatchData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [waits, setWaits] = useState(asked);
  const list = useRef<HTMLUListElement>(null);
  const another = useRef<HTMLButtonElement>(null);
  const removed = useRef(-1); // the row whose button had the focus and is gone: the next row's takes it
  useLayoutEffect(() => {
    if (removed.current < 0) return;
    const rest = list.current?.querySelectorAll<HTMLElement>(".watch-x");
    (rest?.[Math.min(removed.current, rest.length - 1)] || another.current)?.focus();
    removed.current = -1;
  }, [data]);
  const u = progress?.update;
  const updating = !!u?.running && u.what !== "add";
  const adding = !!u?.running && u.what === "add";
  useEffect(() => {
    if (u && !adding) setWaits(false);
  }, [u, adding]);
  useEffect(() => {
    asked = waits;
  }, [waits]);

  const load = useCallback(
    () =>
      getWatch().then(
        (d) => setData(d),
        (e: unknown) => e instanceof ApiError && e.status !== 404 && setError(e.message), // 404: an older library; Update still works
      ),
    [],
  );
  const { back } = useLibrary();
  useEffect(() => {
    setError(null); // what went wrong before the library was away means nothing now
    void load();
  }, [load, changed, updating, back]); // after an update the numbers are new
  useEffect(() => {
    if (!data?.folders.some((f) => f.exists && f.new_files === null)) return;
    const t = window.setTimeout(() => void load(), 1200); // still counting
    return () => window.clearTimeout(t);
  }, [data, load]);
  useEffect(() => {
    const again = () => void load(); // back from the browser, perhaps with new downloads
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [load]);

  const off = updating || starting || waits;
  const start = () => {
    if (off) return;
    setStarting(true);
    setError(null);
    post("/api/update")
      .then(
        () => (adding ? setWaits(true) : onStarted()),
        (e: unknown) => setError(errorText(e)),
      )
      .finally(() => window.setTimeout(() => setStarting(false), 2000)); // until the next progress shows it
  };

  const remove = async (w: WatchFolder, at: number) => {
    setError(null);
    try {
      const r = await removeWatch(w.id);
      removed.current = at;
      setData((d) => d && { ...d, folders: d.folders.filter((f) => f.id !== w.id) });
      toast(`No longer watching ${w.label}`, {
        label: "Undo",
        run: () =>
          addWatch(r.undo).then(
            () => {
              toast(`Watching ${w.label} again`);
              void load();
            },
            (e: unknown) => toast(errorText(e)),
          ),
      });
      void load();
    } catch (e) {
      setError(errorText(e));
      void load();
    }
  };

  const folders = data?.folders || [];
  const fresh = folders.reduce((n, f) => n + (f.new_files || 0), 0);
  const imp = u && u.what !== "add" ? (u.import as Record<string, unknown> | null | undefined) : null;
  const none = !!data && !data.error && !folders.length; // as on a copy, unless one was added there
  const left = (imp?.not_taken as NameReason[] | undefined) || []; // files the user can do something about (told once)
  const leftAll = Math.max(left.length, Number(imp?.not_taken_total) || 0);
  const limit = (imp?.limit as SizeLimit | null | undefined) || null; // the library's own size limit was in the way
  return (
    <section className="block" aria-label="Watched folders">
      <h3>Watched folders</h3>
      {none ? <p className="small">No folder is watched. Files you add above need none.</p> : <p className="small muted">The library looks in these folders when you press Update.</p>}
      {folders.length > 0 && (
        <ul className="watch-list" ref={list}>
          {folders.map((w, i) => {
            const n = news(w);
            return (
              <li key={w.id}>
                <span className="watch-label" title={w.path}>
                  {w.label}
                </span>
                <span className={"watch-new" + n.look}>{n.text}</span>
                <button className="icon-btn watch-x" onClick={() => void remove(w, i)} aria-label={`Stop watching ${w.label}`} title={`Stop watching ${w.label}. Its files stay where they are.`}>
                  ✕
                </button>
                <span className="watch-what">
                  {w.what}
                  {w.folder ? `, to Folders › ${w.folder}` : ""}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {data?.error && <p className="error small">{data.error}</p>}
      <div className="row">
        {/* aria-disabled, not disabled: the button keeps the focus it was pressed with. Nothing watched: nothing to update */}
        {(!none || updating) && (
          <button className={"btn" + (updating ? " busy" : "")} onClick={start} aria-disabled={off || undefined}>
            {updating ? "Updating…" : waits ? "Update waits…" : starting ? "Starting…" : fresh ? `Update (${count(fresh, "new file")})` : "Update"}
          </button>
        )}
        <button className="btn ghost" onClick={onWatch} ref={another} disabled={!data}>
          Watch another folder…
        </button>
      </div>
      <div aria-live="polite">
        {updating ? (
          <p className="small">{updateLine(u, progress?.eta_min)}</p>
        ) : waits ? (
          <p className="small">The update begins when the files above are in.</p>
        ) : u?.error && u.what !== "add" ? (
          <>
            <p className="error small">Last update: {u.error}</p>
            {limit && <LimitButton limit={limit} onDone={start} toast={toast} />}
          </>
        ) : imp ? (
          <p className="small">Last update: {updateText(imp)}.</p>
        ) : null}
        {!updating && leftAll === 1 && left[0] && (
          <p className="small">
            1 file was not taken: {left[0].name}
            <span className="add-why muted">{left[0].reason}</span>
          </p>
        )}
        {!updating && leftAll > 1 && <FileList title={`${count(leftAll, "file")} were not taken`} rows={left} total={leftAll} />}
        {error && <p className="error small">{error}</p>}
      </div>
      <p className="small muted">{watchText(folders)}</p>
    </section>
  );
}
