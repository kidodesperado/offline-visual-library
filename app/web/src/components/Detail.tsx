// Detail view over the grid: the picture or video fills the stage
// (small originals are scaled up and marked; wheel zooms around the cursor, drag pans, click or
// Z switches between fit and full size), the value-check switches, and an information panel:
// actions on top, the item's own name, a meta line, a card that says where it lies (a book's
// page with previous and next, a spread's two pages, a picture's page with the crop outlined, a
// film's credits, a folder), the stages of the same design, copies elsewhere, the palette, tags
// grouped by facet (T or "Add tag" opens the add box, x removes, removed
// tags can be restored, every change has Undo), its text, and the file and processing details folded away.
// A Favourite toggle and "Add to list" among the actions, and an "In lists" block above
// the tags (a chip per list opens it, its x takes the picture out).
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiError, changeItemTag, Detail as D, get, ItemTagResult, post, Tag, TagAction } from "../api";
import { clock, colorName, detailTitle, middleEllipsis, originOf, pagesLabel, PROCESS_LABELS, repeats, roleLabel, SOURCE_LABELS, stageLabels, typeOf, valueHint, valueLabel } from "../labels";
import { colorOf, listsStore, useListActions, useLists } from "../lists";
import { prefs } from "../prefs";
import { useValueView } from "../valueView";
import { basisStyle, devicePx, fitBasis, greyOf, lstar, ownsKey, picBasis, screenScale } from "../view";
import { TagAdder } from "./TagEditor";
import { ValueControls } from "./ValueControls";

const MAX_ZOOM = 8; // 800 %
const MIN_OF_FIT = 0.1; // zoom out to a tenth of the fitted size (or of 1:1 for small originals)
const WHEEL_STEP = 1.0015; // per wheel pixel: one notch (100 px) is about 16 %
const UPSCALE_NOTE = 1.25; // "shown larger than its size" from this factor on
const NARROW = 1080; // below this window width (about 1100 px) the panel is a drawer over the picture
const IDLE_MS = 3000; // the key hints fade after this long without the mouse moving
const PREFETCH_MS = 250; // the next item is fetched this long after one shows

type Zoom = { s: number; x: number; y: number }; // scale and the picture's top-left corner in the stage

type Props = {
  id: number;
  position: { at: number; total: number | null } | null; // where it is in the list behind
  canBack: boolean; // opened from another picture (Also in, Stages, a page): Back returns there
  nextId: number | null; // fetched ahead
  onClose: () => void;
  onBack: () => void;
  onPrev: (() => void) | null;
  onNext: (() => void) | null;
  onOpenItem: (id: number) => void; // a jump to a related item (a new history entry)
  onStepItem: (id: number) => void; // a book's previous or next page (like the arrows)
  onFilterTag: (facet: string, value: string) => void;
  onOpenWork: (id: number) => void; // the work's page
  onOpenFolder: (name: string) => void;
  onOpenReview: (bookId: number) => void;
  onSimilar: (id: number) => void;
  onFindColor: (hex: string) => void; // pictures with this colour (the colour search)
  toast: (msg: string, action?: { label: string; run: () => void }) => void;
  onTagsChanged?: () => void; // the sidebar counts again
  undoToast?: (r: { change: string | null; label: string }, after?: () => void) => void; // the change's message with Undo
  again?: number; // moves on when the library was away and is back: the picture is read again
};

const ORIGIN: Record<string, string> = { source: "from the source", auto: "added automatically (may be wrong)", manual: "added by you" };
const WAS: Record<string, string> = { source: "from the source", auto: "added automatically" };
// facets the meta line, a work's card or a folder's path already say
const META_FACETS = new Set(["Source", "Type", "Format", "Quality"]);
const WORK_FACETS = new Set(["Director", "DOP", "Production designer", "Studio", "Developer", "Year"]);
const FOLDER_FACETS = new Set(["Collection", "Folder"]);
const GROUP_ORDER = ["Tags", "Subject", "Look", "Games", "Release", "Credits", "Other", "Stage"];
const rank = (g: string) => GROUP_ORDER.indexOf(g) + 1 || GROUP_ORDER.length + 1;

function bytes(n: number): string {
  if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(2) + " GB";
  if (n >= 1024 ** 2) return (n / 1024 ** 2).toFixed(1) + " MB";
  return Math.max(1, Math.round(n / 1024)) + " KB";
}

/** Clipboard API first; the older copy command where a browser refuses it (it still needs a click). */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    ta.remove();
    return ok;
  }
}

// the items fetched ahead (the next one while this one is looked at): used once
const ahead = new Map<number, D>();

/** Forget the items fetched ahead (their tags changed on a selection). */
export function forgetAhead(): void {
  ahead.clear();
}

const NOT_HERE = "The full-size file is not on this copy."; // left at home on purpose
const UNPLAYABLE = "This browser can't play this kind of video. The file itself is fine: press Show in Explorer, then open it with your own player.";

const storedPanel = () => prefs.getItem("vl.inspector") !== "0";

function useNarrow(): boolean {
  // a media query, not the resize event: it also follows a window sized before the page settled
  const [mq] = useState(() => window.matchMedia(`(max-width: ${NARROW - 1}px)`));
  const [n, setN] = useState(mq.matches);
  useEffect(() => {
    const on = () => setN(mq.matches);
    on();
    mq.addEventListener("change", on);
    window.addEventListener("resize", on);
    return () => {
      mq.removeEventListener("change", on);
      window.removeEventListener("resize", on);
    };
  }, [mq]);
  return n;
}

export function Detail(props: Props) {
  const { id, position, canBack, nextId, onClose, onBack, onPrev, onNext, onOpenItem, onStepItem, onFilterTag, onOpenWork, onOpenFolder, onOpenReview, onSimilar, onFindColor, toast, onTagsChanged, undoToast, again = 0 } = props;
  const [d, setD] = useState<D | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [zoom, setZoom] = useState<Zoom | null>(null); // null: the picture fits the stage
  const [fit, setFit] = useState<number | null>(null); // the fitted scale (above 1: shown larger than its size)
  const [nat, setNat] = useState<{ w: number; h: number } | null>(null); // the loaded picture's own size
  const [stageBox, setStageBox] = useState<{ w: number; h: number } | null>(null); // the room a fitted picture has
  const stageRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const infoRef = useRef<HTMLElement>(null);
  const drag = useRef<{ x: number; y: number; zx: number; zy: number; moved: boolean; id: number } | null>(null);
  const values = useValueView();
  const [failed, setFailed] = useState(false); // the original could not be loaded
  const [unplayable, setUnplayable] = useState<number | null>(null); // ... although it is there: a film of a kind this browser does not know
  /** The browser says only that it cannot play a film: is its file there all the same? */
  const filmFailed = (url: string) => {
    setFailed(true);
    void fetch(url, { headers: { Range: "bytes=0-0" } }).then((r) => r.ok && setUnplayable(id), () => undefined);
  };
  const [compare, setCompare] = useState(false); // the stages side by side
  const [allText, setAllText] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const narrow = useNarrow();
  const [docked, setDocked] = useState(storedPanel); // the panel beside the picture (wide windows; remembered)
  const [drawer, setDrawer] = useState(false); // the panel over the picture (narrow windows)
  const panelOpen = narrow ? drawer : docked;
  const togglePanel = useCallback(() => {
    if (narrow) setDrawer((o) => !o);
    else
      setDocked((o) => {
        prefs.setItem("vl.inspector", o ? "0" : "1");
        return !o;
      });
  }, [narrow]);
  const [idle, setIdle] = useState(false);

  useEffect(() => {
    // keys go to the viewer, not to the grid behind it; the grid gets focus back on close
    const before = document.activeElement as HTMLElement | null;
    root.current?.focus();
    return () => {
      const grid = document.getElementById("grid");
      (grid || before)?.focus({ preventScroll: true });
    };
  }, []);

  // the key hints fade while the mouse rests
  useEffect(() => {
    let t = window.setTimeout(() => setIdle(true), IDLE_MS);
    const wake = () => {
      setIdle(false);
      window.clearTimeout(t);
      t = window.setTimeout(() => setIdle(true), IDLE_MS);
    };
    window.addEventListener("pointermove", wake);
    return () => {
      window.clearTimeout(t);
      window.removeEventListener("pointermove", wake);
    };
  }, []);

  // ---- zoom: a transform on the loaded picture (no new request)
  const clamp = useCallback(
    (z: Zoom): Zoom => {
      const el = stageRef.current;
      if (!el || !nat) return z;
      const bw = el.clientWidth;
      const bh = el.clientHeight;
      const sw = nat.w * z.s;
      const sh = nat.h * z.s;
      return { s: z.s, x: sw <= bw ? (bw - sw) / 2 : Math.min(0, Math.max(bw - sw, z.x)), y: sh <= bh ? (bh - sh) / 2 : Math.min(0, Math.max(bh - sh, z.y)) };
    },
    [nat],
  );
  /** The picture as it is now: scale and position (the fitted one measured on screen). */
  const current = useCallback((): Zoom | null => {
    if (zoom) return zoom;
    const el = stageRef.current;
    const img = imgRef.current;
    if (!el || !img || !nat) return null;
    const b = el.getBoundingClientRect();
    const r = img.getBoundingClientRect();
    return { s: r.width / nat.w, x: r.left - b.left, y: r.top - b.top };
  }, [zoom, nat]);
  const fitScale = useCallback((): number | null => {
    const el = stageRef.current;
    if (!el || !nat) return null;
    // the fitted picture fills the stage inside its padding: small originals are scaled up
    const cs = getComputedStyle(el);
    const w = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
    const h = el.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
    return Math.max(0.01, Math.min(w / nat.w, h / nat.h));
  }, [nat]);
  /** Zoom to scale `s` keeping the stage point (cx, cy) still; at the fit: back to fit. */
  const zoomTo = useCallback(
    (s: number, cx?: number, cy?: number) => {
      const cur = current();
      const el = stageRef.current;
      const f = fitScale();
      if (!cur || !el || f === null) return;
      const one = 1 / devicePx(window.devicePixelRatio); // one picture pixel per screen pixel
      if (Math.abs(s - f) < f * 0.001) return setZoom(null);
      // below the fit too, down to a tenth of it: a small view judges the composition (centred by clamp)
      s = Math.max(Math.min(f, one) * MIN_OF_FIT, Math.min(MAX_ZOOM, s));
      const px = cx ?? el.clientWidth / 2;
      const py = cy ?? el.clientHeight / 2;
      setZoom(clamp({ s, x: px - ((px - cur.x) * s) / cur.s, y: py - ((py - cur.y) * s) / cur.s }));
    },
    [current, fitScale, clamp],
  );
  const zoomBy = (f: number) => {
    const cur = current();
    if (cur) zoomTo(cur.s * f);
  };
  const toggleZoom = (cx?: number, cy?: number) => (zoom ? setZoom(null) : zoomTo(1 / devicePx(window.devicePixelRatio), cx, cy));

  // the fitted size, kept up to date when the window or the panel changes
  useLayoutEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const measure = () => {
      const cs = getComputedStyle(el);
      const w = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
      const h = el.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
      setStageBox((b) => (b && b.w === w && b.h === h ? b : { w, h }));
      setFit(fitScale());
      setZoom((z) => (z ? clamp(z) : z));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [fitScale, clamp, panelOpen, narrow]); // the panel opening or closing resizes the stage at once

  // the wheel zooms around the cursor (a native listener: React's wheel events cannot cancel the scroll)
  const zoomRef = useRef(zoomTo);
  zoomRef.current = zoomTo;
  const currentRef = useRef(current);
  currentRef.current = current;
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (!imgRef.current || (e.target as HTMLElement).closest(".stage-bar, .stage-top, .nav")) return;
      e.preventDefault();
      const cur = currentRef.current();
      if (!cur) return;
      const b = el.getBoundingClientRect();
      const dy = e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY; // lines or pixels
      zoomRef.current(cur.s * WHEEL_STEP ** -dy, e.clientX - b.left, e.clientY - b.top);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  // drag pans; a press without a move switches between fit and full size at that point
  const onPointerDown = (e: React.PointerEvent) => {
    if (e.button !== 0) return;
    const z = zoom ?? { s: 0, x: 0, y: 0 };
    drag.current = { x: e.clientX, y: e.clientY, zx: z.x, zy: z.y, moved: false, id: e.pointerId };
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    e.preventDefault(); // no native image drag
  };
  const onPointerMove = (e: React.PointerEvent) => {
    const g = drag.current;
    if (!g || g.id !== e.pointerId) return;
    const dx = e.clientX - g.x;
    const dy = e.clientY - g.y;
    if (!g.moved && Math.hypot(dx, dy) < 4) return;
    g.moved = true;
    if (zoom) setZoom(clamp({ s: zoom.s, x: g.zx + dx, y: g.zy + dy }));
  };
  const onPointerUp = (e: React.PointerEvent) => {
    const g = drag.current;
    drag.current = null;
    if (!g || g.moved || g.id !== e.pointerId) return;
    const b = stageRef.current?.getBoundingClientRect();
    toggleZoom(b ? e.clientX - b.left : undefined, b ? e.clientY - b.top : undefined);
  };

  // ---- the item: fetched (or taken from the one fetched ahead); the panel starts at its top
  useEffect(() => {
    const c = new AbortController();
    setError(null);
    setZoom(null);
    setNat(null);
    setFit(null);
    setFailed(false);
    setCompare(false);
    setAllText(false);
    if (infoRef.current) infoRef.current.scrollTop = 0;
    const ready = ahead.get(id);
    if (ready) {
      ahead.delete(id);
      setD(ready);
    } else
      get<D>(`/api/items/${id}`, c.signal)
        .then(setD)
        .catch((e: unknown) => {
          if ((e as Error).name !== "AbortError") setError(e instanceof ApiError ? e.message : String(e));
        });
    return () => c.abort();
  }, [id, again]);

  const shown = d && d.id === id ? d : null;

  // ---- lists and Favourites: read again whenever a list changes anywhere
  const listsState = useLists();
  const listActs = useListActions();
  const listVersion = useRef(listsState.version);
  useEffect(() => {
    if (listVersion.current === listsState.version) return;
    listVersion.current = listsState.version;
    ahead.clear(); // pictures fetched ahead carry the old lists
    const c = new AbortController();
    get<D>(`/api/items/${id}`, c.signal).then(
      (n) => {
        setD((cur) => (cur && cur.id === n.id ? { ...cur, favorite: n.favorite, in_lists: n.in_lists, fav: n.fav, lists: n.lists } : cur));
        listsStore.setFav([n.id], null); // read again: the heart shown at once is no longer needed
      },
      () => undefined,
    );
    return () => c.abort();
  }, [listsState.version, id]);

  // fetch the next item ahead (its data and its picture): one request ahead, cancelled on a fast flip
  useEffect(() => {
    if (!shown || nextId === null || ahead.has(nextId)) return;
    const c = new AbortController();
    const t = window.setTimeout(() => {
      get<D>(`/api/items/${nextId}`, c.signal).then(
        (n) => {
          ahead.set(nextId, n);
          while (ahead.size > 4) ahead.delete(ahead.keys().next().value as number);
          if (n.file && n.kind !== "video" && !n.missing && !n.broken) new Image().src = n.file.url;
        },
        () => undefined,
      );
    }, PREFETCH_MS);
    return () => {
      window.clearTimeout(t);
      c.abort();
    };
  }, [shown, nextId]);

  const book = shown?.book ?? null;
  const prevPage = book?.prev_page ?? null;
  const nextPage = book?.next_page ?? null;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // a key typed with AltGr ([ and ] on many European keyboards) arrives as Ctrl+Alt: it still counts;
      // a real Alt or Ctrl does not (Alt+Left stays the browser's Back)
      const altGr = e.getModifierState?.("AltGraph");
      if (e.defaultPrevented || e.metaKey || ((e.altKey || e.ctrlKey) && !altGr)) return;
      const t = e.target as HTMLElement | null;
      if (ownsKey(t, e.key)) return; // a text box, or the arrows on a focused slider (squint strength)
      if (document.querySelector(".panel, .keys, .list-picker, .list-menu")) return; // the Add panel, the key list or the list picker is on top
      // a video keeps its own keys (play, seek, volume); Esc, Page Up/Down and the others still work
      if (t?.closest("video") && [" ", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "k", "m", "f"].includes(e.key)) return;
      if (document.querySelector(".compare")) {
        if (e.key !== "Escape") return;
        setCompare(false); // Esc: the comparison closes first, then the zoom, then the drawer, then the viewer
      } else if (e.key === "Escape" && zoom) setZoom(null);
      else if (e.key === "Escape" && narrow && drawer) setDrawer(false);
      else if (e.key === "Escape") onClose();
      else if (e.shiftKey && e.key === "ArrowLeft") {
        if (prevPage) onStepItem(prevPage.id); // Shift+arrows: the pages of a book, on any keyboard layout
      } else if (e.shiftKey && e.key === "ArrowRight") {
        if (nextPage) onStepItem(nextPage.id);
      } else if ((e.key === "ArrowLeft" || e.key === "PageUp") && onPrev) onPrev();
      else if ((e.key === "ArrowRight" || e.key === "PageDown") && onNext) onNext();
      else if (e.key === "[" && prevPage) onStepItem(prevPage.id);
      else if (e.key === "]" && nextPage) onStepItem(nextPage.id);
      else if (e.key === "Backspace" && canBack) onBack();
      else if (e.key === "i" || e.key === "I") togglePanel();
      else if (e.key === "z" || e.key === "Z") keyZoom.current("toggle");
      else if (e.key === "+" || e.key === "=") keyZoom.current("in");
      else if (e.key === "-" || e.key === "_") keyZoom.current("out");
      else if (e.key === "s" || e.key === "S") onSimilar(id);
      else if (e.key === "t" || e.key === "T") openAdder.current();
      else return;
      e.preventDefault();
      if (t?.closest("video")) root.current?.focus(); // keys reach the viewer again
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, onBack, onPrev, onNext, onSimilar, onStepItem, togglePanel, id, zoom, narrow, drawer, prevPage, nextPage, canBack]);

  // ---- tags: the add box, remove, restore; each change comes with Undo
  const [adding, setAdding] = useState(false);
  const [tagBusy, setTagBusy] = useState<string | null>(null); // the tag being changed
  const openAdder = useRef(() => undefined as void);
  openAdder.current = () => {
    if (narrow) setDrawer(true);
    else if (!docked) togglePanel();
    setAdding(true);
    window.setTimeout(() => document.querySelector<HTMLElement>(".detail .tag-input")?.focus(), 0);
  };
  useEffect(() => setAdding(false), [id]);
  const refetch = useCallback(() => {
    get<D>(`/api/items/${id}`).then(
      (n) => setD((cur) => (cur && cur.id === n.id ? n : cur)),
      () => undefined,
    );
  }, [id]);
  const tagChange = async (facet: string, value: string, action: TagAction): Promise<boolean> => {
    const item = id;
    setTagBusy(`${facet}\u0000${value}`);
    try {
      const r: ItemTagResult = await changeItemTag(item, facet, value, action);
      setD((cur) => (cur && cur.id === item ? { ...cur, tags: r.tags, removed_tags: r.removed_tags } : cur));
      if (r.change) onTagsChanged?.();
      if (undoToast) undoToast(r, refetch);
      else toast(r.label);
      return true;
    } catch (e) {
      if (action === "add") throw e; // the add box shows it
      toast(e instanceof ApiError ? e.message : String(e));
      return false;
    } finally {
      setTagBusy(null);
      // the button or chip that was used may be gone (a removed tag, a restored one): the focus
      // stays in the tags block, so the next key does not go to the viewer behind
      window.setTimeout(() => {
        const at = document.activeElement;
        if (at && at !== document.body && at.isConnected) return;
        const block = document.querySelector<HTMLElement>(".tags-block");
        (block?.querySelector<HTMLElement>(".tag-input, .block-head .link") || block)?.focus();
      }, 0);
    }
  };

  const keyZoom = useRef((_: "toggle" | "in" | "out") => undefined as void);
  keyZoom.current = (a) => (a === "toggle" ? toggleZoom() : zoomBy(a === "in" ? 1.25 : 0.8));

  const copy = (hex: string) => {
    copyText(hex).then((ok) => toast(ok ? `Copied ${hex}` : `Could not copy ${hex}`));
  };
  const reveal = (itemId: number) => {
    post(`/api/items/${itemId}/reveal`).then(
      () => toast("Opened in File Explorer"),
      (e: unknown) => toast(e instanceof ApiError ? e.message : "Could not open File Explorer"),
    );
  };

  // ---- what the panel says (from the item shown, or the previous one, dimmed, while the next loads)
  const p = d;
  const favorite = !!(p && (listsState.favNow[p.id] ?? p.favorite)); // a heart pressed shows at once
  const stale = !!p && p.id !== id;
  const caption = p?.texts.find((t) => t.kind === "source_caption" && t.origin === "auto")?.text ?? null;
  const title = p ? detailTitle({ ...p, caption }) : "";
  const isBook = !!p?.book;
  const file = p && !p.not_here ? p.file : null; // what can be opened: on a copy the full-size file may have stayed at home
  const work = p?.work ?? null;
  const folderTags = p?.source === "folders" ? p.tags.filter((t) => FOLDER_FACETS.has(t.facet)) : [];
  const collection = folderTags.find((t) => t.facet === "Collection")?.value;
  const folders = folderTags.filter((t) => t.facet === "Folder").map((t) => t.value);
  const workCredits = (work?.credits || []).filter((c) => c.name && !/^(n\/a|unknown|-)$/i.test(c.name.trim()));
  // Type is said by the meta line; its other values (a stage's or the user's) are listed as tags
  const metaType = p ? typeOf(p).toLowerCase() : "";
  const tagsShown =
    p?.tags.filter(
      (t) =>
        !(META_FACETS.has(t.facet) && !(t.facet === "Type" && valueLabel("Type", t.value).toLowerCase() !== metaType)) &&
        !(work && !isBook && WORK_FACETS.has(t.facet)) &&
        !(p.source === "folders" && FOLDER_FACETS.has(t.facet)),
    ) || [];
  const facets = new Map<string, { group: string; tags: D["tags"] }>();
  [...tagsShown]
    .sort((x, y) => rank(x.group) - rank(y.group) || x.facet.localeCompare(y.facet))
    .forEach((t) => {
      const f = facets.get(t.facet) || { group: t.group, tags: [] };
      if (!f.tags.some((x) => x.value === t.value)) f.tags.push(t);
      facets.set(t.facet, f);
    });
  const tagOf = (facet: string) => p?.tags.find((t) => t.facet === facet)?.value;
  // a credit that is also a tag is shown once, as the tag (it filters on click)
  const asTag = new Set(p?.tags.map((t) => `${t.facet.toLowerCase()}: ${t.value.toLowerCase()}`) || []);
  const itemCredits = p?.credits.filter((c) => !asTag.has(`${roleLabel(c.role).toLowerCase()}: ${c.name.toLowerCase()}`) && !asTag.has(`${c.role.replace(/_/g, " ")}: ${c.name.toLowerCase()}`)) || [];
  const pageText = (p?.texts.filter((t) => t.kind === "page_text" || t.kind === "ocr") || []).filter((t) => !repeats(t.text, caption) && !repeats(t.text, title));
  const longCaption = !!caption && caption.length > 90; // the title shows two lines; the whole caption below
  const tagWords = new Set(p?.tags.flatMap((t) => [t.value.toLowerCase().trim(), `${t.facet}: ${t.value}`.toLowerCase()]) || []);
  // the captioning model's description and keywords: shown apart, marked as automatic
  const vlm = p?.texts.find((t) => t.kind === "vlm_caption") ?? null;
  const vlmKeywords = (p?.texts.find((t) => t.kind === "keywords" && t.origin === "auto")?.text || "")
    .split(",")
    .map((k) => k.trim())
    .filter(Boolean);
  const description =
    p?.texts.filter(
      (t) =>
        !["title", "credits", "page_text", "ocr", "vlm_caption"].includes(t.kind) &&
        !(t.kind === "keywords" && t.origin === "auto") &&
        !(t.kind === "source_caption" && t.origin === "auto") &&
        !repeats(t.text, title) &&
        !t.text.split(/[;,]/).every((part) => !part.trim() || tagWords.has(part.toLowerCase().trim())),
    ) || [];
  const evoLabels = p ? stageLabels(p.evolution) : [];
  const size = p?.size || (p?.width && p?.height ? [p.width, p.height] : null);
  const quality = tagOf("Quality");
  const timeInTitle = p?.timestamp_s != null && title.includes(clock(p.timestamp_s));
  const pageN = book?.pages ? book.pages[0] : (p?.page_no ?? null);
  const metaWord = (facet: string, label: string, hint?: string) => {
    const v = tagOf(facet);
    return v ? (
      <button className="meta-link" onClick={() => onFilterTag(facet, v)} title={`${hint || label}. Click to show all pictures with ${facet}: ${valueLabel(facet, v)}.`}>
        {label}
      </button>
    ) : (
      <span>{label}</span>
    );
  };
  const metaParts: React.ReactNode[] = [];
  if (p) {
    metaParts.push(metaWord("Source", originOf(p)));
    metaParts.push(metaWord("Type", typeOf(p), valueHint("Type", tagOf("Type") || "")));
    if (isBook && p.file?.format) metaParts.push(metaWord("Format", p.file.format));
    if (size) metaParts.push(<span title="Size in pixels">{`${size[0]} × ${size[1]}`}</span>);
    if (quality) metaParts.push(metaWord("Quality", quality === "Low" ? "Low resolution" : `${quality} quality`, valueHint("Quality", quality)));
    if (p.timestamp_s != null && !timeInTitle) metaParts.push(<span title="Time in the film">{clock(p.timestamp_s)}</span>);
  }

  const media = shown && shown.file && !failed;
  // scales count screen pixels: on a display scaled to 150 %, one CSS pixel is 1.5 screen pixels
  const dpr = devicePx(window.devicePixelRatio);
  // the squint basis of the placeholder: the full picture fitted to the stage, from its known size
  const phBasis = stageBox && shown?.width && shown?.height ? fitBasis(shown.width, shown.height, stageBox.w, stageBox.h) : 0;
  const upscaled = !zoom && fit !== null && screenScale(fit, dpr) >= UPSCALE_NOTE && nat;

  return (
    <div
      className={"detail" + (panelOpen ? " with-panel" : " no-panel") + (narrow ? " narrow" : "") + (idle ? " idle" : "")}
      role="dialog"
      aria-modal="true"
      aria-label={title || "Picture"}
      tabIndex={-1}
      ref={root}
    >
      <div className={"detail-media value-stage" + (zoom ? " zooming" : "")} ref={stageRef} onClick={(e) => e.target === e.currentTarget && (narrow && drawer ? setDrawer(false) : onClose())}>
        <div className="stage-top">
          {canBack && (
            <button className="btn ghost small" onClick={onBack} title="Back to the picture you came from (Backspace)">
              ← Back
            </button>
          )}
          <button className="btn ghost small" onClick={onClose} title="Close and return to the pictures (Esc)">
            ✕ Close
          </button>
          {position && (
            <span className="stage-count" aria-label="Position in the list">
              {(position.at + 1).toLocaleString("en-US")} / {position.total === null ? "…" : position.total.toLocaleString("en-US")}
            </span>
          )}
          <div className="spacer" />
          <span className="key-hints muted small" aria-hidden>
            ← → browse{book ? " · Shift+← → pages" : ""} · Z zoom · V black and white · Q squint · S similar · T tag · I info · Esc close
          </span>
          <button className={"btn ghost small" + (panelOpen ? " active" : "")} aria-pressed={panelOpen} onClick={togglePanel} title={panelOpen ? "Hide the information panel: the picture gets the whole window (I)" : "Show the information panel (I)"}>
            Info
          </button>
        </div>
        {onPrev && (
          <button className="nav prev" onClick={onPrev} aria-label="Previous (Left arrow)" title="Previous (←)">
            ‹
          </button>
        )}
        {error && (
          <div className="fallback">
            <p className="muted">{error}</p>
            <button className="btn" onClick={onClose}>
              Back to the pictures
            </button>
          </div>
        )}
        {!error && !failed && !nat && (!shown || shown.kind !== "video") && (
          // the thumbnail at once, scaled to fit; the full picture fades in over it
          <img
            className="media-ph value-pic"
            src={`/api/items/${id}/thumb`}
            alt=""
            aria-hidden
            draggable={false}
            onError={(e) => (e.currentTarget.style.visibility = "hidden")}
            // the squint blur of the full picture it stands for (its size is known before it loads), so nothing jumps
            style={basisStyle(phBasis) as React.CSSProperties}
          />
        )}
        {media && shown.kind === "video" ? (
          <video key={id} src={shown.file!.url} poster={shown.thumb || undefined} controls autoPlay muted loop className="media value-pic" onError={() => filmFailed(shown.file!.url)} />
        ) : media ? (
          <div
            className={"zoom-box" + (zoom ? " zoomed" : "") + (zoom && nat && stageBox && nat.w * zoom.s <= stageBox.w + 1 && nat.h * zoom.s <= stageBox.h + 1 ? " small" : "")}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            onPointerCancel={() => (drag.current = null)}
            title={zoom ? "Drag to move · wheel to zoom · click or Z to fit" : "Click or Z: full size · wheel to zoom"}
          >
            <img
              key={id}
              ref={imgRef}
              src={shown.file!.url}
              alt={title}
              className={"media value-pic value-big" + (nat ? "" : " loading")}
              draggable={false}
              onLoad={(e) => setNat({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })}
              onError={() => setFailed(true)}
              style={
                // --pic-basis: the size the squint blur is measured on, sqrt(w*h); when zoomed the
                // blur is drawn on the picture before the scale, so it grows with it
                zoom && nat
                  ? ({ width: nat.w, height: nat.h, transform: `translate(${zoom.x}px, ${zoom.y}px) scale(${zoom.s})`, ...basisStyle(picBasis(nat.w, nat.h)) } as React.CSSProperties)
                  : nat && fit
                    ? ({ width: Math.round(nat.w * fit), height: Math.round(nat.h * fit), ...basisStyle(picBasis(nat.w * fit, nat.h * fit)) } as React.CSSProperties)
                    : undefined
              }
            />
          </div>
        ) : shown && !error ? (
          <div className="fallback">
            {shown.thumb && (
              <img
                src={shown.thumb}
                alt={title}
                className="media value-pic value-big"
                // the squint basis of the thumbnail as it is shown (it is not fitted like the full picture)
                onLoad={(e) => {
                  const r = e.currentTarget.getBoundingClientRect();
                  e.currentTarget.style.setProperty("--pic-basis", `${picBasis(r.width, r.height)}px`);
                }}
              />
            )}
            <p className="muted">
              {shown.not_here ? NOT_HERE : shown.broken && shown.file?.problem ? shown.file.problem : unplayable === id ? UNPLAYABLE : "The original file could not be loaded (missing or damaged)."}
              {shown.thumb && unplayable !== id ? " The small picture is shown instead." : ""}
            </p>
            <div className="row">
              {!shown.not_here && (
                <button className="btn" onClick={() => reveal(shown.id)}>
                  Show in Explorer
                </button>
              )}
              <button className="btn ghost" onClick={onClose}>
                Back to the pictures
              </button>
            </div>
          </div>
        ) : null}
        {!error && !shown && <span className="stage-loading muted small">Loading…</span>}
        {onNext && (
          <button className="nav next" onClick={onNext} aria-label="Next (Right arrow)" title="Next (→)">
            ›
          </button>
        )}
        <div className="stage-bar">
          <ValueControls />
          <div className="spacer" />
          {upscaled && (
            <span className="upscale-note small" title={`The picture is ${nat!.w} × ${nat!.h} pixels; it is enlarged to fill the window. 1:1 shows its own size.`}>
              Shown larger than its size (×{screenScale(fit!, dpr).toFixed(1)})
            </span>
          )}
          {shown && shown.kind !== "video" && media && nat && (
            <div className="zoom-hud" role="group" aria-label="Zoom">
              <button className="btn ghost small" onClick={() => zoomBy(0.8)} title="Zoom out (−)" aria-label="Zoom out">
                −
              </button>
              <span className="zoom-pct" aria-live="polite">
                {zoom ? `${Math.round(screenScale(zoom.s, dpr) * 100)}%` : `Fit · ${fit === null ? "…" : Math.round(screenScale(fit, dpr) * 100)}%`}
              </span>
              <button className="btn ghost small" onClick={() => zoomBy(1.25)} title="Zoom in (+)" aria-label="Zoom in">
                +
              </button>
              <button className={"btn ghost small" + (zoom && Math.abs(screenScale(zoom.s, dpr) - 1) < 0.005 ? " active" : "")} onClick={() => zoomTo(1 / dpr)} title="Full size, one picture pixel per screen pixel (Z)">
                1:1
              </button>
              <button className={"btn ghost small" + (!zoom ? " active" : "")} onClick={() => setZoom(null)} title="Fit to the window (Z, or Esc)">
                Fit
              </button>
            </div>
          )}
        </div>
      </div>

      {panelOpen && (
        <aside className={"detail-info" + (stale ? " stale" : "")} ref={infoRef} aria-label="About this picture" aria-busy={stale}>
          <div className="detail-actions">
            <button className="btn" onClick={() => onSimilar(id)} title="Pictures that look like this one (S)">
              Find similar
            </button>
            {p && p.kind !== "book" && (
              <>
                <button className={"btn ghost toggle fav-btn" + (favorite ? " on" : "")} aria-pressed={favorite} onClick={() => void listActs.act("fav", "toggle", [p.id])} title="Favourite (F)" disabled={stale}>
                  <span aria-hidden>{favorite ? "♥" : "♡"}</span> Favourite
                </button>
                <button className="btn ghost" onClick={(e) => listActs.pick([p.id], e.currentTarget.getBoundingClientRect())} title="Add to a list (L)" disabled={stale}>
                  Add to list
                </button>
              </>
            )}
            {file && (
              <button className="btn ghost" onClick={() => reveal(p!.id)} title={isBook ? "The book file in File Explorer" : "The original file in File Explorer"}>
                Show in Explorer
              </button>
            )}
            {file?.book_url && (
              <a className="btn ghost" href={file.book_url} target="_blank" rel="noreferrer" title="The PDF in a new browser tab, at this page">
                Open PDF{pageN ? ` at p. ${pageN}` : ""}
              </a>
            )}
            {file && !isBook && (
              <a className="btn ghost" href={file.url} target="_blank" rel="noreferrer" title="The original file in a new browser tab">
                Open original
              </a>
            )}
            {narrow && (
              <button className="btn ghost drawer-close" onClick={() => setDrawer(false)} title="Hide the information panel (I or Esc)" aria-label="Hide the information panel">
                ✕
              </button>
            )}
          </div>
          {!p && !error && <p className="muted small pad-y">Loading…</p>}
          {p && (
            <>
              <h2 className="detail-title" title={caption && longCaption ? caption : title}>
                {title}
              </h2>
              <p className="detail-meta small">
                {metaParts.map((x, i) => (
                  <span key={i}>
                    {i > 0 && <span className="sep"> · </span>}
                    {x}
                  </span>
                ))}
              </p>
              {p.not_here ? (
                <p className="muted small">{NOT_HERE}</p>
              ) : (
                (p.missing || p.broken) && <p className="error small">{p.missing ? "The original file is missing from the library folder." : p.file?.problem || "The original file is damaged."}</p>
              )}

              {book && (
                <section className="ctx" aria-label="In the book">
                  <div className="ctx-head">
                    {work?.cover?.thumb && (
                      <button className="ctx-cover" onClick={() => book.work_id && onOpenWork(book.work_id)} title="Browse this book" disabled={!book.work_id}>
                        <img src={work.cover.thumb} alt="" className="value-pic" />
                      </button>
                    )}
                    <div className="ctx-text">
                      <nav className="crumbs small" aria-label="Where in the book">
                        <button className="link" onClick={() => book.work_id && onOpenWork(book.work_id)} title="Browse this book: its pictures and pages in book order">
                          {book.title}
                        </button>
                        {p.section && (
                          <>
                            <span className="sep" aria-hidden>›</span>
                            {(() => {
                              const s = [...book.sections].reverse().find((x) => x.name === p.section && (pageN === null || x.page <= pageN));
                              return s && s.id !== p.id ? (
                                <button className="link" onClick={() => onOpenItem(s.id)} title={`Go to the first page of “${p.section}” (p. ${s.page})`}>
                                  {p.section}
                                </button>
                              ) : (
                                <span>{p.section}</span>
                              );
                            })()}
                          </>
                        )}
                      </nav>
                      <div className="pager">
                        <button className="btn ghost small" disabled={!prevPage} onClick={() => prevPage && onStepItem(prevPage.id)} title={prevPage ? `Page ${prevPage.n} ( [ )` : "This is the first page"}>
                          ‹
                        </button>
                        <span className="pager-at">
                          {pagesLabel(book.pages) || "Page ?"} of {book.page_total}
                        </span>
                        <button className="btn ghost small" disabled={!nextPage} onClick={() => nextPage && onStepItem(nextPage.id)} title={nextPage ? `Page ${nextPage.n} ( ] )` : "This is the last page"}>
                          ›
                        </button>
                      </div>
                      {p.kind === "page_region" && book.picture_index && book.pictures_total > 1 && (
                        <p className="muted small">
                          Picture {book.picture_index} of {book.pictures_total} on this {book.parent?.kind === "spread" ? "spread" : "page"}
                        </p>
                      )}
                    </div>
                  </div>
                  <div className="row">
                    {book.work_id && (
                      <button className="btn" onClick={() => onOpenWork(book.work_id!)} title="All its pictures and pages in book order">
                        Browse this book
                      </button>
                    )}
                    <button className="btn ghost" onClick={() => onOpenReview(book.id)} title="Check how this book was cut into pictures">
                      Check the cuts
                    </button>
                  </div>
                  {book.parent && (
                    <div className="ctx-strip">
                      <h4>From {pagesLabel(book.parent.pages).toLowerCase() || "its page"}</h4>
                      <button className="parent-page" onClick={() => onOpenItem(book.parent!.id)} title="Open the whole page here">
                        {book.parent.thumb && <img src={book.parent.thumb} alt="" className="value-pic" />}
                        {book.bbox && (
                          <span
                            className="crop-mark"
                            style={{ left: `${book.bbox[0] * 100}%`, top: `${book.bbox[1] * 100}%`, width: `${book.bbox[2] * 100}%`, height: `${book.bbox[3] * 100}%` }}
                          />
                        )}
                      </button>
                    </div>
                  )}
                  {book.spread_pages && book.spread_pages.length > 0 && (
                    <div className="ctx-strip">
                      <h4>Pages in this spread</h4>
                      <div className="also two">
                        {book.spread_pages.map((sp) => (
                          <button key={sp.id} className="also-item" onClick={() => onOpenItem(sp.id)} title={`Open page ${sp.n} on its own`}>
                            {sp.thumb && <img src={sp.thumb} alt="" loading="lazy" className="value-pic contain" />}
                            <span className="small also-where">Page {sp.n}</span>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                  {book.pictures.length > 0 && (
                    <div className="ctx-strip">
                      <h4>
                        Pictures on this {p.kind === "spread" ? "spread" : "page"} ({book.pictures_total})
                      </h4>
                      <div className="also">
                        {book.pictures.map((x, i) => (
                          <button key={x.id} className="also-item" onClick={() => onOpenItem(x.id)} title={`Open picture ${i + 1}`}>
                            {x.thumb && <img src={x.thumb} alt="" loading="lazy" className="value-pic" />}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </section>
              )}

              {work && !isBook && (
                <section className="ctx" aria-label={`The ${work.kind}`}>
                  <div className="ctx-head">
                    {work.cover?.thumb && (
                      <button className="ctx-cover wide" onClick={() => onOpenWork(work.id)} title={`Browse this ${work.kind}`}>
                        <img src={work.cover.thumb} alt="" className="value-pic" />
                      </button>
                    )}
                    <div className="ctx-text">
                      <span>
                        <button className="link ctx-title" onClick={() => onOpenWork(work.id)} title={`All pictures from this ${work.kind}, in order`}>
                          {work.title}
                        </button>
                        {work.year && (
                          <>
                            {" "}
                            <button className="meta-link small" onClick={() => tagOf("Year") && onFilterTag("Year", tagOf("Year")!)} title="Pictures from this year">
                              ({work.year})
                            </button>
                          </>
                        )}
                      </span>
                      <p className="muted small">{work.items.toLocaleString("en-US")} pictures</p>
                    </div>
                  </div>
                  {workCredits.length > 0 && (
                    <dl className="credits">
                      {workCredits.map((c, i) => (
                        <div key={i}>
                          <dt>{roleLabel(c.role)}</dt>
                          <dd>
                            {c.facet ? (
                              <button className="link" onClick={() => onFilterTag(c.facet!, c.name)} title={`Pictures with ${roleLabel(c.role).toLowerCase()} ${c.name}`}>
                                {c.name}
                              </button>
                            ) : (
                              c.name
                            )}
                          </dd>
                        </div>
                      ))}
                    </dl>
                  )}
                  <div className="row">
                    <button className="btn" onClick={() => onOpenWork(work.id)}>
                      Browse this {work.kind === "game" ? "game" : work.kind === "series" ? "series" : "film"}
                    </button>
                  </div>
                </section>
              )}

              {p.source === "folders" && (collection || folders.length > 0) && (
                <section className="ctx" aria-label="Folder">
                  <nav className="crumbs" aria-label="Folder">
                    {collection && (
                      <button className="link" onClick={() => onOpenFolder(collection)} title={`Every picture in ${collection}`}>
                        {collection}
                      </button>
                    )}
                    {folders.map((f) => (
                      <span key={f}>
                        {collection && <span className="sep" aria-hidden>›</span>}
                        <button className="link" onClick={() => onOpenFolder(f)} title={`Every picture in the ${f} folder`}>
                          {f}
                        </button>
                      </span>
                    ))}
                  </nav>
                </section>
              )}

              {p.evolution.length > 1 && (
                <section className="block">
                  <h4 title="The same design at different stages, sketch to final">Stages of this design</h4>
                  <div className="also">
                    {p.evolution.map((m, i) => (
                      <button
                        key={m.id}
                        className={"also-item" + (m.id === p.id ? " current" : "")}
                        onClick={() => m.id !== p.id && onOpenItem(m.id)}
                        title={m.id === p.id ? "This picture" : `Open the ${m.stage.toLowerCase()}`}
                        aria-current={m.id === p.id}
                      >
                        {m.thumb && <img src={m.thumb} alt="" loading="lazy" />}
                        <span className="small also-where">{evoLabels[i]}</span>
                      </button>
                    ))}
                  </div>
                  <div className="row">
                    <button className="btn ghost small" onClick={() => setCompare(true)}>
                      Compare side by side
                    </button>
                  </div>
                </section>
              )}

              {p.also_in.length > 0 && (
                <section className="block">
                  <h4 title="The same picture in other places: another source, book or page">Also in</h4>
                  <div className="also">
                    {p.also_in.map((a) => (
                      <button key={a.id} className="also-item" onClick={() => onOpenItem(a.id)} title={[a.where, a.title].filter(Boolean).join(" · ")}>
                        {a.thumb && <img src={a.thumb} alt="" loading="lazy" />}
                        <span className="small also-where">{a.where || SOURCE_LABELS[a.source] || a.source}</span>
                      </button>
                    ))}
                  </div>
                </section>
              )}

              {longCaption && (
                <section className="block">
                  <h4>Caption</h4>
                  <p className="small">{caption}</p>
                </section>
              )}

              {vlm && (
                <section className="block" aria-label="Description, added automatically">
                  <h4 title="Written by the captioning model on this computer from the picture alone. It can be wrong.">
                    Description <span className="h4-note">· added automatically, may be wrong</span>
                  </h4>
                  <p className="small">{vlm.text}</p>
                  {vlmKeywords.length > 0 && (
                    <div className="chips" aria-label="Keywords">
                      {vlmKeywords.map((k) => (
                        <span key={k} className="chip static origin-auto" title="Keyword from the description: the search box finds it">
                          {k}
                        </span>
                      ))}
                    </div>
                  )}
                </section>
              )}

              {p.palette.length > 0 && (
                <section className="block">
                  <h4 title={values.on ? "Each colour as the grey of the same lightness (L*, 0 black to 100 white), dark to light" : undefined}>{values.on ? "Palette values" : "Palette"}</h4>
                  <div className="palette">
                    {(values.on ? [...p.palette].sort((a, b) => (lstar(a.hex) ?? 0) - (lstar(b.hex) ?? 0)) : p.palette).map((s) => {
                      const L = Math.round(lstar(s.hex) ?? 0);
                      return (
                        <button key={s.hex} className="swatch" onClick={() => copy(s.hex)} title={`Copy ${s.hex} (lightness L* ${L}, ${Math.round(s.weight * 100)}% of the picture)`} style={{ flexGrow: Math.max(s.weight, 0.06) }}>
                          <span className="swatch-color" style={{ background: values.on ? greyOf(s.hex) || s.hex : s.hex }} />
                          <span className="swatch-hex">{values.on ? `L ${L}` : s.hex}</span>
                        </button>
                      );
                    })}
                  </div>
                  <p className="muted small">
                    Click a colour to copy its code ·{" "}
                    {(() => {
                      const main = [...p.palette].sort((a, b) => b.weight - a.weight)[0];
                      return (
                        <button className="link small" onClick={() => onFindColor(main.hex)} title={`Pictures whose colours are close to ${main.hex}`}>
                          Find pictures in {colorName(main.hex).toLowerCase()}
                        </button>
                      );
                    })()}
                  </p>
                </section>
              )}

              {p && p.kind !== "book" && (
                <section className="block lists-block" aria-label="In lists">
                  <div className="block-head">
                    <h4>In lists</h4>
                  </div>
                  {(favorite || !!p.in_lists?.length) ? (
                    <div className="chips">
                      {favorite && (
                        <span className="tag-chip">
                          <button className="chip" onClick={() => listActs.open("fav")} title="Open Favourites">
                            <span className="lp-heart" aria-hidden>
                              ♥
                            </span>{" "}
                            Favourites
                          </button>
                          <button className="tag-x" onClick={() => void listActs.act("fav", "remove", [p.id])} aria-label="Remove from Favourites" title="Remove from Favourites (the picture stays)" disabled={stale}>
                            ×
                          </button>
                        </span>
                      )}
                      {p.in_lists?.map((l) => {
                        const now = listsState.data?.lists.find((x) => x.id === l.id); // a rename or a new colour since
                        return (
                          <span key={l.id} className="tag-chip">
                            <button className="chip" onClick={() => listActs.open(l.id)} title={`Open ${now?.name ?? l.name}`}>
                              <span className="list-dot" style={{ background: colorOf(now?.color ?? l.color) }} aria-hidden /> {now?.name ?? l.name}
                            </button>
                            <button className="tag-x" onClick={() => void listActs.act(l.id, "remove", [p.id])} aria-label={`Remove from ${now?.name ?? l.name}`} title={`Remove from ${now?.name ?? l.name} (the picture stays)`} disabled={stale}>
                              ×
                            </button>
                          </span>
                        );
                      })}
                      <button className="link small" onClick={(e) => listActs.pick([p.id], e.currentTarget.getBoundingClientRect())} disabled={stale} title="Add to a list (L)">
                        + Add to list
                      </button>
                    </div>
                  ) : (
                    <p className="muted small">
                      Not in any list.{" "}
                      <button className="link small" onClick={(e) => listActs.pick([p.id], e.currentTarget.getBoundingClientRect())} disabled={stale} title="Add to a list (L)">
                        + Add to list
                      </button>
                    </p>
                  )}
                </section>
              )}

              {p && (
                <section className="block tags-block" aria-label="Tags" tabIndex={-1}>
                  <div className="block-head">
                    <h4>Tags</h4>
                    {!adding && (
                      <button className="link small" onClick={() => openAdder.current()} title="Add a tag to this picture (T)" disabled={stale}>
                        Add tag
                      </button>
                    )}
                  </div>
                  {adding && !stale && (
                    <TagAdder
                      onPick={({ facet, value }) => tagChange(facet, value, "add")}
                      onClose={() => {
                        setAdding(false);
                        root.current?.focus();
                      }}
                      busy={tagBusy !== null}
                      label="Tag to add to this picture"
                    />
                  )}
                  {facets.size > 0 ? (
                    <dl className="facet-rows">
                      {[...facets.entries()].map(([facet, f]) => (
                        <div key={facet}>
                          <dt>{facet}</dt>
                          <dd className="chips">
                            {f.tags.map((t: Tag) => (
                              <span key={t.value} className={"tag-chip" + (tagBusy === `${t.facet}\u0000${t.value}` ? " busy" : "")}>
                                <button
                                  className={"chip origin-" + t.origin}
                                  onClick={() => onFilterTag(t.facet, t.value)}
                                  title={`${t.facet}: ${valueLabel(t.facet, t.value)}${valueHint(t.facet, t.value) ? ` (${valueHint(t.facet, t.value)})` : ""}, ${ORIGIN[t.origin] || t.origin}. Click to show all pictures with it.`}
                                >
                                  {valueLabel(t.facet, t.value)}
                                  {t.origin === "manual" && <span className="sr-only"> (added by you)</span>}
                                </button>
                                {!t.locked && (
                                  <button
                                    className="tag-x"
                                    onClick={() => void tagChange(t.facet, t.value, "remove")}
                                    aria-label={`Remove ${valueLabel(t.facet, t.value)}`}
                                    title={`Remove ${valueLabel(t.facet, t.value)} from this picture${t.origin === "manual" ? "" : " (it stays hidden here; Undo or Restore brings it back)"}`}
                                    disabled={tagBusy !== null || stale}
                                  >
                                    ×
                                  </button>
                                )}
                              </span>
                            ))}
                          </dd>
                        </div>
                      ))}
                    </dl>
                  ) : (
                    !adding && <p className="muted small">No tags yet.</p>
                  )}
                  {(tagsShown.some((t) => t.origin === "auto") || tagsShown.some((t) => t.origin === "manual")) && (
                    <p className="muted small tag-legend">
                      {tagsShown.some((t) => t.origin === "manual") && <span className="legend-manual">Solid outline: added by you. </span>}
                      {tagsShown.some((t) => t.origin === "auto") && "Dashed: added automatically, may be wrong."}
                    </p>
                  )}
                  {!!p.removed_tags?.length && (
                    <p className="small removed-tags">
                      <span className="muted">Removed tags: </span>
                      {p.removed_tags.map((t, i) => (
                        <span key={t.facet + t.value}>
                          {i > 0 && ", "}
                          <button
                            className="link small"
                            onClick={() => void tagChange(t.facet, t.value, "restore")}
                            disabled={tagBusy !== null || stale}
                            title={`${t.facet}: ${valueLabel(t.facet, t.value)}${t.was ? `, ${t.was.split(",").map((w) => WAS[w] || w).join(" and ")}` : ""}. You removed it from this picture; click to restore it.`}
                          >
                            {valueLabel(t.facet, t.value)}
                          </button>
                        </span>
                      ))}
                    </p>
                  )}
                </section>
              )}

              {itemCredits.length > 0 && (
                <section className="block">
                  <h4>Credits</h4>
                  <dl className="credits">
                    {itemCredits.map((c, i) => (
                      <div key={i}>
                        <dt>{roleLabel(c.role)}</dt>
                        <dd>{c.name}</dd>
                      </div>
                    ))}
                  </dl>
                </section>
              )}

              {pageText.length > 0 && (
                <section className="block">
                  <h4>Text on this page</h4>
                  <div className={"page-text small" + (allText ? "" : " clamped")}>
                    {pageText.map((t, i) => (
                      <p key={i}>{t.text}</p>
                    ))}
                  </div>
                  {pageText.reduce((n, t) => n + t.text.length, 0) > 200 && (
                    <button className="link small" onClick={() => setAllText((a) => !a)}>
                      {allText ? "Show less" : "Show all"}
                    </button>
                  )}
                </section>
              )}

              {description.length > 0 && (
                <section className="block">
                  <h4>Notes from the source</h4>
                  {description.map((t, i) => (
                    <p key={i} className="small">
                      {t.text}
                    </p>
                  ))}
                </section>
              )}

              <details className="block details" key={p.id} open={(p.missing || p.broken) && !p.not_here}>
                <summary>Details</summary>
                {p.file && (
                  <dl className="credits">
                    <div>
                      <dt>{isBook ? "Book file" : "File"}</dt>
                      <dd className="file-name" title={p.file.path}>
                        {middleEllipsis(p.file.name)}{" "}
                        <button className="link small" onClick={() => copyText(p.file!.path).then((ok) => toast(ok ? "Copied the path" : "Could not copy the path"))} title={`Copy ${p.file.path}`}>
                          Copy path
                        </button>
                      </dd>
                    </div>
                    <div>
                      <dt>Format</dt>
                      <dd>
                        {p.file.format || p.file.type} · {bytes(p.file.size)}
                      </dd>
                    </div>
                    <div>
                      <dt>Added</dt>
                      <dd>{p.file.imported_at.slice(0, 10)}</dd>
                    </div>
                    {p.dpi ? (
                      <div>
                        <dt title="How finely the page was scanned or drawn, in dots per inch: below about 150 it looks soft in print">Print sharpness</dt>
                        <dd>{p.dpi} dots per inch</dd>
                      </div>
                    ) : null}
                  </dl>
                )}
                <dl className="credits">
                  <div>
                    <dt>Processing</dt>
                    <dd>
                      {Object.keys(p.stages).length
                        ? Object.keys(p.stages)
                            .map((k) => PROCESS_LABELS[k] || k)
                            .join(", ")
                        : "Not processed yet: the next update does it."}
                    </dd>
                  </div>
                </dl>
              </details>
            </>
          )}
        </aside>
      )}
      {compare && shown && (
        <div className="compare value-stage" role="dialog" aria-label="Compare stages" onClick={() => setCompare(false)}>
          <div
            className={
              // wide pictures one above the other, the others side by side
              "compare-row" +
              (shown.evolution.slice(0, 4).reduce((s, m) => s + (m.w && m.h ? m.w / m.h : 1), 0) / Math.min(4, shown.evolution.length) > 1.6 ? " stacked" : "")
            }
          >
            {shown.evolution.slice(0, 4).map((m, i) => (
              <figure key={m.id}>
                <img src={`/api/items/${m.id}/image`} alt={m.stage} className="value-pic" />
                <figcaption>{evoLabels[i]}</figcaption>
              </figure>
            ))}
          </div>
          <p className="muted small">Click or press Esc to close.</p>
        </div>
      )}
    </div>
  );
}
