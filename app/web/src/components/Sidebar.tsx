// Facet sidebar with counts. Values of one facet are OR-ed, facets are AND-ed; a facet
// with a selection is counted without it, so more values can be added. A Show switch
// (all, pictures, videos) instead of the Media list, one heading per one-facet group, values the
// results lack listed greyed with 0 (the sidebar keeps its shape), works grouped by kind near the
// top, open and closed groups remembered, and the whole sidebar can be hidden (\).
import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, Facet, Facets, get, Work } from "../api";
import { hidesLow, mergeGroups, setHideLow } from "../facets";
import { KIND_NAMES, kindMode, KindMode, kindsFor, valueHint, valueLabel } from "../labels";
import { prefs } from "../prefs";
import { apiParams, Query } from "../route";
import { MyLists } from "./MyLists";

const SHORT = 8; // values shown before "Show all"
const OPEN_KEY = "vl.facetsOpen";
const DEFAULT_OPEN = ["lists", "Source", "Type", "My tags", "Colour", "works"]; // lists: My lists

type Props = {
  query: Query;
  base: Query; // the page with no filter of the user's: its values stay listed (greyed at 0)
  onChange: (q: Query) => void;
  refresh: number;
  inWork?: boolean;
  onHide: () => void;
  onOpenWork: (id: number) => void;
};

const fold = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").replace(/\u0131/g, "i").toLowerCase();

function readOpen(): Record<string, boolean> {
  try {
    const v = JSON.parse(prefs.getItem(OPEN_KEY) || "{}");
    return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, boolean>) : {};
  } catch {
    return {}; // a broken value: the defaults
  }
}

function useFacets(key: string, refresh: number, enabled = true): { data: Facets | null; error: string | null } {
  const [data, setData] = useState<Facets | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!enabled) {
      setData(null);
      return;
    }
    const c = new AbortController();
    const t = window.setTimeout(() => {
      get<Facets>(`/api/facets?${key}`, c.signal)
        .then((r) => {
          setData(r);
          setError(null);
        })
        .catch((e: unknown) => {
          if ((e as Error).name !== "AbortError") setError(e instanceof ApiError ? e.message : String(e));
        });
    }, 120);
    return () => {
      window.clearTimeout(t);
      c.abort();
    };
  }, [key, refresh, enabled]);
  return { data, error };
}

export function Sidebar({ query, base, onChange, refresh, inWork = false, onHide, onOpenWork }: Props) {
  const [open, setOpenState] = useState<Record<string, boolean>>(readOpen);
  const setOpen = useCallback((f: (o: Record<string, boolean>) => Record<string, boolean>) => {
    setOpenState((o) => {
      const n = f(o);
      prefs.setItem(OPEN_KEY, JSON.stringify(n));
      return n;
    });
  }, []);
  useEffect(() => prefs.subscribe(() => setOpenState(readOpen())), []);
  const [all, setAll] = useState(false); // some facet wants every value
  const wantAll = useCallback(() => setAll(true), []);

  const params = apiParams(query);
  params.set("per_facet", all ? "1000" : "60");
  const key = params.toString();
  const bp = apiParams(base);
  bp.set("per_facet", all ? "1000" : "60");
  const baseKey = bp.toString();
  const cur = useFacets(key, refresh);
  const whole = useFacets(baseKey, refresh, baseKey !== key);
  const data = cur.data;
  const groups = useMemo(() => (data ? mergeGroups(data.groups, baseKey !== key ? whole.data?.groups ?? null : null) : []), [data, whole.data, baseKey, key]);

  const head = (
    <>
      <div className="sidebar-head">
        <span className="sidebar-title">Filters</span>
        <button className="icon-btn" onClick={onHide} title="Hide the filters (\)" aria-label="Hide the filters">
          «
        </button>
      </div>
      <MyLists current={query.list} open={{ lists: DEFAULT_OPEN.includes("lists"), ...open }} setOpen={setOpen} />
    </>
  );
  if (cur.error && !data)
    return (
      <aside className="sidebar">
        {head}
        <p className="muted pad">{cur.error}</p>
      </aside>
    );
  if (!data)
    return (
      <aside className="sidebar">
        {head}
        <p className="muted pad">Loading filters…</p>
      </aside>
    );

  const tagOn = (facet: string, value: string) => query.tag.some((t) => fold(t) === fold(`${facet}:${value}`));
  const flipTag = (facet: string, value: string) => {
    const want = `${facet}:${value}`;
    const tag = tagOn(facet, value) ? query.tag.filter((t) => fold(t) !== fold(want)) : [...query.tag, want];
    onChange({ ...query, tag });
  };

  // the Show switch: counts from the kinds of the results (without the switch's own choice)
  const kindCount = (ks: string[]) => data.kinds.filter((k) => ks.includes(k.value)).reduce((n, k) => n + k.count, 0);
  const videos = kindCount(["video"]);
  const pictures = kindCount(kindsFor("pictures"));
  const mode = kindMode(query.kind);
  const showSwitch = !query.pages && ((videos > 0 && pictures > 0) || mode !== "all");
  const quality = groups.flatMap((g) => g.facets).find((f) => f.facet === "Quality");
  // like "Include text-only pages" (how many it adds), the number says how many the tick takes away
  const lowCount = quality?.values.find((v) => v.value === "Low")?.count ?? 0;
  const lowOn = hidesLow(query.tag);
  const typeAt = groups.findIndex((g) => g.facets.some((f) => f.facet === "Type"));
  const worksAt = typeAt >= 0 ? typeAt : 0;

  const works = !inWork && (
    <WorksBlock
      key="works"
      works={data.works}
      selected={query.work}
      open={open}
      setOpen={setOpen}
      onPick={(id) => onChange({ ...query, work: query.work === id ? null : id })}
      onOpenWork={onOpenWork}
    />
  );

  return (
    <aside className="sidebar" aria-label="Filters">
      {head}
      <p className="sidebar-note">Ticks in one group: any of them. Across groups: all together.</p>
      {showSwitch && (
        <div className="seg show-switch" role="radiogroup" aria-label="Show">
          {(["all", "pictures", "videos"] as KindMode[]).map((m) => (
            <button
              key={m}
              role="radio"
              aria-checked={mode === m}
              className={"seg-btn" + (mode === m ? " on" : "")}
              onClick={() => onChange({ ...query, kind: kindsFor(m) })}
              title={m === "all" ? `${(pictures + videos).toLocaleString("en-US")} pictures and videos` : m === "pictures" ? `${pictures.toLocaleString("en-US")} pictures` : `${videos.toLocaleString("en-US")} videos`}
            >
              {m === "all" ? "All" : m === "pictures" ? "Pictures" : "Videos"}
            </button>
          ))}
        </div>
      )}
      {mode === "custom" && (
        <p className="sidebar-note">
          Only some kinds are shown.{" "}
          <button className="link small" onClick={() => onChange({ ...query, kind: [] })}>
            Show all
          </button>
        </p>
      )}
      <div className="options">
        {!query.pages && (query.textpages || (data.text_pages ?? 0) > 0) && (
          <Value
            label="Include text-only pages"
            hint="Book pages that are mostly text are hidden; tick to show them too"
            count={data.text_pages ?? 0}
            on={query.textpages}
            onClick={() => onChange({ ...query, textpages: !query.textpages })}
          />
        )}
        {quality && (
          <Value
            label="Hide low resolution"
            hint="Leave out pictures under 800 px on the long side"
            count={lowCount}
            on={lowOn}
            onClick={() => onChange({ ...query, tag: setHideLow(query.tag, !lowOn) })}
          />
        )}
      </div>
      {groups.map((g, gi) => {
        const one = g.facets.length === 1 && g.facets[0].facet === g.group;
        const blocks = g.facets.map((f) => (
          <FacetBlock
            key={f.facet}
            f={f}
            open={open}
            setOpen={setOpen}
            defaultOpen={DEFAULT_OPEN.includes(f.facet) || f.values.some((v) => v.selected)}
            isOn={(v) => tagOn(f.facet, v)}
            flip={(v) => flipTag(f.facet, v)}
            wantAll={wantAll}
          />
        ));
        return [
          one ? (
            <div className="group" key={g.group}>
              {blocks}
            </div>
          ) : (
            <div className="group" key={g.group}>
              <h3 className="group-title">{g.group}</h3>
              {blocks}
            </div>
          ),
          gi === worksAt ? works : null,
        ];
      })}
      {!groups.length && works}
    </aside>
  );
}

function Section(props: {
  title: string;
  id: string;
  open: Record<string, boolean>;
  setOpen: (f: (o: Record<string, boolean>) => Record<string, boolean>) => void;
  defaultOpen?: boolean;
  note?: string;
  noteTitle?: string;
  children: React.ReactNode;
}) {
  const isOpen = props.open[props.id] ?? !!props.defaultOpen;
  return (
    <section className="facet">
      <button className="facet-head" onClick={() => props.setOpen((o) => ({ ...o, [props.id]: !isOpen }))} aria-expanded={isOpen}>
        <span className="chev" aria-hidden>
          {isOpen ? "▾" : "▸"}
        </span>
        {props.title}
        {props.note && (
          <span className="facet-n" title={props.noteTitle}>
            {props.note}
          </span>
        )}
      </button>
      {isOpen && <div className="facet-body">{props.children}</div>}
    </section>
  );
}

function FacetBlock(props: {
  f: Facet;
  open: Record<string, boolean>;
  setOpen: (f: (o: Record<string, boolean>) => Record<string, boolean>) => void;
  defaultOpen: boolean;
  isOn: (v: string) => boolean;
  flip: (v: string) => void;
  wantAll: () => void;
}) {
  const { f } = props;
  const n = f.values.filter((v) => v.count > 0 || v.selected).length + f.more;
  return (
    <Section
      title={f.facet}
      id={"f:" + f.facet}
      open={props.open}
      setOpen={props.setOpen}
      defaultOpen={props.defaultOpen}
      note={n > SHORT ? n.toLocaleString("en-US") : undefined}
      noteTitle={`${n.toLocaleString("en-US")} values in these results`}
    >
      <Filterable
        values={f.values.map((v) => ({ key: v.value, label: valueLabel(f.facet, v.value), hint: valueHint(f.facet, v.value), count: v.count, on: v.selected || props.isOn(v.value), auto: v.auto }))}
        onPick={props.flip}
        more={f.more}
        onMore={props.wantAll}
      />
    </Section>
  );
}

type Row = { key: string; label: string; hint?: string; count: number; on: boolean; auto?: boolean };

function Filterable({ values, onPick, more = 0, onMore }: { values: Row[]; onPick: (k: string) => void; more?: number; onMore?: () => void }) {
  const [text, setText] = useState("");
  const [expanded, setExpanded] = useState(false);
  const needle = fold(text.trim());
  useEffect(() => {
    if (needle && more && onMore) onMore(); // search every value, not only the ones shown
  }, [needle, more, onMore]);
  const matched = needle ? values.filter((v) => fold(v.label).includes(needle) || fold(v.key).includes(needle)) : values;
  const onCount = matched.filter((v) => v.on).length;
  const shown = expanded || needle ? matched : [...matched.filter((v) => v.on), ...matched.filter((v) => !v.on)].slice(0, Math.max(SHORT, onCount));
  const hidden = matched.length - shown.length + (expanded ? 0 : more);
  return (
    <>
      {values.length > SHORT && <input className="facet-find" placeholder="Find…" value={text} onChange={(e) => setText(e.target.value)} aria-label="Find a value" />}
      {shown.map((v) => (
        <Value key={v.key} label={v.label} hint={v.hint} count={v.count} on={v.on} auto={v.auto} onClick={() => onPick(v.key)} />
      ))}
      {shown.some((v) => v.auto) && <p className="muted small auto-legend">{AUTO_MARK}: added automatically, may be wrong</p>}
      {!needle && hidden > 0 && (
        <button
          className="link small"
          onClick={() => {
            setExpanded(true);
            if (more && onMore) onMore();
          }}
        >
          Show all ({hidden.toLocaleString("en-US")} more)
        </button>
      )}
      {expanded && !needle && values.length > SHORT && (
        <button className="link small" onClick={() => setExpanded(false)}>
          Show fewer
        </button>
      )}
      {needle && !matched.length && <p className="muted small">{more ? "Searching all values…" : "No match."}</p>}
    </>
  );
}

const WORK_GROUPS: { kind: string; label: string }[] = [
  { kind: "book", label: "Books" },
  { kind: "film", label: "Films" },
  { kind: "series", label: "Series" },
  { kind: "game", label: "Games" },
];

/** Books, films, series and games of the results, each kind under its own heading, with a find box. */
function WorksBlock(props: {
  works: Work[];
  selected: number | null;
  open: Record<string, boolean>;
  setOpen: (f: (o: Record<string, boolean>) => Record<string, boolean>) => void;
  onPick: (id: number) => void;
  onOpenWork: (id: number) => void;
}) {
  const [text, setText] = useState("");
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const needle = fold(text.trim());
  const n = props.works.length;
  const picked = props.works.find((w) => w.id === props.selected);
  return (
    <Section
      title="Books, films and games"
      id="works"
      open={props.open}
      setOpen={props.setOpen}
      defaultOpen={DEFAULT_OPEN.includes("works") || props.selected !== null}
      note={n ? `${n.toLocaleString("en-US")}${n >= 300 ? "+" : ""}` : undefined}
      noteTitle="Books, films, series and games in these results"
    >
      <input className="facet-find" placeholder="Find a title…" value={text} onChange={(e) => setText(e.target.value)} aria-label="Find a book, film or game" />
      {props.selected !== null && (
        <button className="link small open-work" onClick={() => props.onOpenWork(props.selected!)}>
          Open {picked ? `the ${(KIND_NAMES[picked.kind] || "work").toLowerCase()}'s` : "its"} page →
        </button>
      )}
      {!n && <p className="muted small">None in these results.</p>}
      {WORK_GROUPS.map(({ kind, label }) => {
        const all = props.works.filter((w) => (w.kind === kind || (kind === "book" && !WORK_GROUPS.some((g) => g.kind === w.kind))) && (!needle || fold(w.title).includes(needle)));
        if (!all.length) return null;
        const list = [...all.filter((w) => w.id === props.selected), ...all.filter((w) => w.id !== props.selected)];
        const shown = expanded[kind] || needle ? list : list.slice(0, 3);
        return (
          <div className="work-group" key={kind}>
            <div className="work-group-title">
              {label} <span className="count">{all.length}</span>
            </div>
            {shown.map((w) => (
              <Value key={w.id} label={w.year ? `${w.title} (${w.year})` : w.title} count={w.count} on={w.id === props.selected} onClick={() => props.onPick(w.id)} />
            ))}
            {shown.length < list.length && (
              <button className="link small" onClick={() => setExpanded((e) => ({ ...e, [kind]: true }))}>
                Show all ({list.length - shown.length} more)
              </button>
            )}
          </div>
        );
      })}
      {needle && !props.works.some((w) => fold(w.title).includes(needle)) && <p className="muted small">No match.</p>}
    </Section>
  );
}

/** The mark of a value that was mostly added automatically (zero-shot auto-tags). */
const AUTO_MARK = "auto";

function Value({ label, hint, count, on, auto, onClick }: { label: string; hint?: string; count: number; on: boolean; auto?: boolean; onClick: () => void }) {
  const tip = (hint ? `${label}: ${hint}` : label) + (auto ? " (added automatically, may be wrong)" : "");
  return (
    <label className={"value" + (on ? " on" : "") + (count === 0 && !on ? " zero" : "") + (auto ? " auto" : "")} title={tip}>
      <input type="checkbox" checked={on} onChange={onClick} />
      <span className="value-label">{label}</span>
      {auto && <span className="auto-mark" aria-label="added automatically">{AUTO_MARK}</span>}
      <span className="count">{count.toLocaleString("en-US")}</span>
    </label>
  );
}
