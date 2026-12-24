// What stands over the app, or instead of it, when the library is not there: it went
// away (closed elsewhere, its drive unplugged) and comes back by itself, another one answers
// now, or the user closed it.
import { useEffect, useRef } from "react";
import { App } from "../App";
import { safely } from "../carry";
import { useLibrary } from "../library";

export function Root() {
  const { link, eject } = useLibrary();
  if (link === "closed") return <Closed eject={eject} />;
  return (
    <>
      <div className="app-root" inert={link !== "ok"}>
        <App />
      </div>
      {link !== "ok" && <Gone other={link === "other"} />}
    </>
  );
}

function Gone({ other }: { other: boolean }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const was = document.activeElement as HTMLElement | null;
    box.current?.focus();
    return () => was?.focus?.({ preventScroll: true }); // the user goes on where they were
  }, []);
  return (
    <div className="gone" role="alertdialog" aria-modal="true" aria-labelledby="gone-title" aria-describedby="gone-text" tabIndex={-1} ref={box}>
      <div className="gone-box">
        <h1 id="gone-title">{other ? "Another library is open now." : "The library is not running."}</h1>
        {other ? (
          <>
            <p id="gone-text">This page belongs to the library that was open before.</p>
            <button className="btn primary" onClick={() => window.location.assign("/")} autoFocus>
              Open it
            </button>
          </>
        ) : (
          <>
            <p id="gone-text">
              It was closed, or its drive was unplugged. Plug the drive in, then double-click <span className="nowrap">Start Library.bat</span>.
            </p>
            <p className="muted">This page goes on by itself as soon as it runs again.</p>
          </>
        )}
      </div>
    </div>
  );
}

function Closed({ eject }: { eject: string | null }) {
  const box = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    document.title = "Visual Library";
    box.current?.focus();
  }, []);
  return (
    <main className="gone closed">
      <div className="gone-box">
        <h1 tabIndex={-1} ref={box}>
          The library is closed. You can close this window.
        </h1>
        {eject && <p>{safely(eject)}</p>}
      </div>
    </main>
  );
}
