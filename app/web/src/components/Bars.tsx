// Lines under the top bar: what the user should know about this library as a
// whole. It was moved, its database is damaged, it may be a copy, or a copy that is plugged in
// has changes that are not here yet. And the question that asks what this folder is.
import { ReactNode, useState } from "react";
import { errorText, post, postJson, Question } from "../api";
import { jobTitle, running, stepText } from "../carry";
import { copies, useCopies } from "../copies";
import { library, useLibrary } from "../library";
import { navigate } from "../route";
import { Modal } from "./Modal";
import { PathText } from "./PathText";

type Toast = (m: string) => void;

function Line({ look = "", children }: { look?: string; children: ReactNode }) {
  return (
    <div className={"bar-line " + look} role="status">
      {children}
    </div>
  );
}

/** `onDrives`: the page "Copy to a drive" is open; it tells about the copies itself. */
export function Bars({ onDrives, toast }: { onDrives: boolean; toast: Toast }) {
  const { health } = useLibrary();
  const c = useCopies();
  const [later, setLater] = useState(false); // the question was put off: a line asks it again
  const [asking, setAsking] = useState(false);
  const question = health?.question;
  const notice = health?.notice;
  const act = (url: string) => post(url).then(() => library.read(), (e: unknown) => toast(errorText(e)));
  const offered = onDrives || (c.fromLine && c.job) ? [] : c.waiting.filter((w) => c.notNow[w.folder] !== w.changes);
  return (
    <>
      {notice && (
        <Line look={notice.id === "damaged" ? "bad" : ""}>
          <p>
            <PathText text={notice.text} />
          </p>
          {notice.action && (
            <button className="btn small" onClick={() => void act(notice.action!.post)}>
              {notice.action.title}
            </button>
          )}
        </Line>
      )}
      {question && later && !asking && (
        <Line>
          <p>Is this folder a copy?</p>
          <button className="btn small" onClick={() => setAsking(true)}>
            Answer…
          </button>
        </Line>
      )}
      {c.fromLine && c.job && !onDrives && <BringingBack toast={toast} />}
      {offered.map((w) => (
        <Line key={w.folder}>
          <p>
            The copy on {w.name} has {w.changes === 1 ? "one change that is" : `${w.changes.toLocaleString("en-US")} changes that are`} not here yet.
          </p>
          <button className="btn small" onClick={() => void copies.bringBack(w.folder, true).catch((e: unknown) => toast(errorText(e)))}>
            Bring them back
          </button>
          <button className="btn ghost small" onClick={() => copies.notNow(w)}>
            Not now
          </button>
        </Line>
      ))}
      {question && (!later || asking) && (
        <WhatIsThis
          q={question}
          onLater={() => {
            setLater(true);
            setAsking(false);
          }}
        />
      )}
    </>
  );
}

/** The bring-back that was begun from the line: how it goes, and how it ended. */
function BringingBack({ toast }: { toast: Toast }) {
  const j = useCopies().job!;
  const away = () => void copies.dismiss().catch((e: unknown) => toast(errorText(e)));
  if (running(j))
    return (
      <Line>
        <span className="spinner" aria-hidden />
        <p>
          {jobTitle(j)}. <span className="muted">{stepText(j)}</span>
        </p>
      </Line>
    );
  return (
    <Line look={j.state === "failed" ? "bad" : ""}>
      <p>
        <PathText text={j.error || j.text} />
      </p>
      {j.state === "failed" ? (
        <button className="btn small" onClick={() => void copies.bringBack(j.folder, true).catch((e: unknown) => toast(errorText(e)))}>
          Try again
        </button>
      ) : (
        <button className="btn small" onClick={() => navigate("/drive")}>
          What came back
        </button>
      )}
      <button className="icon-btn" onClick={away} aria-label="Put this message away" title="Put this message away">
        ✕
      </button>
    </Line>
  );
}

/** A folder that was copied by hand: the app cannot know what it is, so the user says it. Until
 * then the watched folders are left alone. No key and no click beside it closes the question. */
function WhatIsThis({ q, onLater }: { q: Question; onLater: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const answer = async (choice: string) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await postJson("/api/question", { choice });
      await library.renew();
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };
  return (
    <Modal title="Is this folder a copy?" look="question" onClose={onLater} locked>
      <p>
        <PathText text={q.text} />
      </p>
      {/* none of them has the focus at first: Enter pressed out of habit answers nothing */}
      {q.choices.map((c) => (
        <button key={c.id} className="choice" onClick={() => void answer(c.id)} aria-disabled={busy || undefined}>
          <span className="choice-title">{c.title}</span>
          <span className="small muted">{c.note}</span>
        </button>
      ))}
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
      <div className="tag-dialog-foot">
        <span className="small muted">Until you say it, no new files are taken from watched folders.</span>
        <button className="btn ghost" onClick={onLater}>
          Later
        </button>
      </div>
    </Modal>
  );
}

/** Before the library is closed while something runs: what becomes of it. */
export function CloseDialog({ running: runs, onClose, onStay }: { running: { what: string; text: string }[]; onClose: () => void; onStay: () => void }) {
  return (
    <Modal title="Close the library?" look="closing" onClose={onStay} plain>
      {runs.map((r, i) => (
        <p key={i}>{r.text}</p>
      ))}
      <div className="row">
        <button className="btn primary" onClick={onClose}>
          Close
        </button>
        <button className="btn" onClick={onStay} autoFocus>
          Keep it open
        </button>
      </div>
    </Modal>
  );
}

/** "Copy on E:" beside the name, on a copy only. */
export function CopyBadge() {
  const mark = useLibrary().health?.copy;
  if (!mark) return null;
  const tip = [mark.label, "Changes you make here can be brought back with “Bring them back” in the main library."];
  if (mark.left_out.length) tip.push(`Not on this copy: ${mark.left_out.join(", ")}.`);
  // in a narrow window first the day goes, then the place: "Copy" always stays
  const [, word, at, day] = /^(\S+)(.*?)( · .*)?$/.exec(mark.label) || ["", mark.label, "", ""];
  return (
    <span className="copy-badge" title={tip.join("\n")} tabIndex={0} aria-label={tip.join(". ")}>
      {word}
      <span className="copy-at">{at}</span>
      <span className="copy-day">{day}</span>
    </span>
  );
}
