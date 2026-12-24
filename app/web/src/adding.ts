// Words and sums for adding files: what was chosen, how far it is and what came of
// it. Plain functions with no imports, so the tests can run them in Node (app/tests/test_web.py).

export type Things = { pictures: number; videos: number; books: number };

/** An add's id: when it began (local time) and a few letters, "20261222-140503-3fa9". */
export const BATCH_RE = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})-[0-9a-z]{2,16}$/;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const num = (n: number) => n.toLocaleString("en-US");

/** "1 picture", "1,240 pictures". */
export function count(n: number, one: string): string {
  return `${num(n)} ${one}${n === 1 ? "" : "s"}`;
}

/** What there is, without the zeros: ["24 pictures", "2 books"]. */
export function things(c: Things): string[] {
  const all: [number, string][] = [
    [c.pictures, "picture"],
    [c.videos, "video"],
    [c.books, "book"],
  ];
  return all.filter(([n]) => n > 0).map(([n, one]) => count(n, one));
}

export function thingCount(c: Things): number {
  return c.pictures + c.videos + c.books;
}

/** "a", "a and b", "a, b and c". */
export function andList(list: string[]): string {
  return list.length < 2 ? list.join("") : `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`;
}

/** A size as Windows counts it: "820 KB", "3.4 MB", "640 MB", "1.4 GB". */
export function sizeText(bytes: number): string {
  const kb = bytes / 1024;
  if (kb < 1000) return `${bytes > 0 ? Math.max(1, Math.round(kb)) : 0} KB`;
  const [n, unit] = kb / 1024 < 1000 ? [kb / 1024, "MB"] : [kb / 1024 / 1024, "GB"];
  return `${n < 10 || (unit === "GB" && n < 100) ? n.toFixed(1).replace(/\.0$/, "") : num(Math.round(n))} ${unit}`;
}

/** When an add began, from its id: "22 Dec, 14:05" (with the year when it is not this one). */
export function batchDate(id: string, thisYear = new Date().getFullYear()): string {
  const m = BATCH_RE.exec(id);
  if (!m) return "";
  return `${Number(m[3])} ${MONTHS[Number(m[2]) - 1] || "?"}${Number(m[1]) === thisYear ? "" : ` ${m[1]}`}, ${m[4]}:${m[5]}`;
}

/** What is dragged over the window. The browser tells only how many things there are and their
 * types (a folder has none): one picture can be searched for or added, anything else only added. */
export function dragKind(items: ArrayLike<{ kind: string; type: string }>): "picture" | "files" | null {
  const files = Array.from(items).filter((i) => i.kind === "file");
  if (!files.length) return null;
  return files.length === 1 && files[0].type.startsWith("image/") ? "picture" : "files";
}

/** What Windows and macOS leave in folders and on drives: skipped without a word. */
export function isJunk(path: string): boolean {
  return path.split("/").some((p) => p.startsWith("._") || /^(__macosx|\$recycle\.bin|system volume information|thumbs\.db|desktop\.ini|\.ds_store)$/i.test(p));
}

/** A name for a pasted picture: the browser calls every one of them image.png. */
export function pastedName(name: string, at: Date): string {
  if (!/^image\.(png|jpe?g|webp|gif|bmp)$/i.test(name)) return name; // a file copied in Explorer has its own
  const two = (n: number) => String(n).padStart(2, "0");
  return `Pasted picture ${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())} ${two(at.getHours())}.${two(at.getMinutes())}.${two(at.getSeconds())}${name.slice(5).toLowerCase()}`;
}

/** Files chosen on top of others: the same file again is left out, another one of the same name
 * gets a number ("a (2).jpg"; Windows sees no difference between A and a). */
export function mergePicked<T extends { path: string; file: { size: number; lastModified: number } }>(have: T[], more: T[]): T[] {
  const at = new Map(have.map((p) => [p.path.toLowerCase(), p]));
  const out = [...have];
  for (const p of more) {
    const was = at.get(p.path.toLowerCase());
    if (was && was.file.size === p.file.size && was.file.lastModified === p.file.lastModified) continue;
    const dot = p.path.lastIndexOf(".");
    const end = dot > p.path.lastIndexOf("/") + 1 ? dot : p.path.length;
    let path = p.path;
    for (let i = 2; at.has(path.toLowerCase()); i++) path = `${p.path.slice(0, end)} (${i})${p.path.slice(end)}`;
    const q = path === p.path ? p : { ...p, path };
    at.set(path.toLowerCase(), q);
    out.push(q);
  }
  return out;
}

/** What pictures are, and so where they go: to a folder under Folders, or to their title under Films or Games. */
export type PlaceKind = "folders" | "films" | "games";
/** A chosen folder ("": loose files) and where its pictures go: to `folder`, or, when they are of films or
 * games, to `titles` titles (`title`: the only one, by its folder's name). */
export type Group = Things & { name: string; folder: string; kind: PlaceKind; titles: number; title: string };

/** Where a group's pictures go: what the user chose, else what the library proposes. A name of null: there
 * are several titles in it, and each is called what its folder is called. */
export function goesTo(g: Group, folders: Record<string, string>, kinds: Record<string, PlaceKind>): { kind: PlaceKind; name: string | null } {
  const kind = kinds[g.name] ?? g.kind;
  if (kind === "folders") return { kind, name: folders[g.name] ?? g.folder };
  return { kind, name: g.titles === 1 ? (folders[g.name] ?? g.title) : null };
}

/** Why a folder cannot have this name (Windows' rules), or null. A title can have a colon in it:
 * the library writes it another way. */
export function nameProblem(name: string, title = false): string | null {
  const n = (title ? name.replace(/(\S)\s*: +/g, "$1_ ") : name).trim();
  if (!n) return title ? "Give it a title, such as Harbour Lights (2019)." : "Give the folder a name.";
  const bad = /[\\/:*?"<>|]/.exec(n);
  if (bad) return `A folder name can't have ${bad[0]} in it.`;
  if (n.endsWith(".")) return "A folder name can't end with a dot.";
  if (/^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$/i.test(n)) return `Windows keeps the name ${n} for itself.`;
  if (n.length > 80) return "That name is too long: 80 letters at most.";
  return null;
}

// ---- how far an add is: one bar over the whole job, whatever it is doing

export type Phase = "copying" | "waiting" | "sorting" | "processing";
const PARTS: Record<Phase, [number, number]> = { copying: [0, 40], waiting: [40, 40], sorting: [45, 45], processing: [50, 100] };

/** The bar's percent: `share` (0 to 1) is how far this phase is. 100 only when it is really done. */
export function addPercent(phase: Phase, share = 0): number {
  const [from, to] = PARTS[phase];
  return Math.min(99, Math.floor(from + (to - from) * Math.max(0, Math.min(1, share || 0))));
}

/** One add on its way: `files` pictures, videos and books; `sent` of them copied; `share` of its
 * processing done, counted from the beginning only when that was seen (`whole`). */
export type Step = { phase: Phase; files: number; sent: number; share: number; whole: boolean };

/** What an add is doing: "Copying 18 of 26", "Checking and sorting…". `updating`: an Update runs before it. */
export function stepText(a: Step, updating = false): string {
  if (a.phase === "copying") return `Copying ${num(Math.min(a.files, a.sent + 1))} of ${num(a.files)}`;
  if (a.phase === "waiting") return updating ? "Copied. Waiting for the update to finish…" : "Copied. Waiting for its turn…";
  if (a.phase === "sorting") return "Checking and sorting…";
  return "Making thumbnails and search data…" + (a.whole && a.files > 1 ? ` ${num(Math.floor(a.share * a.files))} of ${num(a.files)}` : "");
}

/** The status bar's line: "Adding 26 files: copying 18". */
export function addLine(a: Step, etaMin?: number | null): string {
  const what: Record<Phase, string> = {
    copying: `copying ${num(Math.min(a.files, a.sent + 1))}`,
    waiting: "waiting for their turn",
    sorting: "checking and sorting",
    processing: "making thumbnails and search data" + (etaMin ? `, about ${num(Math.max(1, Math.round(etaMin)))} min left` : ""),
  };
  return `Adding ${count(a.files, "file")}: ${what[a.phase]}`;
}

type Queue = Record<string, { queued: number; running: number; done: number; failed: number; optional?: boolean }>;
/** How far the library is with one add. `start`: jobs finished before it; `whole`: its beginning was seen here. */
export type Track = { id: string; start: number; whole: boolean; share: number };

/** The next state of the track, from /api/progress. Work can be found on the way (a book's pages),
 * so the total grows; the share never goes back. */
export function track(t: Track | null, id: string, phase: string | undefined, queue: Queue): Track {
  const rows = Object.values(queue).filter((q) => !q.optional);
  const left = rows.reduce((n, q) => n + q.queued + q.running, 0);
  const done = rows.reduce((n, q) => n + q.done + q.failed, 0);
  const at = t?.id === id ? t : { id, start: done, whole: phase !== "ingest", share: 0 };
  if (phase !== "ingest") return { ...at, start: done };
  const mine = Math.max(0, done - at.start);
  return { ...at, share: Math.max(at.share, mine + left > 0 ? mine / (mine + left) : 0) };
}

// ---- what came of it

type Row = { name: string; reason: string; kept?: boolean }; // kept: it has a problem, but is in the library all the same
type Result = { added: Things; already: number; failed: Row[]; failed_total?: number; kept_total?: number; error?: string | null };

const lostRows = (r: Result) => r.failed.filter((f) => !f.kept);
const keptRows = (r: Result) => r.failed.filter((f) => f.kept);
/** How many are in all the same, and how many did not come in (the list itself is cut at 200 rows). */
const keptCount = (r: Result) => r.kept_total ?? keptRows(r).length;
const lostCount = (r: Result) => Math.max(lostRows(r).length, (r.failed_total ?? 0) - keptCount(r));

/** The first line of the report: "Added 24 pictures and 2 books". */
export function resultTitle(r: Result): string {
  if (thingCount(r.added)) return `Added ${andList(things(r.added))}`;
  const kept = keptCount(r);
  if (kept) return `Added ${count(kept, "file")}, but ${kept === 1 ? "it has a problem" : "they have problems"}`;
  if (r.already && !lostCount(r) && !r.error) return r.already === 1 ? "It was already in the library" : `Nothing new: all ${num(r.already)} were already in the library`;
  return "Nothing was added";
}

export type ResultLine = { what: "already" | "failed" | "kept"; text: string; why?: string; rows: Row[]; n: number }; // n: how many in all

/** The lines under it, with the files they are about: already there, not added, in the library but with a
 * problem (damaged, protected with a password: the reason says it). A single
 * file is named in the line itself: "1 could not be added: scan.pdf", and why. */
export function resultLines(r: Result): ResultLine[] {
  const out: ResultLine[] = [];
  const add = (what: "failed" | "kept", rows: Row[], n: number, text: string) => {
    if (n === 1 && rows[0]) out.push({ what, n, rows: [], text: `${text}: ${rows[0].name}`, why: rows[0].reason });
    else if (n) out.push({ what, n, rows, text });
  };
  const lost = lostCount(r);
  const kept = keptCount(r);
  if (r.already && (thingCount(r.added) || r.failed.length || r.error)) out.push({ what: "already", n: r.already, rows: [], text: `${num(r.already)} ${r.already === 1 ? "was" : "were"} already in the library` });
  add("failed", lostRows(r), lost, `${num(lost)} could not be added`);
  add("kept", keptRows(r), kept, `${num(kept)} ${kept === 1 ? "has a problem, but is" : "have problems, but are"} in the library`);
  return out;
}

/** What arrived of an add that was cut off, and the button that adds it. With data files (.json) among them,
 * the number of files says nothing about the pictures. */
export function arrived(b: { files: number; received: number; counts: Things }): { text: string; button: string } {
  const all = thingCount(b.counts);
  if (b.received >= b.files) return all === 1 ? { text: "It arrived whole", button: "Add it" } : { text: `All ${andList(things(b.counts))} arrived`, button: `Add all ${num(all)}` };
  if (all === b.files) return { text: `${num(b.received)} of ${count(b.files, "file")} arrived`, button: b.received === 1 ? "Add this one" : `Add these ${num(b.received)}` };
  return { text: all === 1 ? "Not all of it arrived" : `Not all of its ${andList(things(b.counts))} arrived`, button: "Add what arrived" };
}

/** All of it in one line, for the message at the bottom: "Added 24 pictures; 1 could not be added". */
export function resultLine(r: Result): string {
  const lost = lostCount(r);
  return resultTitle(r) + (lost ? `; ${num(lost)} could not be added` : "");
}

// ---- Update and the watched folders

/** What Update does with the files of the watched folders, in one line. */
export function watchText(folders: { label: string; mode: string }[]): string {
  const copied = folders.filter((f) => f.mode !== "move").map((f) => f.label.split(" › ").pop() || f.label);
  if (!folders.length) return "";
  if (copied.length === folders.length) return "New files are copied; your folders stay as they are.";
  const moved = "Downloads are moved in, once each file is checked.";
  if (!copied.length) return moved;
  if (copied.length > 3) return `${moved} Your own folders are copied and stay as they are.`;
  return `${moved} ${andList(copied)} ${copied.length === 1 ? "is copied and stays as it is" : "are copied and stay as they are"}.`;
}

/** The status bar's line while an Update runs: "Copying new files, about 3 min left". */
export function updateLine(u: { running: boolean; phase?: string } | null | undefined, etaMin?: number | null): string {
  const phase = u?.running ? (u.phase === "import" ? "Copying new files" : "Processing new files") : "Processing";
  return etaMin ? `${phase}, about ${num(Math.max(1, Math.round(etaMin)))} min left` : `${phase}…`;
}

/** What the last Update brought: "2 new files, 1 updated". Not how many were there already: with a
 * folder that is copied, that is every file in it, each time. */
export function updateText(i: { imported?: unknown; updated?: unknown; failed?: unknown }): string {
  const n = (v: unknown) => (typeof v === "number" ? v : Array.isArray(v) ? v.length : 0);
  const parts = [n(i.imported) ? count(n(i.imported), "new file") : "no new files"];
  if (n(i.updated)) parts.push(`${num(n(i.updated))} updated`);
  if (n(i.failed)) parts.push(`${num(n(i.failed))} could not be brought in`);
  return parts.join(", ");
}

/** A moment as the user's clock shows it: "today, 14:05", "yesterday, 09:30", "21 Dec, 19:12". */
export function whenText(iso: string, at = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const two = (n: number) => String(n).padStart(2, "0");
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const ago = Math.round((day(at) - day(d)) / 86400000);
  const date = ago === 0 ? "today" : ago === 1 ? "yesterday" : `${d.getDate()} ${MONTHS[d.getMonth()]}${d.getFullYear() === at.getFullYear() ? "" : ` ${d.getFullYear()}`}`;
  return `${date}, ${two(d.getHours())}:${two(d.getMinutes())}`;
}

/** What is in a folder to be watched: "1,240 pictures, 12 books, with its subfolders". */
export function insideText(c: Things & { at_least: boolean }): string {
  if (!thingCount(c)) return c.at_least ? "No pictures or books found so far (a very large folder)" : "No pictures, videos or books in it yet";
  return `${c.at_least ? "At least " : ""}${things(c).join(", ")}, with its subfolders`;
}
