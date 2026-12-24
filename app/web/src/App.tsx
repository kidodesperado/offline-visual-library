import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, Card, changeList, Closing, Counts, createList, deleteList, Detail as ItemDetail, editList, errorText, get, ListAction, ListKey, ListPatch, ListResult, NO_ANSWER, orderLists, postFile, Progress, TagAction, TagResult, undoLists, undoTags, WorkHead } from "./api";
import { arrived, batchDate, resultLine, thingCount } from "./adding";
import { AddPanel } from "./components/AddPanel";
import { AddButton, AddLine, AddNews, CopyLine } from "./components/AddStatus";
import { Bars, CloseDialog, CopyBadge } from "./components/Bars";
import { ColorPopover } from "./components/ColorPopover";
import { Detail, forgetAhead } from "./components/Detail";
import { DrivePage } from "./components/DrivePage";
import { DropOverlay } from "./components/DropOverlay";
import { Grid } from "./components/Grid";
import { GuidePage, TourLine } from "./components/GuidePage";
import { ListHeader } from "./components/ListHeader";
import { ListPicker } from "./components/ListPicker";
import { ListsPage } from "./components/ListsPage";
import { LookEntry, QuickLook } from "./components/QuickLook";
import { Shelf } from "./components/Shelf";
import { Sidebar } from "./components/Sidebar";
import { ReviewPage } from "./components/ReviewPage";
import { Shortcuts } from "./components/Shortcuts";
import { StatsPage } from "./components/StatsPage";
import { BulkTags } from "./components/TagEditor";
import { SquintControls, SquintLevel, ValueFilters } from "./components/ValueControls";
import { WorkHeader } from "./components/WorkHeader";
import { copies } from "./copies";
import { hidesLow, setHideLow } from "./facets";
import { opensItself, StepId, tour } from "./guide";
import { clock, colorName, KIND_LABELS, KIND_NAMES, kindMode, SOURCE_LABELS, tagChip, whereOf } from "./labels";
import { library, useLibrary } from "./library";
import { findList, lastList, ListsActions, ListsCtx, listsStore, useLists } from "./lists";
import { prefs } from "./prefs";
import { apiParams, EMPTY, folderHref, href, LIST_RE, listHref, navigate, parse, Query, Route, Shelf as ShelfName, toggle, userFilterCount, useRoute, workHref } from "./route";
import { selection, useSelection } from "./selection";
import { adds, goings, useAddsPart, waiting } from "./uploads";
import { useItems } from "./useItems";
import { runValueAction, squintView, useSquint, useValueView, valueView } from "./valueView";
import { appKey, fullUrl, isTextEntry, listKey, readRecent, remember, SIZE_MIN, SIZE_STEP, sizeMax, SQUINT_LEVELS, valueKey, writeRecent } from "./view";

const SORTS: { value: string; label: string; needs?: "q" | "color" }[] = [
  { value: "new", label: "Newest first" },
  { value: "old", label: "Oldest first" },
  { value: "title", label: "Title A–Z" },
  { value: "random", label: "Random" },
  { value: "relevance", label: "Best match", needs: "q" }, // words, or find similar
  { value: "color", label: "Closest colour", needs: "color" },
];

// the top bar's tabs: the whole library, then the catalogue's shelves, then the user's lists
const TABS: { key: "grid" | ShelfName | "lists"; label: string; to: string }[] = [
  { key: "grid", label: "All pictures", to: "/" },
  { key: "books", label: "Books", to: "/books" },
  { key: "films", label: "Films", to: "/films" },
  { key: "games", label: "Games", to: "/games" },
  { key: "folders", label: "Folders", to: "/folders" },
  { key: "lists", label: "Lists", to: "/lists" },
];
const WORK_ORDER: Record<string, string> = { page: "Book order", time: "Time order", category: "By screen category", new: "Newest first" };
const HIDDEN: Record<string, string> = { split: "cut into pictures", spread: "in a spread", text_page: "text page", empty_page: "empty page" };

/** The status bar's facts about the library: "75,186 pictures · 138 books · 59 films · 20 games". */
function libraryLine(h: Counts): string {
  const w = h.works || {};
  const n = (x: number | undefined, one: string, many: string) => (x ? `${x.toLocaleString("en-US")} ${x === 1 ? one : many}` : "");
  return [n(h.pictures ?? h.items, "picture", "pictures"), n(w.book, "book", "books"), n(w.film, "film", "films"), n(w.series, "series", "series"), n(w.game, "game", "games")].filter(Boolean).join(" · ");
}

// view settings with the value they have when nobody has chosen one
const THEME = "dark";
const SIZE = 240;

/** Remembers a setting. The value it has anyway is no choice: it must not win over what the library remembers. */
function save(key: string, value: string | number, usual: string | number): void {
  if (prefs.getItem("vl." + key) === null && value === usual) return;
  prefs.setItem("vl." + key, String(value));
}

function stored<T extends string | number>(key: string, usual: T): T {
  const v = prefs.getItem("vl." + key);
  if (v === null) return usual;
  return (typeof usual === "number" ? Number(v) || usual : v) as T;
}

type ToastAction = { label: string; run: () => void; at?: string }; // at: the address it belongs to

export function App() {
  const route = useRoute();
  // a viewer opened from a work or folder page keeps that page behind it (its address is in the history entry)
  const ctx = route.page === "item" ? ((window.history.state as { ctx?: string } | null)?.ctx ?? null) : null;
  const view: Route = useMemo(() => (ctx ? parse(ctx) : route), [ctx, route]);
  const workId = view.page === "work" ? view.itemId : null;
  const folderName = view.page === "folder" ? view.folder : null;
  // a list's page: /list/<id>, Favourites /list/fav
  const onListPage = view.page === "list";
  const listParam = onListPage ? view.query.list : "";
  const favPage = listParam === "fav";
  const listsSt = useLists();
  const listInfo = onListPage && !favPage ? findList(listsSt, Number(listParam)) : null;
  const listMissing = onListPage && (!LIST_RE.test(listParam) || (!favPage && !!listsSt.data && !listInfo));
  const [head, setHead] = useState<{ key: string; data: WorkHead | null; error: string | null } | null>(null);
  const headKey = workId !== null ? `w:${workId}` : folderName !== null ? `f:${folderName}` : "";
  const [refresh, setRefresh] = useState(0); // moves on when files came in: counts, shelves and headers are read again
  const headRead = useRef(""); // which header was read, and when
  useEffect(() => {
    const want = `${headKey} ${refresh}`;
    if (!headKey || headRead.current === want) return;
    const c = new AbortController();
    const url = workId !== null ? `/api/works/${workId}` : `/api/folders/${encodeURIComponent(folderName!)}`;
    get<WorkHead>(url, c.signal).then(
      (d) => {
        headRead.current = want;
        setHead({ key: headKey, data: d, error: null });
      },
      (e: unknown) => {
        if ((e as Error).name !== "AbortError") setHead((h) => (h?.key === headKey && h.data ? h : { key: headKey, data: null, error: e instanceof ApiError ? e.message : String(e) }));
      },
    );
    return () => c.abort();
  }, [headKey, refresh]); // eslint-disable-line react-hooks/exhaustive-deps
  const work = headKey && head?.key === headKey ? head : null; // this page's header, once loaded
  const placeOf = view.page === "folder" && work?.data?.facet === "Collection" ? work.data.name || work.data.title : null; // only a top folder is a place for files
  useEffect(() => adds.setPlace(placeOf), [placeOf]);
  const baseTag = folderName !== null ? work?.data?.tag || "" : "";
  const onWorkPage = view.page === "work" || view.page === "folder";
  const defaultSort = view.page === "work" ? "work" : onListPage ? "list" : "new";
  // the filters of the list: the page's own (its work or folder) plus the user's
  const query: Query = useMemo(() => {
    if (route.page === "item") return route.query;
    if (view.page === "work") return { ...view.query, work: view.itemId };
    if (view.page === "folder") return baseTag && !view.query.tag.includes(baseTag) ? { ...view.query, tag: [...view.query.tag, baseTag] } : view.query;
    return view.query;
  }, [route, view, baseTag]);
  const showsGrid = !["stats", "review", "shelf", "lists", "drive", "guide"].includes(view.page) && !(view.page === "folder" && !baseTag) && !(view.page === "work" && !!work?.error) && !listMissing;
  const [theme, setTheme] = useState<string>(() => stored("theme", THEME));
  const [size, setSize] = useState<number>(() => stored("size", SIZE));
  const [panel, setPanel] = useState(false);
  const [progress, setProgress] = useState<Progress | null>(null);
  const { health, back } = useLibrary(); // which library this is; back: it was away and answers again
  const [toastMsg, setToastMsg] = useState<{ m: string; action?: ToastAction } | null>(null);
  const [focus, setFocus] = useState<number | null>(null);
  const [counts, setCounts] = useState<Counts | null | undefined>(); // some seconds from a cold stick: health does not wait for them; null: not known
  const readCounts = useCallback(() => void get<Counts>("/api/counts").then(setCounts, () => setCounts((c) => c ?? null)), []);
  const sel = useSelection();
  const items = useItems(query, showsGrid);
  const values = useValueView();
  const squint = useSquint();
  const [look, setLook] = useState<number | null>(null); // quick look: the index shown over the grid
  const [lookSel, setLookSel] = useState(false); // quick look over the selected pictures only
  const searchRef = useRef<HTMLInputElement>(null);
  // The sidebar can be hidden (\), the key list (?), recent searches, grid size keys
  const [sideOpen, setSideOpen] = useState<boolean>(() => stored<string>("sidebar", "1") !== "0");
  useEffect(() => save("sidebar", sideOpen ? "1" : "0", "1"), [sideOpen]);
  const [keysOpen, setKeysOpen] = useState(false);
  const [bulk, setBulk] = useState<TagAction | null>(null); // the tag dialog of the selection
  const [recent, setRecent] = useState<string[]>(() => readRecent(prefs));
  const [recentOpen, setRecentOpen] = useState(false);
  const addRecent = useCallback((q: string) => {
    if (q.trim().length < 2) return;
    setRecent((r) => {
      const n = remember(r, q);
      writeRecent(prefs, n);
      return n;
    });
  }, []);
  // Enter or ArrowDown in the search box: the first result takes the focus once the new results
  // are in (0: nothing pending, 1: waiting for them to start loading, 2: loading)
  const toGrid = useRef(0);
  // columns never wider than the thumbnails fill: they are thumb_size px wide (library.toml)
  const maxSize = sizeMax(health?.thumb_size ?? 400, window.devicePixelRatio || 1);
  const gridSize = Math.max(SIZE_MIN, Math.min(size, maxSize));

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    save("theme", theme, THEME);
  }, [theme]);
  useEffect(() => save("size", size, SIZE), [size]);
  // the library's own settings came (from another PC, say): they win over this browser's
  useEffect(
    () =>
      prefs.subscribe(() => {
        setTheme(stored("theme", THEME));
        setSize(stored("size", SIZE));
        setSideOpen(stored<string>("sidebar", "1") !== "0");
        setRecent(readRecent(prefs));
      }),
    [],
  );
  useEffect(() => {
    void library.read();
    readCounts();
    library.setMayReload(() => !adds.get().jobs.length); // the files on their way are only in this page's memory
    const t = window.setTimeout(() => {
      void copies.refresh(); // a copy to a drive may be running since before this page was opened
      copies.lookForChanges(true);
    }, 1500);
    return () => window.clearTimeout(t);
  }, [readCounts]);
  // Getting started opens by itself when the app is opened at its start page and nothing is in the library
  const openedAt = useRef(window.location.pathname + window.location.search);
  useEffect(() => {
    if (counts === undefined) return;
    if (opensItself(openedAt.current, counts?.items) && window.location.pathname + window.location.search === "/") navigate("/guide", true);
    openedAt.current = ""; // once: "All pictures" leads to the empty grid
  }, [counts]);
  // "Copy on E:" in the window's title: a copy must not be taken for the main library
  const mark = health?.copy?.label.split(" · ")[0];
  useEffect(() => {
    document.title = "Visual Library" + (mark ? ` · ${mark}` : "");
  }, [mark]);

  const toast = useCallback((m: string, action?: ToastAction) => {
    if (library.get().link !== "ok") return; // a layer covers the page
    // no answer: when the library is gone that layer tells it; after a mere hiccup the message is worth it
    if (m.includes(NO_ANSWER)) return void library.here().then((ok) => ok && toast("That did not work. Try it again."));
    const t = { m, action };
    setToastMsg(t);
    window.setTimeout(() => setToastMsg((cur) => (cur === t ? null : cur)), Math.max(action ? 6000 : 2200, 60 * m.length)); // time to read it
  }, []);
  // a toast whose button belongs to one address goes away when the user moves elsewhere
  useEffect(() => {
    const here = window.location.pathname + window.location.search;
    setToastMsg((cur) => (cur?.action?.at && cur.action.at !== here ? null : cur));
  }, [route]);

  // progress: often while something runs or the panel is open, rarely otherwise
  // descriptions (opt-in, they may wait for days) are not "processing": they show in the Add panel
  // steps that only wait (the disk was full, say) are not either: no process works on them until Update is pressed
  const running = !!progress?.update.running || (!!progress?.runner && Object.values(progress.queue).some((q) => !q.optional && q.queued + q.running > 0));
  const updating = running && !(progress?.update.running && progress.update.what === "add"); // an add has its own words
  const wasRunning = useRef(false);
  const adding = useAddsPart((s) => goings(s).length > 0); // files are copied, or the library sorts them in
  const askProgress = useRef(() => undefined as void);
  useEffect(() => {
    let stop = false;
    const tick = () =>
      void get<Progress>("/api/progress").then(
        (p) => {
          if (stop) return;
          adds.progress(p);
          setProgress(p);
        },
        () => undefined,
      );
    askProgress.current = tick;
    tick();
    const t = window.setInterval(tick, running || panel || adding ? 1500 : 15000);
    return () => {
      stop = true;
      window.clearInterval(t);
    };
  }, [running, panel, adding]);
  const [fresh, setFresh] = useState(false);
  const [top, setTop] = useState(0); // bumped to send the grid back to the top // processing finished: new items can be shown
  useEffect(() => {
    if (wasRunning.current && !running) {
      setRefresh((r) => r + 1); // facet counts, shelves, the page's header
      void library.read();
      readCounts();
      // the grid is not reset under the user: a button shows the new items, when this list has any
      if (showsGrid && !query.batch) void items.changed().then((yes) => yes && setFresh(true));
      const u = progress?.update;
      if (u?.what === "add") return void (wasRunning.current = running); // its own message says what came in
      const imp = (u?.import || {}) as { failed?: unknown[]; not_taken_total?: number };
      const ing = (u?.ingest || {}) as { failed?: number };
      const problems = !!u?.error || (imp.failed?.length ?? 0) > 0 || (imp.not_taken_total ?? 0) > 0 || (ing.failed ?? 0) > 0;
      toast(!problems ? "Processing finished" : panel ? "The update finished with problems" : "The update finished with problems: open Add for details");
    }
    wasRunning.current = running;
  }, [running]); // eslint-disable-line react-hooks/exhaustive-deps

  // the library was away and is back: what the page shows is read again, the user stays where they were
  const reread = useRef(() => undefined as void);
  reread.current = () => {
    if (showsGrid) items.refresh();
    setRefresh((n) => n + 1);
    listsStore.changed();
    askProgress.current();
    readCounts();
  };
  useEffect(() => {
    if (!back) return;
    setToastMsg(null);
    reread.current();
  }, [back]);
  // a copy to a drive or a bring-back that was seen running has ended
  const pageNow = useRef(view.page);
  pageNow.current = view.page;
  useEffect(
    () =>
      copies.listen((j) => {
        if (j.kind === "bring_back" && j.state === "done") reread.current(); // lists, hearts, tags and new files
        if (j.state === "done") {
          void library.read();
          readCounts();
        }
        if (pageNow.current !== "drive" && !copies.get().fromLine) toast(j.error || j.text, { label: "Open", run: () => navigate("/drive") });
      }),
    [toast, readCounts],
  );
  // Tools > Close the library: what still runs is told first
  const [closing, setClosing] = useState<Closing["running"] | null>(null);
  const closeNow = useCallback(() => {
    setClosing(null);
    library.close().catch((e: unknown) => toast(errorText(e)));
  }, [toast]);
  const closeLibrary = useCallback(() => {
    setTools(false);
    library.closing().then(
      (c) => (c.running.length ? setClosing(c.running) : closeNow()),
      (e: unknown) => toast(errorText(e)),
    );
  }, [closeNow, toast]);

  // ---- adding files: the panel, and what is told while it is closed
  const openPanel = useCallback(() => {
    setLook(null); // quick look would keep the keyboard
    setMenu(null);
    setTools(false);
    setPanel(true);
  }, []);
  const closePanel = useCallback(() => {
    setPanel(false);
    const files = waiting(adds.get().choice); // the window said "Add to the library", so the user may believe they are in
    if (files) toast(`Not added yet: ${files} ${files.startsWith("1 ") && !files.includes(" and ") ? "waits" : "wait"} in Add`, { label: "Open", run: openPanel });
  }, [toast, openPanel]);
  const showAdded = useCallback((batch: string) => {
    closePanel();
    toGrid.current = 1; // the first of them takes the focus
    navigate(href("grid", { ...EMPTY, batch }));
  }, [closePanel]);
  // Getting started: "Show me" opens the place, and the first picture there takes the focus
  const showStep = useCallback((id: StepId, to: string) => {
    tour.set(id);
    if (/^\/(\?|$)/.test(to)) toGrid.current = 1;
    if (id === "filters") setSideOpen(true);
    navigate(to);
  }, []);
  const openGuide = useCallback(() => {
    setPanel(false);
    navigate("/guide");
  }, []);
  const panelNow = useRef(panel);
  panelNow.current = panel;
  useEffect(() => {
    void adds.refresh();
    return adds.listen((e) => {
      if (panelNow.current) return; // the panel itself shows it
      if (e.type === "stopped") toast(`Adding stopped. ${e.error}`, { label: "Open", run: openPanel });
      else if (e.type === "cut") toast(e.batch.result?.error || `An add was cut off: ${arrived(e.batch).text.replace(/^[A-Z]/, (x) => x.toLowerCase())}`, { label: "Open", run: openPanel });
      else if (e.batch.result) {
        const id = e.batch.id;
        toast(resultLine(e.batch.result), thingCount(e.batch.result.added) ? { label: "Show them", run: () => showAdded(id) } : { label: "Open", run: openPanel });
      }
    });
  }, [toast, openPanel, showAdded]);

  // a change of filters stays on the page: a work's or folder's page keeps its work or folder
  const setQuery = useCallback(
    (q: Query, replace = false) => {
      setFocus(null);
      if (view.page === "work" && view.itemId !== null && q.work === view.itemId) navigate(workHref(view.itemId, q), replace);
      else if (view.page === "work" && q.work !== null) navigate(workHref(q.work, { ...q, sort: "work", pages: false }));
      else if (view.page === "folder" && view.folder !== null && baseTag && q.tag.includes(baseTag)) navigate(folderHref(view.folder, q, baseTag), replace);
      else if (view.page === "list" && q.list && q.list === view.query.list) navigate(listHref(q.list, q), replace);
      else navigate(href("grid", { ...q, list: "", pages: false, sort: q.sort === "work" || q.sort === "list" ? "new" : q.sort }), replace);
    },
    [view, baseTag],
  );

  // the meaning search came up for these words: the facet counts include its pictures now
  const lastSemantic = useRef("");
  useEffect(() => {
    if (lastSemantic.current === "loading" && items.semantic === "on") setRefresh((n) => n + 1);
    lastSemantic.current = items.semantic;
  }, [items.semantic]);

  // the search box writes to the address after a short pause
  const [text, setText] = useState(query.q);
  // only when the address really says something else (a trailing space typed is kept)
  useEffect(() => setText((t) => (t.trim() === query.q ? t : query.q)), [query.q]);
  // another page (a tab, a work): words typed and not yet sent belong to the page they were typed on
  const pageKey = `${view.page === "item" ? "grid" : view.page}:${view.itemId ?? ""}:${view.shelf ?? ""}:${view.folder ?? ""}`;
  useEffect(() => setText(query.q), [pageKey]); // eslint-disable-line react-hooks/exhaustive-deps
  // a search switches the sort to best match only from the page's default order, and back when
  // its words are removed; any other order the user chose stays
  const applyText = useCallback(
    (t: string) => {
      const q = { ...query, q: t };
      if (!t.trim() && !q.like && q.sort === "relevance") q.sort = defaultSort;
      if (t.trim() && query.q === "" && q.sort === defaultSort) q.sort = "relevance";
      setQuery(q, true);
    },
    [query, defaultSort, setQuery],
  );
  useEffect(() => {
    if (!showsGrid || text.trim() === query.q) return; // no search box on this page
    const t = window.setTimeout(() => applyText(text), 200);
    return () => window.clearTimeout(t);
  }, [text, query, applyText, showsGrid]);
  const focusGrid = () => {
    setFocus(0);
    document.getElementById("grid")?.focus();
  };
  // the results of the words just sent are in: the first one takes the focus
  useEffect(() => {
    if (toGrid.current === 1 && items.loading) toGrid.current = 2;
    if (toGrid.current !== 2 || items.loading || items.total === null) return;
    toGrid.current = 0;
    if (items.items.length) focusGrid();
  }, [items.loading, items.total, items.items, query.q]); // eslint-disable-line react-hooks/exhaustive-deps

  // keyboard: V black and white and Q squint (Shift+Q strength) anywhere; in the viewer also G (grey surround) and N (three values)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.repeat) return;
      const typing = isTextEntry(e.target as Element | null) || !!document.querySelector(".review-editor, .tag-dialog");
      const a = valueKey(e.key, { ctrl: e.ctrlKey, shift: e.shiftKey, alt: e.altKey, meta: e.metaKey }, { typing, viewer: !!document.querySelector(".detail") });
      if (!runValueAction(a)) return;
      e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // keyboard: \ hides the filters, - and = change the picture size, ? lists every key
  const gridKeys = showsGrid && route.page !== "item" && look === null && !panel && !keysOpen && !bulk;
  const gridKeysRef = useRef(gridKeys);
  gridKeysRef.current = gridKeys;
  const maxRef = useRef(maxSize);
  maxRef.current = maxSize;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      const typing = isTextEntry(e.target as Element | null) || !!document.querySelector(".review-editor, .keys, .tag-dialog");
      const altGr = e.getModifierState?.("AltGraph"); // a \ typed with AltGr (many European keyboards)
      const m = { ctrl: e.ctrlKey && !altGr, shift: e.shiftKey, alt: e.altKey && !altGr, meta: e.metaKey, repeat: e.repeat };
      const a = appKey(e.key, m, { typing, grid: gridKeysRef.current, shelf: !!(e.target as Element | null)?.closest?.(".shelf") });
      if (a === "keys") setKeysOpen(true);
      else if (a === "add") openPanel();
      else if (a === "sidebar") setSideOpen((o) => !o);
      else if (a === "smaller") setSize((v) => Math.max(SIZE_MIN, Math.min(v, maxRef.current) - SIZE_STEP));
      else if (a === "larger") setSize((v) => Math.min(maxRef.current, v + SIZE_STEP));
      else return;
      e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [openPanel]);

  // keyboard: F favourite, L the list picker, Shift+L the last list, Delete out of the
  // list shown; on the selection, else the focused tile, or the picture in Quick look or the viewer
  const keyState = useRef({ look, lookIds: [] as number[], page: route.page, itemId: route.itemId, cards: items.items, focus, sel, grid: showsGrid, list: query.list });
  const actRef = useRef<ListsActions | null>(null); // set below, once the actions exist
  const toastRef = useRef(toast);
  toastRef.current = toast;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      const t = e.target as HTMLElement | null;
      const k = keyState.current;
      const typing = isTextEntry(t) || !!document.querySelector(".review-editor, .keys, .tag-dialog, .list-picker, .list-menu, .panel");
      const a = listKey(e.key, { ctrl: e.ctrlKey, shift: e.shiftKey, alt: e.altKey, meta: e.metaKey, repeat: e.repeat }, { typing, shelf: !(k.grid || k.page === "item"), onList: !!k.list });
      if (!a) return;
      if (a === "fav" && t?.closest("video")) return; // a focused video keeps its own f
      e.preventDefault();
      const ids =
        k.look !== null && k.lookIds[k.look] !== undefined
          ? [k.lookIds[k.look]]
          : k.page === "item" && k.itemId !== null
            ? [k.itemId]
            : k.sel.size
              ? [...k.sel]
              : k.focus !== null && k.cards[k.focus]
                ? [k.cards[k.focus].id]
                : [];
      if (!ids.length) return toastRef.current("Select pictures, or move to one with the arrow keys, first.");
      const tile = k.look === null && k.page !== "item" ? document.querySelector(".tile.focused")?.getBoundingClientRect() : undefined;
      const anchor = tile && tile.bottom > 0 && tile.top < window.innerHeight ? tile : null; // scrolled away: no anchor
      const acts = actRef.current;
      if (!acts) return;
      if (a === "fav") void acts.act("fav", "toggle", ids);
      else if (a === "pick") acts.pick(ids, anchor);
      else if (a === "last") {
        const l = lastList(listsStore.get());
        if (l) void acts.act(l.id, "toggle", ids);
        else acts.pick(ids, anchor); // no list used yet: the picker
      } else if (a === "remove" && k.list) void acts.act(k.list === "fav" ? "fav" : Number(k.list), "remove", ids);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // keyboard: "/" focuses the search box anywhere (on a shelf: its find box)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "/" && !(e.target as HTMLElement)?.closest("input, textarea, select") && !document.querySelector(".review-editor, .tag-dialog")) {
        const box = searchRef.current || document.querySelector<HTMLInputElement>(".shelf-find");
        if (!box) return;
        e.preventDefault();
        box.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const indexOf = useMemo(() => {
    const m = new Map<number, number>();
    items.items.forEach((c, i) => m.set(c.id, i));
    return m;
  }, [items.items]);

  // the page behind a viewer opened from a work or folder page
  const ctxPath = onWorkPage || onListPage ? (ctx ?? window.location.pathname + window.location.search) : null;
  const openIndex = useCallback(
    (i: number) => navigate(href("item", query, items.items[i].id), false, { fromGrid: true, ctx: ctxPath }),
    [query, items.items, ctxPath],
  );
  const hrefFor = useCallback((c: Card) => href("item", query, c.id), [query]);
  // closing a viewer opened from the grid is Back (no new history entry); a bookmarked one goes to
  // the page it came from: its work's page when it lists a work's pictures, else the grid
  const closeDetail = useCallback(() => {
    const st = window.history.state as { fromGrid?: boolean; depth?: number } | null;
    // opened from the grid, perhaps followed by jumps to related pictures: back past all of them
    if (st?.fromGrid) window.history.go(-((st.depth ?? 0) + 1));
    else if (ctx) navigate(ctx, true);
    else if (query.list) navigate(listHref(query.list, query), true);
    else if (query.work !== null) navigate(workHref(query.work, query), true);
    else navigate(href("grid", { ...query, pages: false, sort: query.sort === "work" || query.sort === "list" ? "new" : query.sort }), true);
  }, [query, ctx]);

  const queryKey = JSON.stringify(query);
  useEffect(() => {
    setFocus(null); // another query (also by Back/Forward): the old position means nothing
    setLook(null);
  }, [queryKey]);
  useEffect(() => setFresh(false), [queryKey, showsGrid]); // the grid is read anew
  useEffect(() => setLook(null), [route.page]);
  // the cards quick look goes through: all of them, or the selected ones (in grid order)
  const lookCards = useMemo(() => (look === null ? [] : lookSel ? items.items.filter((c) => sel.has(c.id)) : items.items), [items.items, look !== null, lookSel]); // eslint-disable-line react-hooks/exhaustive-deps
  const lookEntries: LookEntry[] = useMemo(
    () => lookCards.map((c) => ({ id: c.id, kind: c.kind, title: c.title, thumb: c.thumb, w: c.w, h: c.h, where: whereOf(c), full: c.broken || c.missing ? null : fullUrl(c.id, c.kind), fav: !!c.fav })),
    [lookCards],
  );
  keyState.current = { look, lookIds: lookEntries.map((e) => e.id), page: route.page, itemId: route.itemId, cards: items.items, focus, sel, grid: showsGrid, list: query.list };
  useEffect(() => {
    if (look !== null && lookEntries.length && !lookEntries[look]) setLook(lookEntries.length - 1); // the last one left the list
    else if (look !== null && !lookEntries.length && items.total === 0) setLook(null); // nothing left to look at
  }, [look, lookEntries, items.total]);
  const gridIndex = useCallback((i: number) => (lookSel ? (indexOf.get(lookCards[i]?.id) ?? 0) : i), [lookSel, lookCards, indexOf]);
  const lookTo = useCallback(
    (i: number) => {
      setLook(i);
      setFocus(gridIndex(i)); // the grid's focus follows: closing leaves the last picture seen focused
    },
    [gridIndex],
  );
  const startLook = useCallback((i: number) => {
    setLookSel(false);
    setLook(i);
    setFocus(i);
  }, []);
  const closeLook = useCallback(() => setLook(null), []);
  const openFromLook = useCallback(
    (i: number) => {
      setLook(null);
      openIndex(gridIndex(i));
    },
    [openIndex, gridIndex],
  );
  const at = route.itemId !== null ? indexOf.get(route.itemId) : undefined;
  useEffect(() => {
    if (at !== undefined) setFocus(at);
  }, [at]);
  const keep = () => window.history.state;
  // a jump from the viewer to a related picture (Also in, Stages, a page, a spread's page) is a
  // new history entry, so Back returns to the picture it came from; the arrows replace it
  const depth = route.page === "item" ? ((window.history.state as { depth?: number } | null)?.depth ?? 0) : 0;
  const openRelated = useCallback(
    (id: number) => {
      const st = (window.history.state as Record<string, unknown> | null) || {};
      navigate(href("item", query, id), false, { ...st, depth: ((st.depth as number) || 0) + 1 });
    },
    [query],
  );
  // a tag in the viewer: the pictures with it, and a way back to the picture
  const filterFromDetail = useCallback(
    (facet: string, value: string) => {
      const t = `${facet}:${value}`;
      const here = () => window.location.pathname + window.location.search;
      const from = here(); // the picture
      const fromState = window.history.state;
      setQuery({ ...query, tag: query.tag.includes(t) ? query.tag : [...query.tag, t] });
      const at = here(); // the filtered pictures: the toast lives only here (cleared on any other address)
      toast(`Showing pictures with ${tagChip(facet, value)}`, {
        label: "Back to the picture",
        at,
        run: () => (here() === at ? window.history.back() : navigate(from, false, fromState)),
      });
    },
    [query, setQuery, toast],
  );
  const prev = at !== undefined && at > 0 ? () => navigate(href("item", query, items.items[at - 1].id), true, keep()) : null;
  const next =
    at !== undefined && at < items.items.length - 1
      ? () => {
          if (at > items.items.length - 20) items.loadMore();
          navigate(href("item", query, items.items[at + 1].id), true, keep());
        }
      : null;

  // find similar: to an item (right-click, the viewer's button, S) or to a picture
  // dropped on the window or pasted (Ctrl+V); a new search, so Back returns to the old one
  const findSimilar = useCallback((like: string) => navigate(href("grid", { ...EMPTY, like, sort: "relevance" })), []);
  const [menu, setMenu] = useState<{ id: number; x: number; y: number } | null>(null);
  const [tools, setTools] = useState(false);
  useEffect(() => {
    if (!tools) return;
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent && e.key !== "Escape") return;
      if (e instanceof PointerEvent && (e.target as HTMLElement)?.closest(".tools")) return;
      setTools(false);
    };
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", close);
    return () => {
      window.removeEventListener("pointerdown", close);
      window.removeEventListener("keydown", close);
    };
  }, [tools]);
  useEffect(() => setTools(false), [route.page]);
  const [reading, setReading] = useState(false);
  const busyReading = useRef(false); // one picture at a time
  const readPicture = useCallback(
    (file: File) => {
      if (!file.type.startsWith("image/")) {
        toast("Drop or paste a picture file (JPEG, PNG, WebP…)");
        return;
      }
      if (busyReading.current) {
        toast("Still reading the previous picture…");
        return;
      }
      busyReading.current = true;
      setReading(true);
      const at = window.location.pathname + window.location.search; // the user may move on meanwhile
      postFile<{ like: string }>("/api/search/image", file)
        .then((r) => {
          adds.keepOutside(r.like, file); // its chip offers to add it
          if (window.location.pathname + window.location.search === at) findSimilar(r.like);
        })
        .catch((e: unknown) => toast(errorText(e), errorText(e).includes("page Getting started") ? { label: "Open it", run: () => navigate("/guide") } : undefined))
        .finally(() => {
          busyReading.current = false;
          setReading(false);
        });
    },
    [findSimilar, toast],
  );
  const addDropped = useCallback(
    (dt: DataTransfer, pasted = false) => {
      adds.drop(dt, pasted); // now: the browser empties it after the event
      openPanel();
    },
    [openPanel],
  );
  const linkDropped = useCallback(() => toast("That is a link, not a picture. Save the picture first (right-click it, Save image as), then drop the file here."), [toast]);
  const outside = useAddsPart((st) => st.outside.get(query.like)); // the picture searched for, while this page still has it
  useEffect(() => setMenu(null), [route.page, queryKey]); // another list: the menu's item is gone
  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    const key = (e: KeyboardEvent) => e.key === "Escape" && close();
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", key);
    window.addEventListener("wheel", close, { passive: true });
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("pointerdown", close);
      window.removeEventListener("keydown", key);
      window.removeEventListener("wheel", close);
      window.removeEventListener("resize", close);
    };
  }, [menu]);
  // the work filter's chip says which work it is: "Book: <title>", "Film: <title> (year)"
  const [chipWork, setChipWork] = useState<{ id: number; data: WorkHead | null } | null>(null);
  useEffect(() => {
    const id = query.work;
    if (id === null || view.page === "work" || chipWork?.id === id) return;
    get<WorkHead>(`/api/works/${id}`).then(
      (d) => setChipWork({ id, data: d }),
      () => setChipWork({ id, data: null }),
    );
  }, [query.work, view.page, chipWork]);

  // the chip shows what the search is like: the item's title, or the dropped picture
  const [likeTitle, setLikeTitle] = useState<{ like: string; title: string } | null>(null);
  useEffect(() => {
    if (!query.like || query.like.startsWith("img-") || likeTitle?.like === query.like) return;
    const like = query.like;
    get<ItemDetail>(`/api/items/${like}`).then(
      (d) => setLikeTitle({ like, title: d.title || "Untitled" }),
      () => setLikeTitle({ like, title: "#" + like }),
    );
  }, [query.like, likeTitle]);

  const chips: { label: string; remove: () => void; swatch?: string; img?: string; title?: string; words?: boolean; without?: string; add?: () => void }[] = [];
  const unknownWork = query.work !== null && view.page !== "work" && chipWork?.id === query.work && !chipWork.data;
  if (query.like) {
    const pic = query.like.startsWith("img-");
    chips.push({
      label: pic ? "Similar to your picture" : `Similar to ${likeTitle?.like === query.like ? likeTitle.title : "…"}`,
      img: pic ? `/api/search/image/${query.like}` : `/api/items/${query.like}/thumb`,
      add: outside && (() => (adds.files([outside]), openPanel())),
      remove: () => setQuery({ ...query, like: "", sort: query.sort === "relevance" && !query.q.trim() ? defaultSort : query.sort }),
    });
  }
  if (query.batch) chips.push({ label: `Added ${batchDate(query.batch)}`, remove: () => setQuery({ ...query, batch: "" }), without: "Not only this add" });
  if (query.q.trim()) chips.push({ label: `“${query.q.trim()}”`, words: true, remove: () => setQuery({ ...query, q: "", sort: query.sort === "relevance" && !query.like ? defaultSort : query.sort }) });
  const mode = kindMode(query.kind);
  if (mode === "pictures" || mode === "videos") chips.push({ label: mode === "pictures" ? "Pictures only" : "Videos only", remove: () => setQuery({ ...query, kind: [] }) });
  else query.kind.forEach((k) => chips.push({ label: KIND_LABELS[k] || k, remove: () => setQuery({ ...query, kind: toggle(query.kind, k) }) }));
  if (query.textpages) chips.push({ label: "With text-only pages", remove: () => setQuery({ ...query, textpages: false }) });
  query.source.forEach((s) => chips.push({ label: SOURCE_LABELS[s] || s, remove: () => setQuery({ ...query, source: toggle(query.source, s) }) }));
  const noLow = hidesLow(query.tag);
  if (noLow) chips.push({ label: "No low resolution", remove: () => setQuery({ ...query, tag: setHideLow(query.tag, false) }) });
  query.tag
    .filter((t) => t !== baseTag && !(noLow && /^quality:/i.test(t)))
    .forEach((t) => {
      const [facet, ...rest] = t.split(":");
      chips.push({ label: tagChip(facet, rest.join(":")), remove: () => setQuery({ ...query, tag: query.tag.filter((x) => x !== t) }) });
    });
  if (query.work !== null && view.page !== "work") {
    const w = chipWork?.id === query.work ? chipWork : null;
    chips.push({
      label: w ? (w.data ? `${KIND_NAMES[w.data.kind] || "Work"}: ${w.data.title}${w.data.year ? ` (${w.data.year})` : ""}` : `Unknown work #${query.work}`) : "Work: …",
      remove: () => setQuery({ ...query, work: null }),
    });
  }
  query.color.forEach((c) =>
    chips.push({
      label: colorName(c) + (query.near !== "close" ? ` (${query.near})` : ""),
      title: `Colour ${c.toUpperCase()}: remove this filter`,
      swatch: c,
      remove: () => removeColor(c),
    }),
  );

  // a sort that changed by itself (words typed, a colour added or removed) flashes the select
  const picked = useRef<string | null>(null);
  const lastSort = useRef(query.sort);
  const [sortFlash, setSortFlash] = useState(false);
  const lastPage = useRef(pageKey);
  useEffect(() => {
    const was = lastSort.current;
    const samePage = lastPage.current === pageKey;
    lastSort.current = query.sort;
    lastPage.current = pageKey;
    if (was === query.sort || picked.current === query.sort || route.page === "item" || !samePage) {
      picked.current = null;
      return;
    }
    picked.current = null;
    setSortFlash(true);
    const t = window.setTimeout(() => setSortFlash(false), 1300);
    return () => window.clearTimeout(t);
  }, [query.sort, pageKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // "How close" chosen before any colour lives here (the URL keeps it only with a colour) and goes
  // with the first colour picked
  const [nearPick, setNearPick] = useState("close");
  const near = query.color.length ? query.near : nearPick;
  const addColor = (hex: string) => {
    if (query.color.length >= 3 || query.color.includes(hex)) return;
    const first = query.color.length === 0;
    setQuery({ ...query, color: [...query.color, hex], near: first ? nearPick : query.near, sort: first && query.sort === defaultSort ? "color" : query.sort });
  };
  const removeColor = (hex: string) => {
    const color = query.color.filter((x) => x !== hex);
    if (!color.length) setNearPick(query.near);
    setQuery({ ...query, color, near: color.length ? query.near : "close", sort: !color.length && query.sort === "color" ? defaultSort : query.sort });
  };
  const pickNear = (n: string) => (query.color.length ? setQuery({ ...query, near: n }) : setNearPick(n));

  const activeTab: string | null =
    view.page === "lists" || view.page === "list"
      ? "lists"
      : view.page === "grid" || (route.page === "item" && !ctx)
      ? "grid"
      : view.page === "shelf"
        ? view.shelf
        : view.page === "folder"
          ? "folders"
          : view.page === "work"
            ? work?.data?.shelf || null
            : null;
  // the sorts this page offers: a work's own order first on its page
  const sorts = [
    ...(view.page === "work" ? [{ value: "work", label: WORK_ORDER[work?.data?.sort || "new"] || "The work's order" }] : []),
    ...(onListPage ? [{ value: "list", label: favPage ? "Recently added" : "My order" }] : []),
    ...SORTS.filter((s) => !s.needs || (s.needs === "q" ? !!query.q.trim() || !!query.like : query.color.length > 0) || s.value === query.sort),
  ];
  // "Clear all" keeps the page's own filters (its work or folder), its mode and its own order
  const clearAll: Query = { ...EMPTY, work: view.page === "work" ? query.work : null, tag: baseTag ? [baseTag] : [], pages: query.pages && view.page === "work", sort: defaultSort, list: listParam };
  const kind = work?.data?.kind;
  const labelFor = useCallback(
    (c: Card): string | null => {
      if (!onWorkPage) return null;
      if (kind === "book" && c.page != null) return `p. ${c.page}` + (c.hidden ? ` · ${HIDDEN[c.hidden] || c.hidden}` : "");
      if (kind === "film" && c.t != null) return clock(c.t);
      if (kind === "series" && c.t != null) {
        const ep = (c.title || "").match(/\bS\d+E\d+\b/);
        return (ep ? ep[0] + " · " : "") + clock(c.t);
      }
      return null;
    },
    [onWorkPage, kind],
  );

  // a hidden sidebar's filters for the page itself (its work or folder): the values it keeps listed
  const baseQuery: Query = { ...EMPTY, work: view.page === "work" ? query.work : null, tag: baseTag ? [baseTag] : [], pages: query.pages && view.page === "work", list: listParam };
  const firstSelected = items.items.find((c) => sel.has(c.id)) || null;
  const lookSelected = () => {
    if (!items.items.some((c) => sel.has(c.id))) return;
    setLookSel(true);
    setLook(0);
    setFocus(indexOf.get(firstSelected!.id) ?? null);
  };
  const similarToFirst = () => firstSelected && findSimilar(String(firstSelected.id));
  // tags on the selection or on every result: the dialog, then a toast with Undo
  const tagsChanged = useCallback(() => {
    forgetAhead(); // pictures fetched ahead carry the old tags
    setRefresh((n) => n + 1); // facet counts
    // a tag filter or a word search (tags are words too) may no longer fit: the grid offers the new results
    if (query.tag.length || query.q.trim()) setFresh(true);
  }, [query.tag.length, query.q]);
  // undo: the tags' by default; the lists' bring their own undo and follow-up
  const undoToast = useCallback(
    (r: { change: string | null; label: string }, after?: () => void, undo: (change: string) => Promise<{ label: string }> = undoTags, changed: () => void = tagsChanged) => {
      if (!r.change) return toast(r.label);
      const change = r.change;
      toast(r.label, {
        label: "Undo",
        run: () =>
          undo(change).then(
            (u) => {
              toast(u.label);
              changed();
              after?.();
            },
            (e: unknown) => toast(e instanceof ApiError ? e.message : String(e)),
          ),
      });
    },
    [toast, tagsChanged],
  );

  // ---- own lists and Favourites: every change updates the tiles, the counts and
  // the picture view, and shows a toast with Undo
  useEffect(() => {
    void listsStore.refresh();
  }, []);
  const [picker, setPicker] = useState<{ ids: number[]; anchor: DOMRect | null } | null>(null);
  const curList = useRef(query.list); // the list behind (its page, or a viewer opened from it)
  curList.current = query.list;
  const { patch: patchItems, drop: dropItems, reload: reloadItems, refresh: refreshItems } = items;
  const routeNow = useRef({ page: route.page, itemId: route.itemId, query });
  routeNow.current = { page: route.page, itemId: route.itemId, query };
  const cardsNow = useRef(items.items);
  cardsNow.current = items.items;
  const closeDetailRef = useRef(closeDetail);
  closeDetailRef.current = closeDetail;
  const reselect = useRef<number[]>([]); // selected pictures a removal took out: an Undo selects them again
  const afterList = useCallback(
    (patches: ListPatch[], moved: (string | number)[] = []) => {
      for (const p of patches)
        if (p.list === "fav") {
          listsStore.setFav(p.add, true);
          listsStore.setFav(p.remove, false);
        }
      if (patches.length) {
        const by = new Map<number, { fav?: boolean; add: number[]; remove: number[] }>();
        for (const p of patches)
          for (const [ids, on] of [
            [p.add, true],
            [p.remove, false],
          ] as const)
            for (const id of ids) {
              const e = by.get(id) || { add: [], remove: [] };
              if (p.list === "fav") e.fav = on;
              else (on ? e.add : e.remove).push(p.list as number);
              by.set(id, e);
            }
        patchItems((c) => {
          const e = by.get(c.id);
          if (!e) return c;
          const lists = [...new Set([...(c.lists || []).filter((x) => !e.remove.includes(x)), ...e.add])];
          return { ...c, fav: e.fav ?? c.fav, lists };
        });
        // the list shown: pictures that left it leave the grid; pictures that came back (an undo) are read again
        const mine = patches.filter((p) => String(p.list) === curList.current);
        const gone = mine.flatMap((p) => p.remove);
        if (gone.length) {
          // the picture view over this list shows the next picture (or the one before at the end)
          const r = routeNow.current;
          if (r.page === "item" && r.itemId !== null && gone.includes(r.itemId)) {
            const cards = cardsNow.current;
            const at = cards.findIndex((c) => c.id === r.itemId);
            const out = new Set(gone);
            let to: number | null = null;
            if (at >= 0) {
              for (let i = at + 1; i < cards.length && to === null; i++) if (!out.has(cards[i].id)) to = cards[i].id;
              for (let i = at - 1; i >= 0 && to === null; i--) if (!out.has(cards[i].id)) to = cards[i].id;
            }
            if (to !== null) navigate(href("item", r.query, to), true, window.history.state);
            else if (at >= 0) closeDetailRef.current(); // nothing left in the list: back to it
          }
          dropItems(gone);
          const was = selection.drop(gone);
          if (was.length) reselect.current = was;
        }
        const back = mine.flatMap((p) => p.add);
        if (back.length) {
          refreshItems(back.length); // in place: the grid keeps its scroll and loaded pages
          selection.add(reselect.current.filter((id) => back.includes(id)));
        }
      }
      if (moved.some((m) => String(m) === curList.current)) refreshItems(); // an undone Move to top/bottom
      listsStore.changed();
      if (curList.current) setRefresh((n) => n + 1); // the list's facet counts
    },
    [patchItems, dropItems, refreshItems],
  );
  const undoList = useCallback(
    (change: string) =>
      undoLists(change).then((u) => {
        afterList(u.patch, u.moved);
        return u;
      }),
    [afterList],
  );
  const failed = useCallback((e: unknown) => toast(e instanceof ApiError ? e.message : String(e)), [toast]);
  const noop = useCallback(() => undefined, []);
  const listActions: ListsActions = useMemo(
    () => ({
      act: async (key: ListKey, action: ListAction, ids: number[]): Promise<ListResult | null> => {
        if (!ids.length) return null;
        // a heart shows at once; the answer corrects it, an error puts it back
        let putBack = () => undefined as void;
        if (key === "fav" && (action === "add" || action === "remove" || action === "toggle")) {
          const byId = new Map(cardsNow.current.map((c) => [c.id, c]));
          const now = listsStore.get().favNow;
          const isFav = (id: number) => now[id] ?? byId.get(id)?.fav ?? false;
          const on = action === "add" ? true : action === "remove" ? false : !ids.every(isFav);
          const before = new Map(ids.map((id) => [id, isFav(id)]));
          const these = new Set(ids);
          patchItems((c) => (these.has(c.id) ? { ...c, fav: on } : c));
          listsStore.setFav(ids, on);
          putBack = () => {
            patchItems((c) => (these.has(c.id) ? { ...c, fav: before.get(c.id) } : c));
            listsStore.setFav(ids, null);
          };
        }
        try {
          const r = await changeList(key, action, ids);
          afterList(r.patch);
          if (key !== "fav" && r.action === "add" && r.change) listsStore.setLast(key);
          if ((action === "top" || action === "bottom") && r.change && String(key) === curList.current) {
            if (action === "top") {
              setFocus(null);
              setTop((n) => n + 1); // back to the top, where the pictures went
              reloadItems();
            } else refreshItems(); // to the bottom: the grid stays where it is
          }
          undoToast(r, undefined, undoList, noop);
          return r;
        } catch (e) {
          putBack();
          failed(e);
          return null;
        }
      },
      pick: (ids, anchor) => ids.length && setPicker({ ids, anchor }),
      create: async (name, ids) => {
        try {
          const r = await createList(name, ids);
          if (ids?.length && r.id) listsStore.setLast(r.id);
          afterList(r.patch);
          undoToast(r, undefined, undoList, noop);
          return r;
        } catch (e) {
          failed(e);
          return null;
        }
      },
      rename: async (id, name) => {
        try {
          const r = await editList(id, { name });
          listsStore.changed();
          undoToast(r, undefined, undoList, noop);
          return true;
        } catch (e) {
          failed(e);
          return false;
        }
      },
      recolor: async (id, color) => {
        try {
          const r = await editList(id, { color });
          listsStore.changed();
          undoToast(r, undefined, undoList, noop);
          return true;
        } catch (e) {
          failed(e);
          return false;
        }
      },
      remove: async (id) => {
        try {
          const r = await deleteList(id);
          const here = curList.current === String(id);
          afterList(r.patch.filter((p) => String(p.list) !== String(id) || !here));
          if (here) navigate("/lists"); // the list is gone: its pictures stay; Undo still works there
          undoToast(r, undefined, undoList, noop);
          return true;
        } catch (e) {
          failed(e);
          return false;
        }
      },
      reorder: async (ids, moved) => {
        try {
          const r = await orderLists(ids, moved);
          listsStore.changed();
          undoToast(r, undefined, undoList, noop);
          return true;
        } catch (e) {
          failed(e);
          return false;
        }
      },
      open: (key) => navigate(listHref(String(key))),
    }),
    [afterList, undoToast, undoList, failed, noop, reloadItems, refreshItems, patchItems],
  );
  actRef.current = listActions;
  const closePicker = useCallback(() => setPicker(null), []);
  const pickerToggle = useCallback((key: ListKey, action: "add" | "remove", ids: number[]) => listActions.act(key, action, ids), [listActions]);
  const pickerCreate = useCallback((name: string, ids: number[]) => listActions.create(name, ids), [listActions]);
  const bulkDone = (r: TagResult) => {
    setBulk(null);
    tagsChanged();
    undoToast(r);
  };
  const closeBulk = useCallback(() => setBulk(null), []);
  // "All results" changes exactly what the grid counted: words only when its first page was
  const bulkFilter = useMemo(() => {
    const p = apiParams(query);
    if (items.semantic !== "on") p.set("meaning", "false");
    return p.toString();
  }, [query, items.semantic]);

  return (
    <ListsCtx.Provider value={listActions}>
    <div className="app">
      <div className="top">
      <header className="topbar">
        <a
          className="brand"
          href="/"
          onClick={(e) => {
            e.preventDefault();
            navigate("/");
          }}
        >
          Visual Library
        </a>
        <CopyBadge />
        <nav className="tabs" aria-label="Library">
          {TABS.map((t) => {
            const on = t.key === activeTab;
            return (
              <a
                key={t.key}
                href={t.to}
                className={"tab" + (on ? " on" : "")}
                aria-current={on ? "page" : undefined}
                onClick={(e) => {
                  if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
                  e.preventDefault();
                  navigate(t.to);
                }}
              >
                {t.label}
              </a>
            );
          })}
        </nav>
        {showsGrid && (
          <>
            <div
              className="search"
              onBlur={(e) => {
                if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setRecentOpen(false);
              }}
            >
              <input
                ref={searchRef}
                type="search"
                placeholder={onWorkPage ? `Search in this ${view.page === "folder" ? "folder" : (KIND_NAMES[work?.data?.kind || ""] || "work").toLowerCase()}…` : "Search pictures, books, artists…"}
                title="Search by words, or by what a picture shows. Drop or paste a picture to find similar ones. ( / )"
                value={text}
                onChange={(e) => {
                  toGrid.current = 0; // typing on: no jump into the results
                  setText(e.target.value);
                }}
                onFocus={() => setRecentOpen(true)}
                onBlur={() => addRecent(text)}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    if (recentOpen && !text) setRecentOpen(false);
                    else setText("");
                  } else if ((e.key === "Enter" || e.key === "ArrowDown") && text.trim()) {
                    e.preventDefault();
                    addRecent(text);
                    setRecentOpen(false);
                    if (text.trim() !== query.q) {
                      toGrid.current = 1;
                      applyText(text); // now, not after the pause
                    } else if (items.loading || items.total === null) toGrid.current = 2; // they are on their way
                    else if (items.items.length) focusGrid();
                  } else if (e.key === "ArrowDown" && recentOpen && recent.length) {
                    e.preventDefault();
                    e.currentTarget.parentElement?.querySelector<HTMLButtonElement>(".recent button")?.focus();
                  } else if (e.key === "ArrowDown" && items.items.length) {
                    e.preventDefault();
                    focusGrid();
                  }
                }}
                aria-label="Search"
              />
              {!text && <kbd className="search-key" aria-hidden>/</kbd>}
              {recentOpen && !text.trim() && recent.length > 0 && (
                <div
                  className="menu recent"
                  role="listbox"
                  aria-label="Recent searches"
                  onKeyDown={(e) => {
                    const list = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>("button"));
                    const at = list.indexOf(document.activeElement as HTMLButtonElement);
                    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                      e.preventDefault();
                      const n = at + (e.key === "ArrowDown" ? 1 : -1);
                      if (n < 0) searchRef.current?.focus();
                      else list[Math.min(n, list.length - 1)]?.focus();
                    } else if (e.key === "Escape") {
                      e.preventDefault();
                      setRecentOpen(false);
                      searchRef.current?.focus();
                    }
                  }}
                >
                  <div className="recent-head small muted">Recent searches</div>
                  {recent.map((r) => (
                    <button
                      key={r}
                      role="option"
                      aria-selected={false}
                      onClick={() => {
                        setText(r);
                        addRecent(r);
                        setRecentOpen(false);
                        toGrid.current = 0;
                        applyText(r);
                      }}
                    >
                      {r}
                    </button>
                  ))}
                  <button
                    className="recent-clear"
                    onClick={() => {
                      setRecent([]);
                      writeRecent(prefs, []);
                      setRecentOpen(false);
                      searchRef.current?.focus();
                    }}
                  >
                    Clear recent searches
                  </button>
                </div>
              )}
            </div>
            <ColorPopover colors={query.color} near={near} onAdd={addColor} onRemove={removeColor} onNear={pickNear} />
            <select
              className={"select sort" + (sortFlash ? " flash" : "")}
              value={query.sort}
              onChange={(e) => {
                picked.current = e.target.value;
                setQuery({ ...query, sort: e.target.value, seed: e.target.value === "random" ? Math.floor(Math.random() * 1e9) : 0 });
              }}
              aria-label="Sort"
              title="Order of the pictures. A search sorts by best match and a colour by closest colour; removing them brings the order back."
            >
              {sorts.map((s) => (
                <option key={s.value} value={s.value}>
                  {s.label}
                </option>
              ))}
            </select>
            {query.sort === "random" && (
              <button className="btn ghost" onClick={() => setQuery({ ...query, seed: Math.floor(Math.random() * 1e9) })} title="Shuffle again">
                Shuffle
              </button>
            )}
            <label className="size" title="Picture size ( - and = )">
              <span aria-hidden>▦</span>
              <input type="range" min={SIZE_MIN} max={maxSize} step={SIZE_STEP} value={gridSize} onChange={(e) => setSize(Number(e.target.value))} aria-label="Picture size" />
            </label>
          </>
        )}
        <div className="spacer" />
        <button className={"btn ghost toggle" + (values.on ? " on" : "")} aria-pressed={values.on} onClick={() => valueView.toggle()} title="Black and white (V)">
          B&amp;W
        </button>
        <SquintControls withLevel={false} />
        <button className="btn ghost theme-btn" onClick={() => setTheme(theme === "dark" ? "light" : "dark")} title="Dark or light grey background">
          {theme === "dark" ? "Light" : "Dark"}
        </button>
        <div className="tools">
          <button className={"btn ghost" + (tools || ["review", "stats", "drive", "guide"].includes(route.page) ? " active" : "")} onClick={() => setTools((t) => !t)} aria-haspopup="menu" aria-expanded={tools}>
            Tools <span aria-hidden>▾</span>
          </button>
          {tools && (
            <div className="menu tools-menu" role="menu">
              <button role="menuitem" autoFocus onClick={() => navigate("/guide")} title="How the library is used, step by step">
                Getting started
              </button>
              <button role="menuitem" onClick={() => navigate(href("review", EMPTY))} title="Check how the books were cut into pictures">
                Review books
              </button>
              <button role="menuitem" onClick={() => navigate(href("stats", EMPTY))}>
                Stats
              </button>
              <button role="menuitem" onClick={() => navigate("/drive")} title="Take the library with you, or keep a second copy">
                Copy to a drive
              </button>
              <button
                role="menuitem"
                onClick={() => {
                  setTools(false);
                  setKeysOpen(true);
                }}
              >
                Keyboard shortcuts (?)
              </button>
              <div className="menu-sep" role="separator" />
              <button role="menuitem" onClick={closeLibrary} title="Ends the library; before a drive is unplugged">
                Close the library
              </button>
            </div>
          )}
        </div>
        <AddButton running={updating} open={panel} onClick={() => (panel ? closePanel() : openPanel())} />
      </header>
      <Bars onDrives={view.page === "drive"} toast={toast} />
      <TourLine onGuide={view.page === "guide"} />
      </div>

      {view.page === "stats" ? (
        <StatsPage key={back} progress={progress} version={health?.version ?? null} isCopy={!!health?.copy} onBack={() => navigate("/")} toast={toast} />
      ) : view.page === "guide" ? (
        <GuidePage books={counts?.works?.book ?? 0} progress={progress} refresh={refresh} onBack={() => navigate("/")} onAdd={openPanel} onShow={showStep} onShowAdded={showAdded} toast={toast} />
      ) : view.page === "drive" ? (
        <DrivePage isCopy={!!health?.copy} onBack={() => navigate("/")} onCloseLibrary={closeLibrary} toast={toast} />
      ) : view.page === "review" ? (
        <ReviewPage key={back} bookId={view.itemId} refresh={refresh} onOpenBook={(id) => navigate(href("review", EMPTY, id))} onOpenWork={(id) => navigate(workHref(id))} toast={toast} />
      ) : view.page === "shelf" && view.shelf ? (
        <Shelf key={view.shelf + back} shelf={view.shelf} refresh={refresh} />
      ) : view.page === "lists" ? (
        <ListsPage />
      ) : listMissing ? (
        <div className="empty">
          <p className="empty-title">This list no longer exists.</p>
          <p className="small">It may have been deleted, or the address is mistyped. Its pictures stay in the library.</p>
          <div className="row">
            <button className="btn" onClick={() => navigate("/lists")}>
              Go to Lists
            </button>
            <button className="btn ghost" onClick={() => navigate("/")}>
              All pictures
            </button>
          </div>
        </div>
      ) : onWorkPage && work?.error ? (
        <div className="empty">
          <p>{view.page === "folder" ? "This folder is not in the library." : "This book, film or game is not in the library."}</p>
          <p className="small">It may have been removed, or the address is mistyped.</p>
          <div className="row">
            <button className="btn" onClick={() => navigate(view.page === "folder" ? "/folders" : "/books")}>
              Back to {view.page === "folder" ? "Folders" : "Books"}
            </button>
            <button className="btn ghost" onClick={() => navigate("/")}>
              All pictures
            </button>
          </div>
        </div>
      ) : onWorkPage && !work ? (
        <p className="muted pad">Loading…</p>
      ) : (
        <div className={"body" + (sideOpen ? "" : " no-sidebar")}>
          {sideOpen ? (
            <Sidebar query={query} base={baseQuery} onChange={(q) => setQuery(q)} refresh={refresh} inWork={view.page === "work"} onHide={() => setSideOpen(false)} onOpenWork={(id) => navigate(workHref(id))} />
          ) : (
            <aside className="rail" aria-label="Filters (hidden)">
              <button className="rail-btn" onClick={() => setSideOpen(true)} title="Show the filters (\)">
                <span aria-hidden>»</span>
                <span className="rail-label">Filters</span>
              </button>
              {userFilterCount(query, baseTag) - (query.q.trim() ? 1 : 0) - (query.like ? 1 : 0) > 0 && (
                <span className="rail-count" title="Filters in use">
                  {userFilterCount(query, baseTag) - (query.q.trim() ? 1 : 0) - (query.like ? 1 : 0)}
                </span>
              )}
            </aside>
          )}
          <main className={"main" + (onWorkPage || onListPage ? " with-head" : "")}>
            {onWorkPage && work?.data && <WorkHeader head={work.data} query={query} onChange={(q) => setQuery(q)} onSimilar={(id) => findSimilar(String(id))} />}
            {onListPage && (
              <ListHeader
                fav={favPage}
                list={listInfo}
                count={favPage ? (listsSt.data?.fav.count ?? 0) : (listInfo?.count ?? 0)}
                hidden={favPage ? (listsSt.data?.fav.hidden ?? 0) : (listInfo?.hidden ?? 0)}
              />
            )}
            <div className="filterbar">
              <span className="total">
                {items.total === null ? "…" : `${items.total.toLocaleString("en-US")} ${query.pages ? (items.total === 1 ? "page" : "pages") : mode === "videos" ? (items.total === 1 ? "video" : "videos") : items.total === 1 ? "picture" : "pictures"}`}
              </span>
              {query.q.trim() && items.total !== null && items.semantic === "on" && items.meaning > 0 && (
                <span className="hint" title="Pictures that fit the words by what they show, also where no text says them">
                  {items.meaning.toLocaleString("en-US")} found by what the picture shows
                </span>
              )}
              {query.q.trim() && items.semantic === "missing" && !!items.total && !health?.copy && (
                <button className="link small" onClick={openGuide} title="Found by words. With the search model the library also finds pictures by what they show.">
                  Search by what pictures show, too…
                </button>
              )}
              {query.q.trim() && items.semantic === "loading" && !items.meaningReady && (
                <span className="hint" title="Found by words so far; pictures that show it without saying it follow in a moment">
                  <span className="spinner" aria-hidden /> Looking at the pictures too…
                </span>
              )}
              {chips.map((c, i) => (
                <Fragment key={i}>
                  <button className="chip removable" onClick={c.remove} title={c.title || "Remove this filter"}>
                    {c.swatch && <span className="chip-swatch" style={{ background: c.swatch }} />}
                    {c.img && <img className="chip-img" src={c.img} alt="" />}
                    {c.label} <span aria-hidden>✕</span>
                  </button>
                  {c.add && (
                    <button className="btn small" onClick={c.add} title="Keep a copy of this picture in the library">
                      Add to the library
                    </button>
                  )}
                </Fragment>
              ))}
              {values.on && (
                <button className="chip removable value-chip" onClick={() => valueView.setOn(false)} title="The pictures are shown in grey to judge their values. Click or press V to see colour again.">
                  <span className="chip-swatch value-swatch" aria-hidden />
                  Black and white <span aria-hidden>✕</span>
                </button>
              )}
              {squint.on && (
                <button className="chip removable squint-chip" onClick={() => squintView.setOn(false)} title="The pictures are blurred, as when you squint, so only big shapes and values show. Click or press Q to see them sharp again.">
                  <span className="chip-swatch squint-swatch" aria-hidden />
                  Squint: {SQUINT_LEVELS[squint.level].name.toLowerCase()} <span aria-hidden>✕</span>
                </button>
              )}
              {squint.on && <SquintLevel />}
              {chips.length > 1 && (
                <button className="link small" onClick={() => setQuery({ ...clearAll, sort: query.sort === "random" ? "random" : defaultSort, seed: query.seed })}>
                  Clear all
                </button>
              )}
              <div className="spacer" />
              {items.meaningReady && (
                <button
                  className="btn"
                  onClick={() => {
                    setFocus(null);
                    setTop((n) => n + 1);
                    items.reload();
                  }}
                  title="Add the pictures that show what the words say, also where no text says it"
                >
                  Add look-alike results
                </button>
              )}
              {fresh && (
                <button
                  className="btn small"
                  onClick={() => {
                    setFresh(false);
                    setFocus(null);
                    setTop((n) => n + 1);
                    items.reload();
                  }}
                  title="Processing finished: show the current results from the top"
                >
                  Show new items
                </button>
              )}
              {sel.size > 0 && (
                <span className="selbar" role="toolbar" aria-label="Selected pictures">
                  <span className="selbar-n">{sel.size.toLocaleString("en-US")} selected</span>
                  <button className="btn small" onClick={lookSelected} disabled={!items.items.some((c) => sel.has(c.id))} title="Look through the selected pictures (Space to close)">
                    Quick look
                  </button>
                  <button className="btn small" onClick={similarToFirst} disabled={!firstSelected} title={firstSelected ? `Find pictures similar to ${firstSelected.title || "the first selected one"}` : undefined}>
                    Find similar
                  </button>
                  <button className="btn small" onClick={() => setBulk("add")} title={`Add a tag to the ${sel.size.toLocaleString("en-US")} selected pictures`}>
                    Add tag
                  </button>
                  <button className="btn small" onClick={() => setBulk("remove")} title={`Remove a tag from the ${sel.size.toLocaleString("en-US")} selected pictures`}>
                    Remove tag
                  </button>
                  <button className="btn small" onClick={() => void listActions.act("fav", "toggle", [...sel])} title="Favourite on or off for the selected pictures (F)">
                    ♥ Favourite
                  </button>
                  <button className="btn small" onClick={(e) => listActions.pick([...sel], e.currentTarget.getBoundingClientRect())} title="Add the selected pictures to a list (L)">
                    Add to list…
                  </button>
                  {onListPage && (
                    <>
                      <button className="btn small" onClick={() => void listActions.act(favPage ? "fav" : Number(listParam), "remove", [...sel])} title="Take the selected pictures out of this list; they stay in the library (Delete)">
                        Remove from list
                      </button>
                      {!favPage && (
                        <>
                          <button className="btn small" onClick={() => void listActions.act(Number(listParam), "top", [...sel])} title="Put the selected pictures first in My order">
                            Move to top
                          </button>
                          <button className="btn small" onClick={() => void listActions.act(Number(listParam), "bottom", [...sel])} title="Put the selected pictures last in My order">
                            Move to bottom
                          </button>
                        </>
                      )}
                    </>
                  )}
                  <button className="link small" onClick={() => selection.clear()} title="Clear the selection (Esc)">
                    Clear
                  </button>
                </span>
              )}
            </div>
            {items.error ? (
              <div className="empty">
                <p>{items.error}</p>
                <button className="btn" onClick={items.reload}>
                  Try again
                </button>
              </div>
            ) : unknownWork ? (
              <div className="empty">
                <p>This work is not in the library (#{query.work}).</p>
                <p className="small">It may have been removed, or the address is mistyped.</p>
                <div className="row">
                  <button className="btn" onClick={() => setQuery({ ...query, work: null })}>
                    Show without it
                  </button>
                  <button className="btn ghost" onClick={() => navigate("/books")}>
                    Browse books
                  </button>
                </div>
              </div>
            ) : items.total === 0 && onListPage && userFilterCount(query, baseTag) === 0 ? (
              <div className="empty">
                {favPage ? (
                  <p className="empty-title">No favourites yet. Press F on any picture to keep it here.</p>
                ) : (
                  <>
                    <p className="empty-title">This list is empty.</p>
                    <p>Press L on any picture, use the right-click menu, or drag pictures onto the list in the sidebar.</p>
                  </>
                )}
                <div className="row">
                  <button className="btn" onClick={() => navigate("/")}>
                    Browse all pictures
                  </button>
                </div>
              </div>
            ) : items.total === 0 && view.page === "grid" && !chips.length && counts?.items === 0 ? (
              <div className="empty">
                <p className="empty-title">No pictures yet.</p>
                <p>Add pictures, books or whole folders, or let Getting started show you how the library works.</p>
                <div className="row">
                  <button className="btn primary" onClick={openPanel}>
                    Add pictures
                  </button>
                  <button className="btn" onClick={openGuide}>
                    Getting started
                  </button>
                </div>
              </div>
            ) : items.total === 0 && (items.like === "missing" || (!!query.q.trim() && items.semantic === "missing")) ? (
              <div className="empty">
                <p className="empty-title">{items.like === "missing" ? "Find similar needs the search model." : `No title, credit or tag says “${query.q.trim()}”${chips.length > 1 ? " with these filters" : ""}.`}</p>
                {health?.copy ? (
                  <p>This copy was made without “Search by meaning”. Take that part along when you update the copy.</p>
                ) : (
                  <p>{items.like === "missing" ? "It compares the pictures by what they show. It is a download of its own, and it is not here yet." : "With the search model the library also finds pictures by what they show. It is a download of its own, and it is not here yet."}</p>
                )}
                <div className="row">
                  {!health?.copy && (
                    <button className="btn" onClick={openGuide}>
                      Get the search model
                    </button>
                  )}
                  <button className="btn ghost" onClick={() => setQuery({ ...clearAll })}>
                    {chips.length > 1 ? "Clear all filters" : items.like === "missing" ? "Back to all pictures" : "Remove the search words"}
                  </button>
                </div>
              </div>
            ) : items.total === 0 && items.like === "none" ? (
              <div className="empty">
                <p>This picture is not compared with others yet.</p>
                <p>Its similarity data is made with the next update: + Add (top right), then Update.</p>
              </div>
            ) : items.total === 0 && query.q.trim() && items.semantic === "loading" ? (
              <div className="empty">
                <p className="empty-title">No title, credit or tag says “{query.q.trim()}”.</p>
                <p>
                  <span className="spinner" aria-hidden /> Looking at the pictures themselves too (the first time takes about 20 seconds)…
                </p>
              </div>
            ) : items.total === 0 ? (
              <div className="empty">
                <p className="empty-title">
                  {onWorkPage && userFilterCount(query, baseTag) === 0
                    ? work?.data?.note
                      ? "This book has no pictures to show."
                      : "No pictures here yet."
                    : query.q.trim()
                      ? `No pictures match “${query.q.trim()}”${chips.length > 1 ? " with these filters" : ""}.`
                      : onListPage
                        ? "Nothing in this list matches these filters."
                        : onWorkPage
                        ? `Nothing in this ${view.page === "folder" ? "folder" : (KIND_NAMES[kind || ""] || "work").toLowerCase()} matches these filters.`
                        : query.batch && userFilterCount(query) === 1
                          ? "This add has no pictures to show. A book from it is under Books."
                          : "No pictures match these filters."}
                </p>
                {query.q.trim() && <p>Check the spelling, or try a broader word.</p>}
                {chips.length > 0 && (
                  <div className="empty-fixes">
                    {chips.slice(0, 6).map((c, i) => (
                      <button key={i} className="chip removable" onClick={c.remove} title="Remove this filter">
                        {c.words ? "Remove the search words" : c.without || `Without ${c.label}`} <span aria-hidden>✕</span>
                      </button>
                    ))}
                  </div>
                )}
                <div className="row">
                  {chips.length > 1 && (
                    <button className="btn" onClick={() => setQuery({ ...clearAll })}>
                      Clear all filters
                    </button>
                  )}
                  {!onWorkPage && (
                    <button className="btn ghost" onClick={() => navigate("/books")}>
                      Browse books
                    </button>
                  )}
                </div>
              </div>
            ) : (
              <Grid
                items={items.items}
                size={gridSize}
                cap={maxSize}
                focus={focus}
                onFocus={setFocus}
                onOpen={openIndex}
                onLook={startLook}
                onMenu={(i, x, y) => setMenu({ id: items.items[i].id, x, y })}
                hrefFor={hrefFor}
                onNeedMore={items.loadMore}
                scrollKey={queryKey + ":" + top}
                active={route.page !== "item" && !panel && look === null}
                labelFor={labelFor}
                again={back}
              />
            )}
          </main>
        </div>
      )}

      {look !== null && showsGrid && route.page !== "item" && lookEntries[look] && (
        <QuickLook
          entries={lookEntries}
          index={look}
          total={lookSel ? lookEntries.length : items.total}
          more={!lookSel && !items.done}
          onIndex={lookTo}
          onClose={closeLook}
          onOpen={openFromLook}
          onNeedMore={items.loadMore}
          onFav={(id) => void listActions.act("fav", "toggle", [id])}
          onList={(id, r) => listActions.pick([id], r)}
        />
      )}
      {route.page === "item" && route.itemId !== null && (
        <Detail
          id={route.itemId}
          position={at !== undefined ? { at, total: items.total } : null}
          canBack={depth > 0}
          nextId={at !== undefined && at < items.items.length - 1 ? items.items[at + 1].id : null}
          onClose={closeDetail}
          onBack={() => window.history.back()}
          onPrev={prev}
          onNext={next}
          onOpenItem={openRelated}
          onStepItem={(id) => navigate(href("item", query, id), true, window.history.state)}
          onFilterTag={filterFromDetail}
          onOpenWork={(id) => navigate(workHref(id))}
          onOpenFolder={(name) => navigate(folderHref(name))}
          onOpenReview={(id) => navigate(href("review", EMPTY, id))}
          onSimilar={(id) => findSimilar(String(id))}
          onFindColor={(hex) => navigate(href("grid", { ...EMPTY, color: [hex], sort: "color" }))}
          toast={toast}
          onTagsChanged={tagsChanged}
          undoToast={undoToast}
          again={back}
        />
      )}
      {menu && indexOf.get(menu.id) !== undefined && (
        <div
          className="menu"
          role="menu"
          style={{ left: Math.min(menu.x, window.innerWidth - 240), top: Math.max(4, Math.min(menu.y, window.innerHeight - 140)) }}
          ref={(el) => {
            // taller with the list commands: kept inside the window by its real height
            if (!el) return;
            const r = el.getBoundingClientRect();
            if (r.bottom > window.innerHeight - 4) el.style.top = `${Math.max(4, window.innerHeight - r.height - 4)}px`;
          }}
          onPointerDown={(e) => e.stopPropagation()}
        >
          <button
            role="menuitem"
            autoFocus
            onClick={() => {
              setMenu(null);
              findSimilar(String(menu.id));
            }}
          >
            Find similar
          </button>
          <button
            role="menuitem"
            onClick={() => {
              setMenu(null);
              openIndex(indexOf.get(menu.id)!);
            }}
          >
            Open
          </button>
          {(() => {
            const c = items.items[indexOf.get(menu.id)!];
            if (!c || c.kind === "book") return null;
            const ids = sel.has(menu.id) && sel.size > 1 ? [...sel] : [menu.id];
            const many = ids.length > 1 ? ` (${ids.length.toLocaleString("en-US")})` : "";
            const lk: ListKey = favPage ? "fav" : Number(listParam);
            return (
              <>
                <div className="menu-sep" role="separator" />
                <button
                  role="menuitem"
                  onClick={() => {
                    setMenu(null);
                    void listActions.act("fav", ids.length > 1 ? "toggle" : c.fav ? "remove" : "add", ids);
                  }}
                  title="F"
                >
                  {ids.length > 1 ? `Favourite on or off${many}` : c.fav ? "Remove from Favourites" : "Add to Favourites"}
                </button>
                <button
                  role="menuitem"
                  onClick={() => {
                    const r = new DOMRect(menu.x, menu.y, 0, 0);
                    setMenu(null);
                    listActions.pick(ids, r);
                  }}
                  title="L"
                >
                  Add to list…{many}
                </button>
                {onListPage && (
                  <>
                    <button
                      role="menuitem"
                      onClick={() => {
                        setMenu(null);
                        void listActions.act(lk, "remove", ids);
                      }}
                      title="Delete"
                    >
                      Remove from this list{many}
                    </button>
                    {!favPage && (
                      <>
                        <button
                          role="menuitem"
                          onClick={() => {
                            setMenu(null);
                            void listActions.act(lk, "top", ids);
                          }}
                        >
                          Move to top{many}
                        </button>
                        <button
                          role="menuitem"
                          onClick={() => {
                            setMenu(null);
                            void listActions.act(lk, "bottom", ids);
                          }}
                        >
                          Move to bottom{many}
                        </button>
                      </>
                    )}
                  </>
                )}
              </>
            );
          })()}
          {(() => {
            const w = items.items[indexOf.get(menu.id)!]?.work;
            return w && w.id !== workId ? (
              <button
                role="menuitem"
                className="menu-long"
                onClick={() => {
                  setMenu(null);
                  navigate(workHref(w.id));
                }}
                title={w.title}
              >
                Go to {w.title}
              </button>
            ) : null;
          })()}
        </div>
      )}
      <DropOverlay adding={panel} reading={reading} onSimilar={readPicture} onAdd={addDropped} onLink={linkDropped} />
      {panel && (
        <AddPanel
          progress={progress}
          onClose={closePanel}
          onStarted={() => setProgress((p) => (p && !p.update.running ? { ...p, update: { ...p.update, running: true, what: "update", phase: "import" } } : p))}
          onAsked={() => askProgress.current()}
          onShow={showAdded}
          onGuide={openGuide}
          toast={toast}
        />
      )}
      <AddNews open={panel} />
      {toastMsg && (
        <div className="toast" role="status">
          {toastMsg.m}
          {toastMsg.action && (
            <button
              className="toast-action"
              onClick={() => {
                setToastMsg(null);
                toastMsg.action!.run();
              }}
            >
              {toastMsg.action.label}
            </button>
          )}
        </div>
      )}
      <ValueFilters />
      {picker && <ListPicker ids={picker.ids} anchor={picker.anchor} onClose={closePicker} onToggle={pickerToggle} onCreate={pickerCreate} />}
      {keysOpen && (
        <Shortcuts
          onClose={() => setKeysOpen(false)}
          onGuide={() => {
            setKeysOpen(false);
            openGuide();
          }}
        />
      )}
      {closing && <CloseDialog running={closing} onClose={closeNow} onStay={() => setClosing(null)} />}
      {bulk && sel.size > 0 && (
        <BulkTags mode={bulk} ids={[...sel]} total={items.total} filter={bulkFilter} onDone={bulkDone} onClose={closeBulk} onFailed={tagsChanged} />
      )}
      <footer className="statusbar">
        <span className="status-text">
          {!health ? "Connecting…" : counts ? libraryLine(counts) || "No pictures yet" : counts === undefined ? "Counting the pictures…" : "Visual Library"}
          {health && health.schema !== health.latest_schema && " · The database needs an update: restart the library"}
          <AddLine progress={progress} running={updating} />
          <CopyLine />
          {sel.size > 0 && ` · ${sel.size.toLocaleString("en-US")} selected`}
          {showsGrid && items.loading && " · Loading…"}
        </span>
        <button className="link small" onClick={() => setKeysOpen(true)} title="Every key of the app">
          Keyboard shortcuts (?)
        </button>
      </footer>
    </div>
    </ListsCtx.Provider>
  );
}
