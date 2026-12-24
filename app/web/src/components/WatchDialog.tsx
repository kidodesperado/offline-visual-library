// "Watch another folder": the folder is chosen in the app's own chooser, with what is
// in it, what it looks like and its name in the library. When it cannot be watched, the reason
// stands there and the button is off. Nothing in the folder is ever changed.
import { useState } from "react";
import { addWatch, errorText, FolderView, WatchFolder } from "../api";
import { insideText, nameProblem } from "../adding";
import { middleEllipsis } from "../labels";
import { FolderChooser } from "./FolderChooser";
import { Modal } from "./Modal";
import { NameField } from "./NameField";

type Props = {
  names: string[]; // folder names in use, as suggestions
  onDone: (w: WatchFolder) => void;
  onClose: () => void;
};

// what the folder holds: the library looks, and the user can say otherwise
const HOLDS: [string, string][] = [
  ["auto", "Pictures, videos and books"],
  ["films", "Films and series, a folder for each"],
  ["games", "Games, a folder for each"],
];

export function WatchDialog({ names, onDone, onClose }: Props) {
  const [view, setView] = useState<FolderView | null>(null);
  const [name, setName] = useState<string | null>(null); // null: the folder's own name
  const [said, setSaid] = useState<string | null>(null); // null: what the library thinks it holds
  const [opening, setOpening] = useState(false); // another folder than the one shown
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const changed = (v: FolderView | null) => {
    if (v?.path !== view?.path) {
      setName(null);
      setSaid(null);
      setError(null);
    }
    setView(v);
  };
  const own = view?.crumbs[view.crumbs.length - 1]?.name || "";
  const kind = said ?? view?.looks_like?.kind ?? "auto";
  const needsName = kind === "auto"; // titles are called what their folders are called
  const folder = name ?? own;
  const badName = needsName && view?.path && !view.problem ? nameProblem(folder) : null;
  const ready = !!view?.path && !view.problem && !badName;

  const run = async () => {
    if (!ready || opening || busy) return;
    setBusy(true);
    setError(null);
    try {
      onDone(await addWatch({ path: view!.path!, folder: needsName ? folder.trim() : null, kind }));
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };

  return (
    <Modal title="Watch another folder" look="watch-dialog" onClose={onClose}>
      <FolderChooser onChange={changed} onOpening={setOpening} />
      <div className="watch-chosen" aria-live="polite">
        {!view?.path ? (
          <p className="muted">Open the folder you want to watch.</p>
        ) : (
          <>
            <p className="watch-name" title={view.path}>
              {middleEllipsis(view.path, 72)}
            </p>
            {view.problem ? (
              <p className="warn">{view.problem}</p>
            ) : (
              <p className="small muted">
                {view.counts ? insideText(view.counts) : "Counting what is in it…"}
              </p>
            )}
          </>
        )}
      </div>
      <div className={"watch-where" + (view?.path && !view.problem ? "" : " off")}>
        <label className="add-way" htmlFor="watch-holds">
          It holds
        </label>
        <select id="watch-holds" className="select" value={kind} onChange={(e) => setSaid(e.target.value)}>
          {HOLDS.map(([k, text]) => (
            <option key={k} value={k}>
              {text}
            </option>
          ))}
        </select>
        {needsName ? (
          <>
            <span className="add-way">Its pictures go to Folders ›</span>
            <NameField value={folder} onChange={setName} names={names} label="Name in the library" problem={badName} up onEnter={() => void run()} />
          </>
        ) : (
          <>
            <span className="add-way">They go to</span>
            <span>{kind === "films" ? "Films, by the names of their folders: Harbour Lights (2019)" : "Games, by the names of their folders: Paper Rivers (2021)"}</span>
          </>
        )}
      </div>
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
      <div className="tag-dialog-foot">
        <span className="muted small">Its files are copied when you press Update. Your folder stays as it is.</span>
        <span className="row nowrap">
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn primary" onClick={() => void run()} disabled={!ready} aria-busy={busy}>
            {busy ? "Working…" : "Watch this folder"}
          </button>
        </span>
      </div>
    </Modal>
  );
}
