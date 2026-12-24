// Typed access to the library server (app/vislib/server.py). Every POST carries the
// X-Visual-Library header: the server refuses POSTs without it (other sites cannot add it).
import type { Group, PlaceKind, Things } from "./adding";

export type Card = {
  id: number;
  kind: string;
  source: string;
  title: string | null;
  w: number | null;
  h: number | null;
  thumb: string | null;
  color: string | null;
  work: { id: number; title: string; kind?: string | null } | null;
  broken: boolean;
  missing: boolean;
  not_here?: boolean; // its full-size file was left out of this copy on purpose: no loss
  low: boolean;
  page: number | null; // a book page's number (pages, spreads and the pictures cut from them)
  t: number | null; // a film still's time in seconds
  hidden: string | null; // why a page is not among the pictures (a book's Pages mode): split, spread, text_page, empty_page
  size?: [number, number] | null; // width and height in source pixels (the size quality grades on)
  origin?: string | null; // the item's Source tag value ("Artbook", "Folder", ...)
  folder?: string | null; // a folder picture's Folder tag value
  fav?: boolean; // in Favourites
  lists?: number[]; // the user's lists that hold it (ids)
};

// semantic: "" without search words; on, loading (the text model is starting: words only for now), idle or off
export type ItemsPage = { total: number; offset: number; limit: number; next: number | null; items: Card[]; ms: number; semantic?: string; meaning?: number; like?: string };

export type FacetValue = { value: string; count: number; selected: boolean; auto?: boolean }; // auto: mostly added automatically
export type Facet = { facet: string; values: FacetValue[]; more: number };
export type FacetGroup = { group: string; facets: Facet[] };
export type Work = { id: number; title: string; kind: string; year: number | null; count: number };
export type Facets = { groups: FacetGroup[]; sources: FacetValue[]; kinds: FacetValue[]; works: Work[]; text_pages?: number; ms: number };

// origin: manual (added by the user), auto (a stage, may be wrong) or source; origins: every row
// behind it; locked: Source, Format, Quality, Collection and Folder come from the files
export type Tag = { facet: string; value: string; group: string; origin: string; origins?: string[]; locked?: boolean };
export type RemovedTag = { facet: string; value: string; group: string; was: string | null }; // was: the origins it hides
export type Swatch = { hex: string; weight: number };
export type Detail = Card & {
  width: number | null;
  height: number | null;
  created_at: string;
  timestamp_s: number | null;
  page_no: number | null;
  meta: Record<string, unknown> | null;
  tags: Tag[];
  removed_tags?: RemovedTag[]; // tags the user removed: restorable
  texts: { kind: string; origin: string; text: string }[];
  credits: { role: string; name: string }[];
  section: string | null;
  dpi: number | null;
  palette: Swatch[];
  work:
    | (Card["work"] & {
        kind: string;
        year: number | null;
        series: string | null;
        full_title?: string;
        author?: string | null;
        cover?: { id: number; thumb: string | null; w: number | null; h: number | null } | null;
        credits: { role: string; name: string; facet?: string | null }[];
        items: number; // its pictures, as its page counts them
      })
    | null;
  file: { name: string; path: string; size: number; status: string; imported_at: string; type: string; format?: string; url: string; book_url?: string; page_url?: string; problem?: string | null } | null; // problem: why a damaged file cannot be shown
  book: BookContext | null; // where a book page, spread or picture lies in its book
  also_in: { id: number; source: string; title: string | null; thumb: string | null; where?: string }[]; // the same picture elsewhere
  evolution: (Card & { stage: string; page_no: number | null })[];
  stages: Record<string, string>;
  favorite?: boolean; // in Favourites
  in_lists?: { id: number; name: string; color: string }[]; // the user's lists that hold it, in their order
};

export type PageLink = { id: number; n: number; thumb?: string | null };
export type BookContext = {
  id: number; // the book (its review screen)
  work_id: number | null; // its work page
  title: string;
  page_total: number;
  pages: [number, number] | null; // the page numbers this page or spread covers
  prev_page: PageLink | null;
  next_page: PageLink | null;
  sections: { name: string; page: number; id: number }[];
  spread_pages?: PageLink[];
  parent?: { id: number; kind: string; pages: [number, number] | null; w: number | null; h: number | null; thumb: string | null };
  bbox?: [number, number, number, number] | null; // the picture on its page, as fractions
  pictures_total: number;
  picture_index: number | null;
  pictures: { id: number; box: [number, number, number, number]; thumb: string | null }[];
};

export type StageQueue = {
  queued: number;
  running: number;
  done: number;
  failed: number;
  cancelled: number;
  version: string;
  per_min: number | null;
  eta_min: number | null;
  optional?: boolean; // an opt-in stage (descriptions): not "processing" while it only waits
};

// the description run's state: it runs apart from Update, in the background
export type DescriptionState =
  | "running"
  | "pausing"
  | "paused" // by the user: only Resume (or vl caption run) continues
  | "waiting_update"
  | "waiting_gpu"
  | "waiting_disk"
  | "starting"
  | "waiting_app"
  | "done"
  | "off"
  | "model_problem" // the description model would not start or died: needs a repair
  | "error"; // the last run failed; the app tries again later

export type Descriptions = {
  state?: DescriptionState;
  state_text?: string;
  reason?: string | null; // why, for off, model_problem, error, waiting_gpu, waiting_disk
  retry_in_s?: number | null; // the app tries again in this many seconds
  auto?: boolean; // the app describes pictures by itself while it is open
  running: boolean; // a description run is going (in any phase)
  model_loaded?: boolean; // its model is on the GPU now
  paused: boolean; // the user's pause
  queued?: number;
  described?: number;
  pictures?: number;
  left?: number;
  failed?: number;
  percent?: number;
  per_min?: number | null;
  eta_min?: number | null;
};

export type UpdateState = {
  running: boolean;
  what?: "update" | "add" | null; // an Update of the watched folders, or files added in the app
  batch?: string | null; // that add
  waiting?: number; // adds and updates that wait for their turn
  phase?: string;
  started_at?: string;
  finished_at?: string | null;
  import?: Record<string, unknown> | null;
  ingest?: Record<string, unknown> | null;
  error?: string | null;
};

export type Progress = {
  update: UpdateState;
  queue: Record<string, StageQueue>;
  eta_min: number | null;
  runner: { pid?: number } | null;
  last_import: { started_at: string; finished_at: string | null; mode: string; counts_json?: string } | null;
  descriptions?: Descriptions; // the description run, reported apart from the queue
  // what an import does: machine.toml's mode and the watch folders that differ from it, by name
  import?: { mode: "copy" | "move"; other: { copy: string[]; move: string[] } } | null;
};

export type Stats = {
  sources: Record<string, { files: number; gb: number }>;
  items: Record<string, number>;
  shown?: { source: string | null; type: string | null; source_kind: string; kind: string; shown: number; hidden: number }[];
  hidden_reasons?: Record<string, number>;
  works: Record<string, number>;
  flags: Record<string, number>;
  book_notes?: { id?: number; work_id?: number | null; title: string; note: string }[];
  disk_gb: Record<string, number>;
  import_mode: string;
  age_s: number;
  refreshing?: boolean; // older numbers served while newer ones are counted
};

/** Set on a copy of the library on a drive. */
export type CopyMark = { label: string; name: string; made_at: string | null; updated_at?: string | null; left_out: string[]; state: string };
export type Question = { what: string; text: string; choices: { id: string; title: string; note: string }[] };
export type Notice = { id: string; text: string; action: { title: string; post: string } | null };

export type Health = {
  ok?: boolean; // false: its data cannot be read at the moment
  app: string;
  version: string;
  schema: number;
  latest_schema: number;
  thumb_size?: number;
  // which library this is and where
  root?: string;
  library_id?: string;
  build?: string; // another one after every change of this page
  drive?: { kind: string; name: string };
  copy?: CopyMark | null;
  question?: Question | null;
  notice?: Notice | null;
  disk?: { state: string; text: string };
};

/** GET /api/counts: what is in the library. */
export type Counts = { items: number; pictures?: number; works?: Record<string, number> };

export class ApiError extends Error {
  status: number;
  data: unknown; // the whole answer, when there is more in it than the sentence
  constructor(status: number, message: string, data: unknown = null) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

/** What went wrong, as one sentence to show. */
export const errorText = (e: unknown): string => (e instanceof Error ? e.message : String(e));
export const NO_ANSWER = "The library does not answer. Is it still running?";

let lost: () => void = () => undefined;
/** `f` runs whenever the library gives no answer at all (library.ts then finds out whether it is gone). */
export function onLost(f: () => void): void {
  lost = f;
}

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  let r: Response;
  try {
    r = await fetch(url, init);
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    lost();
    throw new ApiError(0, NO_ANSWER);
  }
  let body: unknown = null;
  try {
    body = await r.json();
  } catch (e) {
    if ((e as Error).name === "AbortError" || init?.signal?.aborted) throw e; // aborted while reading
    /* not JSON */
  }
  if (!r.ok) {
    const msg = (body as { error?: string } | null)?.error || `HTTP ${r.status}`;
    throw new ApiError(r.status, msg, body);
  }
  return body as T;
}

export function get<T>(url: string, signal?: AbortSignal): Promise<T> {
  return call<T>(url, { signal, headers: { Accept: "application/json" } });
}

export function post<T>(url: string): Promise<T> {
  return call<T>(url, { method: "POST", headers: { "X-Visual-Library": "1", Accept: "application/json" } });
}

/** A file as the request body (a dropped or pasted picture). */
export function postFile<T>(url: string, file: Blob): Promise<T> {
  return call<T>(url, {
    method: "POST",
    headers: { "X-Visual-Library": "1", Accept: "application/json", "Content-Type": file.type || "application/octet-stream" },
    body: file,
  });
}

export function postJson<T>(url: string, body: unknown, method = "POST"): Promise<T> {
  return call<T>(url, {
    method,
    headers: { "X-Visual-Library": "1", Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// ---- book review screen

export type Box = [number, number, number, number]; // x, y, w, h as fractions of the page or spread

export type ReviewCounts = {
  pages: number;
  kept: number;
  text_pages: number;
  empty_pages: number;
  skipped: number;
  spreads: number;
  regions: number;
  shown: number;
};

export type ReviewBook = ReviewCounts & {
  id: number;
  title: string;
  format: string | null;
  source: string | null;
  broken: boolean;
  problem?: string | null; // why it is damaged, in words
  accepted: string | null;
  changes: number;
  work_id?: number | null;
  cover?: { id: number; thumb: string | null } | null;
};

export type ItemChoice = { mode?: "page_only" | "skip"; boxes?: Box[]; drop?: Box[] };

export type ReviewRegion = { id: number; key: string; box: Box; hidden: boolean; reason: string | null; thumb: string | null };

export type ReviewPage = {
  id: number;
  n: number;
  w: number;
  h: number;
  class: string | null;
  hidden: boolean;
  reason: string | null;
  spread: string | null;
  sketch_sheet: boolean;
  decision: ItemChoice;
  regions: ReviewRegion[];
  thumb: string | null;
  image: string;
};

export type ReviewSpread = {
  id: number;
  key: string;
  left: number;
  right: number;
  w: number;
  h: number;
  hidden: boolean;
  reason: string | null;
  decision: ItemChoice;
  regions: ReviewRegion[];
  thumb: string | null;
  image: string;
};

export type BookReview = {
  id: number;
  title: string;
  format: string | null;
  source: string | null;
  problem?: string | null; // why it is damaged, in words
  decision: { accepted?: string; reference?: boolean; text_pages?: string };
  counts: ReviewCounts;
  pages: ReviewPage[];
  spreads: ReviewSpread[];
  pairs: Record<string, boolean>;
  possible: { left: number; right: number; score: number }[];
  evolution: { a: number; b: number; a_page: number | null; b_page: number | null; score: number }[];
  groups: { id: number; stage: string | null }[][];
  pending: number;
  due: number;
  needs_update: boolean;
  work_id?: number | null;
  cover?: { id: number; thumb: string | null } | null;
};

// ---- catalogue

export type WorkCard = {
  id: number | null; // null: a folder (its name is its address)
  kind: string; // book, film, series, game, folder
  title: string;
  full_title?: string;
  name?: string; // a folder's name
  facet?: string; // a folder's tag facet: Folder or Collection
  collection?: string | null;
  author: string | null;
  year: number | null;
  credit: string | null;
  group: string; // artbook, reference, film, series, game, folder, collection
  format: string | null;
  counts: { pictures: number; pages?: number; spreads?: number; stills?: number; screens?: number; videos?: number };
  cover: { id: number; thumb: string | null; w: number | null; h: number | null } | null;
  added_at: string | null;
  book_item?: number | null;
  broken?: boolean;
  note?: string | null; // why this book's pages cannot be shown, and what to do
};

export type ShelfData = { shelf: string; works: WorkCard[]; ms: number };

export type WorkHead = WorkCard & {
  shelf: string | null;
  sort: string; // the work's own order: page, time, category, new
  credits?: { role: string; name: string; facet: string | null }[];
  sections?: { facet: string; values: { value: string; count: number }[] } | null;
  tag?: string; // a folder's own filter
};

// the names of things live in one table for every screen
export { KIND_LABELS, KIND_NAMES, SOURCE_LABELS } from "./labels";

// ---- tag editing

export type TagFacet = { facet: string; group: string; single: boolean; closed: boolean };
export type TagFacets = { facets: TagFacet[]; free: string; max_value: number; last: { change: string; label: string } | null };
export type TagValue = { facet: string; value: string; count: number; single: boolean };
export type TagAction = "add" | "remove" | "restore";
// change: the id to undo it with (null: nothing changed); label: what happened, for the toast
/** partial: the change stopped part way; the saved part is in `change` (undoable) and `error` says so */
export type TagResult = { changed: number; pictures: number; change: string | null; label: string; facet: string; value: string; ms: number; partial?: boolean; error?: string };
export type ItemTagResult = TagResult & { tags: Tag[]; removed_tags: RemovedTag[] };

export const tagFacets = (signal?: AbortSignal) => get<TagFacets>("/api/tags/facets", signal);

export function tagValues(facet: string, q: string, signal?: AbortSignal, limit = 12): Promise<{ values: TagValue[] }> {
  const p = new URLSearchParams({ q, limit: String(limit) });
  if (facet) p.set("facet", facet);
  return get<{ values: TagValue[] }>(`/api/tags/values?${p}`, signal);
}

export const changeItemTag = (id: number, facet: string, value: string, action: TagAction = "add") =>
  postJson<ItemTagResult>(`/api/items/${id}/tags`, { facet, value, action });

/** Many pictures: their ids, or every result of the grid's filter (its query string) with the count the user saw. */
export const bulkTags = (body: { facet: string; value: string; action: TagAction; ids?: number[]; filter?: string; expect?: number }) =>
  postJson<TagResult>("/api/tags/bulk", body);

export const undoTags = (change: string) => postJson<{ undone: string; label: string; pictures: number }>("/api/tags/undo", { change });

// ---- own lists and Favourites

export type ListKey = number | "fav";
export type Cover = { id: number; thumb: string | null; w: number | null; h: number | null } | null;
export type ListInfo = { id: number; name: string; color: string; position: number; count: number; hidden: number; cover: Cover; created_at?: string };
export type ListsData = { lists: ListInfo[]; fav: { count: number; hidden: number; cover: Cover }; last: { change: string; label: string } | null };
/** patch: pictures that came into a list or left it (the grid's tiles follow without a reload) */
export type ListPatch = { list: ListKey; add: number[]; remove: number[] };
export type ListResult = {
  change: string | null;
  label: string;
  patch: ListPatch[];
  action?: string; // what a toggle did: add or remove
  list?: ListKey;
  id?: number; // a new or changed list
  name?: string;
  color?: string;
  added?: number;
  already?: number;
  removed?: number;
  partial?: boolean;
  error?: string;
};
export type ListUndo = { undone: string; label: string; patch: ListPatch[]; lists: boolean; moved?: (string | number)[] };
export type Membership = { total: number; fav: number; lists: Record<string, number> };
export type ListAction = "add" | "remove" | "toggle" | "top" | "bottom";

export const getLists = (signal?: AbortSignal) => get<ListsData>("/api/lists", signal);
export const createList = (name: string, ids?: number[], color?: string) => postJson<ListResult>("/api/lists", { name, ids, color });
export const editList = (id: number, body: { name?: string; color?: string }) => postJson<ListResult>(`/api/lists/${id}`, body, "PATCH");
export const deleteList = (id: number) => postJson<ListResult>(`/api/lists/${id}`, {}, "DELETE");
export const orderLists = (ids: number[], moved?: number) => postJson<ListResult>("/api/lists/order", { ids, moved });
export const changeList = (key: ListKey, action: ListAction, ids: number[]) =>
  key === "fav" ? postJson<ListResult>("/api/favorites", { action, ids }) : postJson<ListResult>(`/api/lists/${key}/items`, { action, ids });
export const listMembership = (ids: number[]) => postJson<Membership>("/api/lists/membership", { ids });
export const undoLists = (change: string) => postJson<ListUndo>("/api/lists/undo", { change });

// ---- adding files from anywhere, watched folders

export type NameReason = { name: string; reason: string; kept?: boolean }; // kept: in the library all the same, but it has a problem (damaged, a password, a Kindle book)
export type AddState = "open" | "interrupted" | "queued" | "importing" | "processing" | "done";
export type AddResult = {
  added: Things;
  already: number;
  already_names?: string[];
  failed: NameReason[];
  failed_total?: number;
  error?: string | null;
  limit?: SizeLimit | null; // it stopped at the library's own size limit
};
export type AddBatch = {
  id: string; // begins with its date and time (batchDate)
  state: AddState;
  created_at: string;
  finished_at: string | null;
  files: number; // data files (a picture's .json) are counted here and in received, not in counts
  bytes: number;
  received: number;
  received_bytes: number;
  counts: Things;
  groups: Group[];
  known?: { kind: string; pictures: number; videos?: number; text: string }[]; // sorted in by title
  skipped: NameReason[];
  skipped_total: number;
  result: AddResult | null;
  label?: string | null; // an add the library made itself ("Brought back from E:")
};
/** `folders`, `titles`: the names that are there already. */
export type AddInfo = {
  batches: AddBatch[];
  folders: string[];
  titles: { films: string[]; games: string[] };
  default_folder: string;
  max_files: number;
  free_bytes?: number;
  floor_bytes?: number;
};
export type AddFile = { path: string; size: number; mtime: number };
/** Per file: whether it is taken. A reason of null: a system file, left out without a word. */
export type AddAnswer = { batch: AddBatch; files: { n: number; ok: boolean; what?: "picture" | "video" | "book" | "data"; reason?: string | null }[] };

export const getAdds = (signal?: AbortSignal) => get<AddInfo>("/api/add", signal);
export const openAdd = (files: AddFile[]) => postJson<AddAnswer>("/api/add", { files });
export const startAdd = (id: string, folders: Record<string, string>, kinds: Record<string, PlaceKind>) =>
  postJson<AddBatch>(`/api/add/${id}/start`, { folders, kinds });
export const dropAdd = (id: string) => postJson<{ ok: boolean }>(`/api/add/${id}`, {}, "DELETE");

const LARGE = 16 * 1024 * 1024; // from here on the bytes on their way are shown

/** Copies one file into the library. `sent`: the bytes that have gone out so far (large files only). */
export function putAddFile(id: string, n: number, file: File, signal: AbortSignal, sent: (bytes: number) => void): Promise<unknown> {
  const url = `/api/add/${id}/files/${n}`;
  const headers = { "X-Visual-Library": "1", Accept: "application/json", "Content-Type": "application/octet-stream" };
  if (file.size < LARGE) return call(url, { method: "PUT", headers, body: file, signal });
  return new Promise((ok, no) => {
    const x = new XMLHttpRequest(); // fetch tells nothing about an upload under way
    const stop = () => x.abort();
    const end = (f: () => void) => {
      signal.removeEventListener("abort", stop);
      f();
    };
    x.open("PUT", url);
    for (const [k, v] of Object.entries(headers)) x.setRequestHeader(k, v);
    x.upload.onprogress = (e) => sent(e.loaded);
    x.onload = () =>
      end(() => {
        let body: { error?: string } | null = null;
        try {
          body = JSON.parse(x.responseText);
        } catch {
          /* not JSON */
        }
        if (x.status >= 200 && x.status < 300) ok(body);
        else no(new ApiError(x.status, body?.error || `HTTP ${x.status}`, body));
      });
    x.onerror = () =>
      end(() => {
        lost();
        no(new ApiError(0, NO_ANSWER));
      });
    x.onabort = () => end(() => no(new DOMException("Cancelled", "AbortError")));
    if (signal.aborted) return no(new DOMException("Cancelled", "AbortError"));
    signal.addEventListener("abort", stop);
    x.send(file);
  });
}

export type WatchFolder = {
  id: string;
  kind: string; // books, films, games, folders or auto
  what: string; // what it holds, in words
  label: string; // "Downloads › Visual Library"
  path: string;
  folder: string | null; // where its pictures go under Folders
  mode: "move" | "copy";
  exists: boolean;
  new_files: number | null; // null: still counting
  own?: boolean; // the user's own folder: always copied
};
export type WatchUndo = { path: string; folder?: string | null; kind?: string; mode?: string };
export type WatchData = { folders: WatchFolder[]; error: string | null };

export const getWatch = (signal?: AbortSignal) => get<WatchData>("/api/watch", signal);
export const addWatch = (w: WatchUndo) => postJson<WatchFolder>("/api/watch", w);
export const removeWatch = (id: string) => postJson<{ ok: boolean; undo: WatchUndo }>(`/api/watch/${id}`, {}, "DELETE");

export type FolderLink = { name: string; path: string };
/** One folder of this computer, as the app's own folder chooser shows it (path null: the start). */
export type FolderView = {
  path: string | null;
  crumbs: FolderLink[];
  parent: string | null;
  places: FolderLink[];
  folders: FolderLink[];
  more: number; // folders left out of a very long list
  counts: (Things & { at_least: boolean }) | null; // null: not counted (yet)
  looks_like: { kind: string; text: string } | null;
  problem: string | null; // why it cannot be watched
};

/** `count` false: answers at once, without counting what is in the folder. */
export const getFolder = (path: string, count: boolean, signal?: AbortSignal) =>
  get<FolderView>(`/api/folders?${new URLSearchParams({ path, ...(count ? {} : { count: "false" }) })}`, signal);

// ---- Getting started

/** One of the two downloads: what it is for, how much of it is here, and what is in the way. */
export type GuidePart = {
  id: "search" | "descriptions";
  title: string;
  text: string;
  bytes: number; // the whole download
  recommended: boolean;
  state: "missing" | "waiting" | "downloading" | "ready" | "failed";
  done: number; // bytes that are here
  problem: string | null; // why it cannot be had on this PC
  error: string | null; // how the last try ended
};
export type Guide = {
  empty: boolean; // nothing is in the library yet
  samples: { pictures: number; videos: number; books: number; bytes: number; state: "none" | "adding" | "some" | "all"; ids: number[] };
  parts: GuidePart[];
  card: { name: string; memory_gb: number } | null; // the graphics card the library can use
  is_copy: boolean;
};

export const getGuide = (signal?: AbortSignal) => get<Guide>("/api/guide", signal);
export const addSamples = () => post<{ batch: string }>("/api/guide/samples");
export const startPart = (id: GuidePart["id"]) => post<Guide>(`/api/guide/parts/${id}`);
export const stopPart = (id: GuidePart["id"]) => postJson<Guide>(`/api/guide/parts/${id}`, {}, "DELETE");

// ---- the library as a whole

/** What the library may take on this PC, and the next round limit that lets these files in. */
export type SizeLimit = { now_gb: number; suggest_gb: number };
export type Disk = {
  parts: { id: string; title: string; note: string; bytes: number }[];
  total: number;
  room: { state: "ok" | "low" | "full"; text: string; free: number; floor: number };
  can_clear: number;
  limit: number; // bytes
  most_gb: number; // the largest limit this drive can give
};
export type Closing = { running: { what: string; text: string }[]; eject: string | null };

export const getPrefs = () => get<{ prefs: Record<string, string> }>("/api/prefs");
export const putPrefs = (prefs: Record<string, string>) => postJson<{ ok: boolean }>("/api/prefs", { prefs }, "PUT");
export const getDisk = (signal?: AbortSignal) => get<Disk>("/api/disk", signal);
export const clearDisk = () => post<{ freed: number; in_use: number; text: string }>("/api/disk/clear");
export const allowDisk = (gb: number) => postJson<{ limit_gb: number; text: string }>("/api/disk/limit", { gb });
export const getClosing = () => get<Closing>("/api/closing");
export const shutDown = () => post<{ eject: string | null }>("/api/shutdown");
/** A refusal by the size limit, when a larger one is what helps. */
export const limitOf = (e: unknown): SizeLimit | null => (e instanceof ApiError ? (e.data as { limit?: SizeLimit } | null)?.limit || null : null);

// ---- a copy of the library on a drive

export type DriveCopy = {
  folder: string;
  made_at: string | null;
  updated_at?: string | null;
  state: "ready" | "unfinished";
  left_out: string[];
  open: boolean; // somebody has it open now
  changes: number | null; // made there and not here yet; null: not known (yet)
};
export type Drive = {
  root: string;
  name: string; // "SanDisk Ultra (E:)"
  what: string; // USB drive, Memory card, Disk, Network, CD
  format: string;
  size: number;
  free: number;
  ok: boolean;
  problem: string | null;
  warning: string | null;
  copies: DriveCopy[];
  suggest: string; // where a copy goes on it
};
export type CopyReport = {
  lines?: string[];
  both_sides?: string[];
  both_sides_total?: number;
  waiting?: string[];
  waiting_total?: number;
  backup?: string | null;
};
export type CopyJob = {
  kind: "copy" | "update" | "move" | "bring_back" | "check";
  folder: string;
  state: "queued" | "running" | "stopping" | "stopped" | "done" | "failed";
  phase: string;
  files_done: number;
  files: number;
  bytes_done: number;
  bytes: number;
  name: string;
  mb_s: number | null;
  seconds_left: number | null;
  error: string | null;
  text: string;
  report: CopyReport | null;
  finished_at?: string | null;
};
export type DrivesNow = { drives: Drive[]; job: CopyJob | null; is_copy: boolean };
export type PlanPart = { id: string; title: string; why: string; choice: "always" | "on" | "off"; bytes: number; bytes_there: number; files: number; left_files: number; left_bytes: number };
export type CopyChanges = CopyReport & { changes: number; files: number; file_bytes: number; readable: boolean };
export type CopyPlan = {
  folder: string;
  mode: "new" | "go_on" | "update";
  problem: string | null;
  warning: string | null;
  parts: PlanPart[];
  needed: number;
  free: number;
  fits: boolean;
  keeps_free: number;
  hint: string | null; // what to leave out so that it fits
  minutes: [number, number];
  about: string; // "on a USB flash drive"
  ntfs_saves: number;
  changes: CopyChanges | null;
};
/** A copy that is plugged in and has changes that are not here yet. */
export type CopyWaiting = { folder: string; name: string; changes: number };

export const getDrives = (signal?: AbortSignal) => get<DrivesNow>("/api/drives", signal);
export const getCopies = () => get<{ copies: CopyWaiting[]; looking: boolean }>("/api/copies");
export const getPlan = (folder: string, w: { with: string[]; without: string[]; move: boolean }, signal?: AbortSignal) =>
  get<CopyPlan>(`/api/copy/plan?${new URLSearchParams({ folder, with: w.with.join(","), without: w.without.join(","), ...(w.move ? { move: "true" } : {}) })}`, signal);
export const startCopy = (w: { folder: string; with: string[]; without: string[]; move: boolean; discard_changes: boolean }) => postJson<CopyJob>("/api/copy/start", w);
export const bringBack = (folder: string) => postJson<CopyJob>("/api/copy/bring-back", { folder });
export const stopCopy = () => post<{ job: CopyJob | null }>("/api/copy/stop");
export const dismissCopy = () => post<{ job: CopyJob | null }>("/api/copy/dismiss");
/** Only on a copy, when its main library is gone for good: it takes its place. */
export const makeMain = () => postJson<{ ok: boolean }>("/api/library/main", {});
export const openCopy = (folder: string) => postJson<{ ok: boolean }>("/api/copy/open", { folder });
