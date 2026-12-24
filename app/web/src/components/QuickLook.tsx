// Quick look: Space on the focused tile shows the picture as large as the window
// allows over the grid, without leaving it. The thumbnail shows at once, the full picture
// replaces it when it has loaded (the next one is fetched ahead); videos play. Arrows move in
// the grid's order (more pages load at the end), Space or Esc closes, Enter opens the viewer.
// The grid underneath keeps its scroll and selection; its focus follows the picture shown.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { basisStyle, lookKey, ownsKey, pendingNext, picBasis, step, valueKey } from "../view";
import { runValueAction } from "../valueView";
import { ValueControls } from "./ValueControls";

export type LookEntry = {
  id: number;
  kind: string;
  title: string | null;
  thumb: string | null;
  w: number | null;
  h: number | null;
  where: string; // "Tidewater · p. 12", "Harbour Lights (2019) · 1:43:00"
  full: string | null; // the full picture or video; null: only the thumbnail exists
  fav?: boolean; // in Favourites
};

type Props = {
  entries: LookEntry[];
  index: number;
  total: number | null; // all the results (the list may still be loading)
  more: boolean; // more pages can be loaded
  onIndex: (i: number) => void;
  onClose: () => void;
  onOpen: ((i: number) => void) | null; // Enter: the full viewer
  openLabel?: string;
  onNeedMore: () => void;
  onFav?: (id: number) => void; // F and the heart: only over the grid's pictures
  onList?: (id: number, anchor: DOMRect) => void; // L and the List button: the list picker
};

export function QuickLook({ entries, index, total, more, onIndex, onClose, onOpen, openLabel = "Open", onNeedMore, onFav, onList }: Props) {
  const root = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState({ w: 0, h: 0 });
  const [loaded, setLoaded] = useState<number | null>(null); // the id whose full picture is on screen
  const [failed, setFailed] = useState<number | null>(null);
  const pending = useRef<number | null>(null); // the card where "next" was pressed while the next page loads
  const e = entries[index];

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    const node = root.current;
    node?.focus();
    return () => {
      // keys go back to the grid (or the shelf card) the look was opened from, unless the focus
      // has already gone somewhere else on purpose
      const now = document.activeElement;
      if (now && now !== document.body && !node?.contains(now)) return;
      const target = before && document.contains(before) ? before : document.getElementById("grid");
      target?.focus({ preventScroll: true });
    };
  }, []);

  useLayoutEffect(() => {
    const el = stage.current;
    if (!el) return;
    const measure = () => {
      // the content box: the picture stays inside the stage's padding
      const cs = getComputedStyle(el);
      setBox({
        w: Math.max(0, el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight)),
        h: Math.max(0, el.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom)),
      });
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // the next page arrived after "next" on the last card: go on from that card (only)
  useEffect(() => {
    const r = pendingNext(pending.current, index, entries.length, more);
    if (!r.keep) pending.current = null;
    if (r.index !== null) onIndex(r.index);
  }, [entries.length, more, index]); // eslint-disable-line react-hooks/exhaustive-deps

  // the next picture is fetched ahead (one only, so the server load stays small)
  useEffect(() => {
    const n = entries[index + 1];
    if (!n?.full || n.kind === "video") return;
    const t = window.setTimeout(() => {
      const img = new Image();
      img.decoding = "async";
      img.src = n.full!;
    }, 150); // fast flips fetch nothing
    return () => window.clearTimeout(t);
  }, [index, entries]);

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (ev.defaultPrevented) return;
      const t = ev.target as HTMLElement | null;
      if (ownsKey(t, ev.key)) return; // a text box, or the arrows on a focused slider
      if (document.querySelector(".list-picker, .list-menu")) return; // the list picker over the look has the keys
      const mods = { ctrl: ev.ctrlKey, shift: ev.shiftKey, alt: ev.altKey, meta: ev.metaKey, repeat: ev.repeat };
      const inside = !!t && !!root.current?.contains(t);
      const a = lookKey(ev.key, mods, inside && !!t?.closest("button, a, video"));
      if (a === "trap") {
        // Tab stays inside the look (the page behind is covered)
        ev.preventDefault();
        ev.stopPropagation();
        const list = Array.from(root.current?.querySelectorAll<HTMLElement>("button:not([disabled]), a[href], video[controls]") || []);
        if (!list.length) return root.current?.focus();
        const i = list.indexOf(document.activeElement as HTMLElement);
        list[i < 0 ? (ev.shiftKey ? list.length - 1 : 0) : (i + (ev.shiftKey ? -1 : 1) + list.length) % list.length].focus();
        return;
      }
      if (a === "swallow") {
        ev.preventDefault();
        ev.stopPropagation();
        return;
      }
      if (a === null) {
        if (!runValueAction(valueKey(ev.key, mods, { viewer: true }))) return;
        ev.preventDefault();
        ev.stopPropagation();
        return;
      }
      // a video's own keys (Space plays) stay with it while it has the focus
      if (t?.closest("video") && (ev.key === " " || ev.key.startsWith("Arrow"))) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (a === "close") return onClose();
      if (a === "open") return onOpen?.(index);
      const s = step(index, a, entries.length, more);
      if (s.load) onNeedMore();
      pending.current = a === "next" && s.index === index && more ? index : null; // any other move forgets it
      if (s.index !== index && s.index >= 0) onIndex(s.index);
    };
    window.addEventListener("keydown", onKey, true); // before the grid and the app see it
    return () => window.removeEventListener("keydown", onKey, true);
  }, [index, entries.length, more, onClose, onOpen, onIndex, onNeedMore]);

  if (!e) return null;
  const ratio = e.w && e.h ? e.w / e.h : 4 / 3;
  const fw = Math.max(1, Math.min(box.w, box.h * ratio));
  const fh = fw / ratio;
  const video = e.kind === "video";
  const ready = loaded === e.id;
  const broken = failed === e.id;
  const count = total ?? entries.length;

  return (
    <div className="quicklook" role="dialog" aria-modal="true" aria-label={`Quick look: ${e.title || "Untitled"}`} tabIndex={-1} ref={root}>
      <div className="ql-stage value-stage" ref={stage} onClick={(ev) => ev.target === ev.currentTarget && onClose()}>
        {box.w > 0 && (
          <div className="ql-frame" style={{ width: fw, height: fh, ...basisStyle(picBasis(fw, fh)) } as React.CSSProperties}>
            {e.thumb && !ready && !(video && e.full && !broken) && <img key={"t" + e.id} className="ql-pic value-pic value-big" src={e.thumb} alt="" />}
            {e.full && !broken && video ? (
              <video key={"v" + e.id} className="ql-pic value-pic" src={e.full} poster={e.thumb || undefined} autoPlay muted loop controls onError={() => setFailed(e.id)} />
            ) : e.full && !broken ? (
              <img
                key={"f" + e.id}
                className={"ql-pic ql-full value-pic value-big" + (ready ? " ready" : "")}
                src={e.full}
                alt={e.title || ""}
                decoding="async"
                onLoad={() => setLoaded(e.id)}
                onError={() => setFailed(e.id)}
              />
            ) : null}
          </div>
        )}
      </div>
      <div className="ql-bar">
        <div className="ql-caption">
          <span className="ql-title" title={e.title || undefined}>
            {e.title || "Untitled"}
          </span>
          <span className="ql-where" title={e.where}>
            {e.where}
            {broken || !e.full ? (e.where ? " · " : "") + "thumbnail only" : !ready && !video ? (e.where ? " · " : "") + "loading the full picture…" : ""}
          </span>
        </div>
        <span className="ql-pos">
          {(index + 1).toLocaleString("en-US")} of {count.toLocaleString("en-US")}
        </span>
        <div className="spacer" />
        {onFav && (
          <button className={"btn ghost toggle fav-btn" + (e.fav ? " on" : "")} aria-pressed={!!e.fav} onClick={() => onFav(e.id)} title={e.fav ? "Remove from Favourites (F)" : "Add to Favourites (F)"}>
            {e.fav ? "♥" : "♡"}
            <span className="sr-only"> Favourite</span>
          </button>
        )}
        {onList && (
          <button className="btn ghost" onClick={(ev) => onList(e.id, ev.currentTarget.getBoundingClientRect())} title="Add to a list (L)">
            List
          </button>
        )}
        <ValueControls />
        {onOpen && (
          <button className="btn" onClick={() => onOpen(index)} title={`${openLabel} (Enter)`}>
            {openLabel}
          </button>
        )}
        <button className="btn ghost" onClick={onClose} aria-label="Close quick look (Space or Esc)" title="Close (Space or Esc)">
          ✕ Close
        </button>
      </div>
      <p className="ql-keys" aria-hidden="true">
        ← → next and previous · Enter {openLabel.toLowerCase()}
        {onFav ? " · F favourite · L add to list" : ""} · V black and white · N three values · G grey background · Q squint · Space or Esc close
      </p>
    </div>
  );
}
