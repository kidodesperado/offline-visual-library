// The address bar is the state: page, filters, sort and the open item live in the URL, so
// reload, Back/Forward, bookmarks and `vl screenshot /item/5?tag=...` all show the same view.
import { useEffect, useState, useSyncExternalStore } from "react";
import { BATCH_RE } from "./adding";

export type Query = {
  q: string;
  tag: string[];
  source: string[];
  kind: string[];
  work: number | null;
  color: string[];
  sort: string;
  seed: number;
  textpages: boolean; // also show book pages hidden as text pages
  like: string; // find similar: an item id, or "img-…" for a dropped or pasted picture
  pages: boolean; // a book's Pages mode: every page, hidden ones too
  near: string; // colour closeness: loose, close (the default) or exact
  list: string; // one of the user's lists: its id, or "fav"; "" the whole library
  batch: string; // what one add brought in: its id; "" everything
};

export const LIKE_RE = /^(?:[1-9][0-9]{0,8}|img-[0-9a-f]{16})$/;

// the catalogue: shelves of books, films, games and folders, and a page per work
export type Shelf = "books" | "films" | "games" | "folders";
export const SHELVES: Shelf[] = ["books", "films", "games", "folders"];

export type Route = {
  page: "grid" | "item" | "stats" | "review" | "shelf" | "work" | "folder" | "list" | "lists" | "drive" | "guide";
  itemId: number | null; // the item (item page), the book (review page) or the work (work page)
  shelf: Shelf | null;
  folder: string | null;
  query: Query;
};

export const EMPTY: Query = { q: "", tag: [], source: [], kind: [], work: null, color: [], sort: "new", seed: 0, textpages: false, like: "", pages: false, near: "close", list: "", batch: "" };
export const LIST_RE = /^(?:fav|[1-9][0-9]{0,15})$/;
const NEAR = ["loose", "close", "exact"];

/** On a work page the work's own order is the default (sort=work); a folder's is the grid's; a list's is My order (sort=list). */
const isWorkPath = (path: string) => /^\/work\//.test(path);
const isListPath = (path: string) => /^\/list\//.test(path);

function subscribe(cb: () => void): () => void {
  window.addEventListener("popstate", cb);
  window.addEventListener("vl-navigate", cb);
  return () => {
    window.removeEventListener("popstate", cb);
    window.removeEventListener("vl-navigate", cb);
  };
}

const snapshot = () => window.location.pathname + window.location.search;

export function parse(href: string): Route {
  const u = new URL(href, window.location.origin);
  const p = u.searchParams;
  const workRaw = p.get("work");
  const query: Query = {
    q: p.get("q") || "",
    tag: p.getAll("tag"),
    source: p.getAll("source"),
    kind: p.getAll("kind"),
    work: workRaw && /^\d+$/.test(workRaw) ? Number(workRaw) : null,
    color: p.getAll("color").filter((c) => /^#?[0-9a-fA-F]{6}$/.test(c)).map((c) => (c.startsWith("#") ? c : "#" + c)),
    sort: p.get("sort") || pageSort(u.pathname, !!(p.get("q") || "").trim() || LIKE_RE.test(p.get("like") || "")),
    seed: Number(p.get("seed") || 0) || 0,
    textpages: p.get("textpages") === "1",
    like: LIKE_RE.test(p.get("like") || "") ? p.get("like")! : "",
    pages: p.get("pages") === "1",
    near: NEAR.includes(p.get("near") || "") ? p.get("near")! : "close",
    list: LIST_RE.test(p.get("list") || "") ? p.get("list")! : "",
    batch: BATCH_RE.test(p.get("batch") || "") ? p.get("batch")! : "",
  };
  const base = { itemId: null, shelf: null, folder: null, query };
  const m = u.pathname.match(/^\/item\/(\d+)\/?$/);
  if (m) return { ...base, page: "item", itemId: Number(m[1]) };
  if (/^\/stats\/?$/.test(u.pathname)) return { ...base, page: "stats" };
  if (/^\/drive\/?$/.test(u.pathname)) return { ...base, page: "drive" }; // "Copy to a drive"
  if (/^\/guide\/?$/.test(u.pathname)) return { ...base, page: "guide" }; // "Getting started"
  const r = u.pathname.match(/^\/review(?:\/(\d+))?\/?$/); // the book review screen; itemId = the book
  if (r) return { ...base, page: "review", itemId: r[1] ? Number(r[1]) : null };
  const s = u.pathname.match(/^\/(books|films|games|folders)\/?$/);
  if (s) return { ...base, page: "shelf", shelf: s[1] as Shelf };
  const w = u.pathname.match(/^\/work\/(\d+)\/?$/);
  if (w) return { ...base, page: "work", itemId: Number(w[1]) };
  const l = u.pathname.match(/^\/list\/([^/]+)\/?$/); // a list's page: /list/12, Favourites /list/fav
  if (l) return { ...base, page: "list", query: { ...query, list: LIST_RE.test(l[1]) ? l[1] : "0" } };
  if (/^\/lists\/?$/.test(u.pathname)) return { ...base, page: "lists" };
  const f = u.pathname.match(/^\/folder\/([^/]+)\/?$/);
  if (f) {
    let name = f[1];
    try {
      name = decodeURIComponent(f[1]);
    } catch {
      /* a broken address: the name as it is */
    }
    return { ...base, page: "folder", folder: name };
  }
  return { ...base, page: "grid" };
}

/** The sort a page shows without a sort=: best match while searching (words or find similar),
 * else the grid's newest first, or a work's own order on its page. */
export function pageSort(path: string, searching: boolean): string {
  return searching ? "relevance" : isWorkPath(path) ? "work" : isListPath(path) ? "list" : "new";
}

/** `defaultSort`: the sort the page shows without a sort= (the grid: newest first; a work: its own order). */
export function queryString(q: Query, defaultSort = "new"): string {
  if (q.q.trim() || q.like) defaultSort = "relevance"; // a search lists its best matches first
  const p = new URLSearchParams();
  if (q.q.trim()) p.set("q", q.q.trim());
  q.tag.forEach((t) => p.append("tag", t));
  q.source.forEach((s) => p.append("source", s));
  q.kind.forEach((k) => p.append("kind", k));
  if (q.work !== null) p.set("work", String(q.work));
  q.color.forEach((c) => p.append("color", c));
  if (q.textpages) p.set("textpages", "1");
  if (q.like) p.set("like", q.like);
  if (q.pages) p.set("pages", "1");
  if (q.color.length && q.near !== "close") p.set("near", q.near);
  if (q.list) p.set("list", q.list);
  if (q.batch) p.set("batch", q.batch);
  if (q.sort && q.sort !== defaultSort) p.set("sort", q.sort);
  if (q.sort === "random" && q.seed) p.set("seed", String(q.seed));
  const s = p.toString();
  return s ? "?" + s : "";
}

/** A work page's address: its own filters only (the work itself is in the path). */
export function workHref(workId: number, query: Query = { ...EMPTY, sort: "work" }): string {
  return `/work/${workId}` + queryString({ ...query, work: null }, "work");
}

/** A folder page's address; `tag` is the folder's own filter (Folder:name), left out of the address. */
export function folderHref(name: string, query: Query = EMPTY, tag = ""): string {
  return `/folder/${encodeURIComponent(name)}` + queryString({ ...query, work: null, pages: false, tag: query.tag.filter((t) => t !== tag) });
}

/** A list's page: its own filters only (the list itself is in the path). */
export function listHref(list: string, query: Query = { ...EMPTY, sort: "list" }): string {
  return `/list/${list}` + queryString({ ...query, list: "", work: query.work, pages: false }, "list");
}

export function href(page: Route["page"], query: Query, itemId?: number | null): string {
  const path =
    page === "item" && itemId
      ? `/item/${itemId}`
      : page === "stats"
        ? "/stats"
        : page === "review"
          ? (itemId ? `/review/${itemId}` : "/review")
          : "/";
  return path + queryString(query);
}

/** `state` marks entries: {fromGrid: true} on a viewer opened from the grid, so closing it is Back. */
export function navigate(to: string, replace = false, state: unknown = null): void {
  if (to === snapshot()) return;
  if (replace) window.history.replaceState(state, "", to);
  else window.history.pushState(state, "", to);
  window.dispatchEvent(new Event("vl-navigate"));
}

export function useRoute(): Route {
  const s = useSyncExternalStore(subscribe, snapshot);
  const [route, setRoute] = useState(() => parse(s));
  useEffect(() => setRoute(parse(s)), [s]);
  return route;
}

/** The API's filter parameters for a query (the same names the server takes). */
export function apiParams(q: Query): URLSearchParams {
  const p = new URLSearchParams();
  if (q.q.trim()) p.set("q", q.q.trim());
  q.tag.forEach((t) => p.append("tag", t));
  q.source.forEach((s) => p.append("source", s));
  q.kind.forEach((k) => p.append("kind", k));
  if (q.work !== null) p.set("work", String(q.work));
  q.color.forEach((c) => p.append("color", c));
  if (q.textpages) p.set("textpages", "1");
  if (q.like) p.set("like", q.like);
  if (q.pages) p.set("pages", "1");
  if (q.color.length && q.near !== "close") p.set("near", q.near);
  if (q.list) p.set("list", q.list);
  if (q.batch) p.set("batch", q.batch);
  return p;
}

export function filterCount(q: Query): number {
  return (q.q.trim() ? 1 : 0) + q.tag.length + q.source.length + q.kind.length + (q.work !== null ? 1 : 0) + q.color.length + (q.textpages ? 1 : 0) + (q.like ? 1 : 0) + (q.batch ? 1 : 0);
}

/** The filters a user added (a work page's own work, folder and mode are not among them). */
export function userFilterCount(q: Query, baseTag = ""): number {
  return filterCount({ ...q, work: null, tag: q.tag.filter((t) => t !== baseTag) });
}

export function toggle(list: string[], v: string): string[] {
  return list.includes(v) ? list.filter((x) => x !== v) : [...list, v];
}
