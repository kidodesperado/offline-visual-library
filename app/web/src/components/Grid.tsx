// Virtualized masonry grid. Every card's thumbnail size is known (thumb_w/thumb_h), so
// the layout is computed before any picture loads: each card goes into the shortest column,
// and only the cards near the visible part of the page are in the DOM. Columns are never
// wider than the thumbnails can fill (`cap`), and one shared hover card (after 300 ms) that says
// what a picture is and where it is from. A heart on favourites, "In: ..." on the
// hover card, and tiles can be dragged onto a list in the sidebar (the selection goes along).
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Card } from "../api";
import { clock, typeOf, whereOf } from "../labels";
import { inLine, useLists } from "../lists";
import { selection, useSelection } from "../selection";
import { basisStyle, columns, greyOf, gridKey, picBasis } from "../view";

const GAP = 8;
const CARD_DELAY = 300; // ms of hover (or keyboard focus) before the hover card shows
const CARD_H = 72; // px: about the hover card's height (title and two lines)
const CARD_GRACE = 120; // ms the card waits after the pointer left a tile: crossing a gap does not flicker
const OVERSCAN = 900; // px above and below the window that stay rendered
const LOAD_AHEAD = 2000; // px before the end at which the next page is requested
export const ITEMS_MIME = "application/x-vl-items"; // pictures dragged onto a list (the file dropzone ignores it)

/** Drag the picture, or the whole selection when it is selected, with a label "12 pictures". */
function startDrag(e: React.DragEvent, id: number, sel: ReadonlySet<number>, order: number[]): void {
  const ids = sel.has(id) ? order.filter((x) => sel.has(x)).concat([...sel].filter((x) => !order.includes(x))) : [id];
  e.dataTransfer.setData(ITEMS_MIME, JSON.stringify(ids));
  e.dataTransfer.effectAllowed = "copy";
  if (ids.length > 1) {
    const label = document.createElement("div");
    label.className = "drag-label";
    label.textContent = `${ids.length.toLocaleString("en-US")} pictures`;
    document.body.appendChild(label);
    e.dataTransfer.setDragImage(label, -8, -8);
    window.setTimeout(() => label.remove(), 0);
  }
}

type Box = { x: number; y: number; w: number; h: number; col: number };

type Layout = { boxes: Box[]; cols: number[][]; height: number; colW: number; n: number };

function layout(items: Card[], width: number, target: number, cap: number): Layout {
  const { n, colW } = columns(width, target, cap, GAP);
  const heights = new Array<number>(n).fill(0);
  const cols: number[][] = Array.from({ length: n }, () => []);
  const boxes: Box[] = [];
  items.forEach((it, i) => {
    let c = 0;
    for (let k = 1; k < n; k++) if (heights[k] < heights[c] - 1) c = k;
    const ratio = it.w && it.h ? it.h / it.w : 0.75;
    const h = Math.max(40, Math.round(colW * Math.min(ratio, 3)));
    boxes.push({ x: c * (colW + GAP), y: heights[c], w: colW, h, col: c });
    cols[c].push(i);
    heights[c] += h + GAP;
  });
  return { boxes, cols, height: Math.max(0, ...heights), colW, n };
}

/** First index in a column whose box ends below `top` (boxes in a column only go down). */
function firstVisible(col: number[], boxes: Box[], top: number): number {
  let lo = 0;
  let hi = col.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const b = boxes[col[mid]];
    if (b.y + b.h < top) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

type Props = {
  items: Card[];
  size: number;
  focus: number | null;
  onFocus: (i: number | null) => void;
  onOpen: (i: number) => void;
  onLook?: (i: number) => void; // Space: quick look over the grid
  onMenu?: (i: number, x: number, y: number) => void; // right-click: Find similar, Open
  hrefFor: (c: Card) => string;
  onNeedMore: () => void;
  scrollKey: string;
  active: boolean; // false while the viewer is open over the grid: keys belong to the viewer
  labelFor?: (c: Card) => string | null; // a mark always shown on the tile: "p. 12", "1:43:00" (a work's page)
  cap?: number; // the widest column the thumbnails fill (CSS px)
  again?: number; // moves on when the library was away and is back: pictures that did not come are asked for again
};

export function Grid({ items, size, focus, onFocus, onOpen, onLook, onMenu, hrefFor, onNeedMore, scrollKey, active, labelFor, cap = Infinity, again = 0 }: Props) {
  const scroller = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [view, setView] = useState({ top: 0, height: 800 });
  const sel = useSelection();

  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const measure = () => {
      setWidth(el.clientWidth - 2 * GAP);
      setView({ top: el.scrollTop, height: el.clientHeight });
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    // a new query starts at the top
    scroller.current?.scrollTo({ top: 0 });
    setView((v) => ({ ...v, top: 0 }));
  }, [scrollKey]);

  const lay = useMemo(() => layout(items, Math.max(width, 100), size, cap), [items, width, size, cap]);

  // the hover card: one element for the whole grid; the pointer wins over the keyboard focus
  const [card, setCard] = useState<number | null>(null);
  const pointer = useRef<number | null>(null);
  const timer = useRef(0);
  const shown = useRef(false);
  shown.current = card !== null;
  const later = (f: () => void, ms: number) => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(f, ms);
  };
  const enter = useCallback((i: number) => {
    pointer.current = i;
    if (shown.current) {
      window.clearTimeout(timer.current);
      setCard(i); // a card is up: the next tile's shows at once
    } else later(() => setCard(i), CARD_DELAY);
  }, []);
  const leave = useCallback(() => {
    pointer.current = null;
    later(() => setCard(null), CARD_GRACE);
  }, []);
  useEffect(() => {
    if (pointer.current !== null) return;
    if (focus === null) {
      later(() => setCard(null), 0);
      return;
    }
    setCard(null);
    later(() => setCard(focus), CARD_DELAY);
  }, [focus]);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  useEffect(() => setCard(null), [scrollKey]);

  const onScroll = useCallback(() => {
    const el = scroller.current;
    if (el) setView({ top: el.scrollTop, height: el.clientHeight });
  }, []);

  // ask for the next page when the shortest column is close to the window's bottom
  useEffect(() => {
    if (!items.length) return;
    const shortest = Math.min(...lay.cols.map((c) => (c.length ? lay.boxes[c[c.length - 1]].y + lay.boxes[c[c.length - 1]].h : 0)));
    if (view.top + view.height + LOAD_AHEAD > shortest) onNeedMore();
  }, [view, lay, items.length, onNeedMore]);

  // keep the focused card in view, but only when the focus moves (not when a page loads)
  const layRef = useRef(lay);
  layRef.current = lay;
  useEffect(() => {
    const el = scroller.current;
    const boxes = layRef.current.boxes;
    if (focus === null || !el || !boxes[focus]) return;
    const b = boxes[focus];
    if (b.y < el.scrollTop) el.scrollTo({ top: Math.max(0, b.y - GAP) });
    else if (b.y + b.h > el.scrollTop + el.clientHeight) el.scrollTo({ top: b.y + b.h - el.clientHeight + 2 * GAP });
  }, [focus]);

  const visible: number[] = [];
  const top = view.top - OVERSCAN;
  const bottom = view.top + view.height + OVERSCAN;
  for (const col of lay.cols) {
    for (let k = firstVisible(col, lay.boxes, top); k < col.length; k++) {
      const i = col[k];
      if (lay.boxes[i].y > bottom) break;
      visible.push(i);
    }
  }
  visible.sort((a, b) => a - b);

  const order = useMemo(() => items.map((c) => c.id), [items]);

  const onKey = (e: React.KeyboardEvent) => {
    if (!active || !items.length) return;
    const cur = focus ?? -1;
    const action = gridKey(e.key, { ctrl: e.ctrlKey, shift: e.shiftKey, alt: e.altKey, meta: e.metaKey, repeat: e.repeat });
    if (action === "clear") {
      if (sel.size) selection.clear();
      else onFocus(null);
      return;
    }
    if (cur >= 0 && action) {
      e.preventDefault();
      if (action === "open") onOpen(cur);
      else if (action === "look") onLook?.(cur);
      else if (action === "select") selection.toggle(items[cur].id);
      else if (action === "menu" && onMenu) {
        const el = scroller.current?.querySelector(".tile.focused")?.getBoundingClientRect();
        onMenu(cur, el ? el.left + 16 : 100, el ? el.top + 16 : 100);
      }
      return;
    }
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (cur < 0 && action === "look") {
      e.preventDefault(); // Space with nothing focused: the first picture (not a page scroll)
      onFocus(0);
      onLook?.(0);
      return;
    }
    let next: number | null = null;
    if (cur < 0) {
      if (["ArrowRight", "ArrowDown", "ArrowLeft", "ArrowUp", "Home"].includes(e.key)) next = 0;
    } else {
      const b = lay.boxes[cur];
      const col = lay.cols[b.col];
      const k = col.indexOf(cur);
      const mid = b.y + b.h / 2;
      const nearest = (c: number) => {
        const list = lay.cols[c];
        if (!list?.length) return null;
        let best = list[0];
        for (const i of list) {
          const bb = lay.boxes[i];
          if (Math.abs(bb.y + bb.h / 2 - mid) < Math.abs(lay.boxes[best].y + lay.boxes[best].h / 2 - mid)) best = i;
        }
        return best;
      };
      if (e.key === "ArrowDown") next = col[k + 1] ?? cur;
      else if (e.key === "ArrowUp") next = col[k - 1] ?? cur;
      else if (e.key === "ArrowRight") next = nearest(b.col + 1) ?? cur;
      else if (e.key === "ArrowLeft") next = nearest(b.col - 1) ?? cur;
      else if (e.key === "Home") next = 0;
      else if (e.key === "End") next = items.length - 1;
    }
    if (next !== null) {
      e.preventDefault();
      onFocus(next);
    }
  };

  return (
    <div className="grid-scroll" ref={scroller} onScroll={onScroll} tabIndex={0} onKeyDown={onKey} aria-label="Pictures" id="grid">
      <div className="grid-canvas" style={{ height: lay.height + GAP }}>
        {visible.map((i) => {
          const b = lay.boxes[i];
          const c = items[i];
          return (
            <Tile
              key={`${c.id}.${again}`}
              card={c}
              x={b.x + GAP}
              y={b.y}
              w={b.w}
              h={b.h}
              focused={focus === i}
              selected={sel.has(c.id)}
              href={hrefFor(c)}
              label={labelFor ? labelFor(c) : null}
              index={i}
              onDragStart={(e) => startDrag(e, c.id, sel, order)}
              onEnter={enter}
              onLeave={leave}
              onMenu={
                onMenu &&
                ((e) => {
                  e.preventDefault();
                  onFocus(i);
                  onMenu(i, e.clientX, e.clientY);
                })
              }
              onClick={(e) => {
                if (e.ctrlKey || e.metaKey) {
                  e.preventDefault();
                  selection.toggle(c.id);
                  onFocus(i);
                } else if (e.shiftKey) {
                  e.preventDefault();
                  selection.range(c.id, order);
                  onFocus(i);
                } else if (e.button === 0) {
                  e.preventDefault();
                  onFocus(i);
                  onOpen(i);
                }
              }}
            />
          );
        })}
        {active && card !== null && items[card] && lay.boxes[card] && <HoverCard c={items[card]} b={lay.boxes[card]} width={Math.max(width, 100)} top={view.top + GAP} bottom={view.top + view.height - GAP} />}
      </div>
    </div>
  );
}

const CARD_MIN_W = 220;

/** What a picture is: its title, where it is from (book and page, film and time), type and size. */
function HoverCard({ c, b, width, top: viewTop, bottom }: { c: Card; b: Box; width: number; top: number; bottom: number }) {
  const w = Math.max(b.w, CARD_MIN_W);
  // the card's bottom edge (it hangs above it): the tile's bottom, or the visible bottom for a tall
  // or partly hidden tile, never outside the visible part of the grid (a card is about CARD_H tall)
  const top = Math.min(Math.max(b.y + Math.min(b.h, CARD_H), Math.min(b.y + b.h, bottom), viewTop + CARD_H), bottom);
  const left = Math.max(0, Math.min(b.x, width - w)) + GAP;
  // a book page titled by its book says only where in it: "Page 16"
  const where = c.title && c.work?.title === c.title ? (c.page != null ? `Page ${c.page}` : c.t != null ? clock(c.t) : "") : whereOf(c);
  const size = c.size ? `${c.size[0].toLocaleString("en-US")} × ${c.size[1].toLocaleString("en-US")} px` : "";
  const lists = inLine(useLists(), c.fav, c.lists);
  return (
    <div className="hover-card" style={{ left, top, width: w }} aria-hidden>
      <div className="hc-title">{c.title || "Untitled"}</div>
      {where && <div className="hc-line">{where}</div>}
      <div className="hc-line">
        {[typeOf(c), size].filter(Boolean).join(" · ")}
        {c.low && c.kind !== "video" && <span className="hc-low"> · Low resolution</span>}
      </div>
      {lists && <div className="hc-line hc-lists">{lists}</div>}
    </div>
  );
}

type TileProps = {
  card: Card;
  x: number;
  y: number;
  w: number;
  h: number;
  focused: boolean;
  selected: boolean;
  href: string;
  label: string | null;
  index: number;
  onEnter: (i: number) => void;
  onLeave: () => void;
  onClick: (e: React.MouseEvent) => void;
  onMenu?: (e: React.MouseEvent) => void;
  onDragStart: (e: React.DragEvent) => void;
};

const Tile = memo(function Tile({ card, x, y, w, h, focused, selected, href, label, index, onEnter, onLeave, onClick, onMenu, onDragStart }: TileProps) {
  const [failed, setFailed] = useState(false);
  const cls = ["tile", focused ? "focused" : "", selected ? "selected" : ""].join(" ");
  return (
    <a
      className={cls}
      href={href}
      onClick={onClick}
      onContextMenu={onMenu}
      onMouseEnter={() => onEnter(index)}
      onMouseLeave={onLeave}
      style={{ transform: `translate(${x}px, ${y}px)`, width: w, height: h, ...basisStyle(picBasis(w, h)), ...tileColors(card.color) } as React.CSSProperties}
      aria-label={[card.title || "Untitled", whereOf(card)].join(", ")}
      tabIndex={-1}
      draggable
      onDragStart={onDragStart}
    >
      {card.thumb && !failed ? (
        <img src={card.thumb} alt={card.title || ""} loading="lazy" decoding="async" onError={() => setFailed(true)} draggable={false} />
      ) : (
        <span className="tile-missing">{card.thumb ? "Thumbnail unavailable" : "No thumbnail yet"}</span>
      )}
      {card.kind === "video" && <span className="badge play" aria-label="Video">▶</span>}
      {card.low && card.kind !== "video" && !card.broken && !card.missing && <span className="badge low">Low res</span>}
      {(card.broken || card.missing) && !card.not_here && <span className="badge warn">{card.missing ? "Original missing" : "Damaged original"}</span>}
      {selected && <span className="badge check" aria-label="Selected">✓</span>}
      {card.fav && (
        <span className="badge fav" aria-label="Favourite" title="Favourite">
          ♥
        </span>
      )}
      {label && <span className="badge mark">{label}</span>}
      <span className="tile-title">{card.title}</span>
    </a>
  );
});

/** A tile's placeholder colour, and its grey for the value view (app.css picks one). */
function tileColors(color: string | null): React.CSSProperties {
  if (!color) return {};
  return { "--tile-color": color, "--tile-grey": greyOf(color) || color } as React.CSSProperties;
}
