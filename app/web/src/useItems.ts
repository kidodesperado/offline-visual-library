// Pages of grid cards for a query, loaded as the grid scrolls (infinite scroll).
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, Card, get, ItemsPage } from "./api";
import { apiParams, Query } from "./route";

const PAGE = 200;

export type ItemsState = {
  items: Card[];
  total: number | null;
  loading: boolean;
  error: string | null;
  done: boolean;
  ms: number | null;
  semantic: string;
  meaning: number;
  meaningReady: boolean; // the meaning search came up after these results: a button offers them
  like: string; // find similar: on, or none (that picture is not compared yet)
  loadMore: () => void;
  reload: () => void;
  patch: (fn: (c: Card) => Card) => void; // change cards in place (a heart, a list)
  drop: (ids: number[]) => void; // cards that left this list (removed from the list shown)
  refresh: (extra?: number) => void; // read the loaded cards again in place: no empty grid, no jump (an undo, a new order)
  changed: () => Promise<boolean>; // has the library another number of pictures for this list by now?
};

/** `enabled` false: nothing is asked (a page whose filter is not known yet, or that shows no grid). */
export function useItems(query: Query, enabled = true): ItemsState {
  const key = JSON.stringify([apiParams(query).toString(), query.sort, query.seed, enabled]);
  const [items, setItems] = useState<Card[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ms, setMs] = useState<number | null>(null);
  const [semantic, setSemantic] = useState("");
  const [meaning, setMeaning] = useState(0);
  const [meaningReady, setMeaningReady] = useState(false);
  const [like, setLike] = useState(""); // find similar: on, or none (that picture is not compared yet)
  const count = useRef(0); // cards shown, for the poll below
  const semRef = useRef(""); // the first page's mode: the next pages keep it
  const [nonce, setNonce] = useState(0);
  const next = useRef<number | null>(0);
  const busy = useRef(false);
  const gen = useRef(0);
  const ctrl = useRef<AbortController | null>(null);

  const fetchPage = useCallback(
    (offset: number, fresh: boolean) => {
      const g = gen.current;
      busy.current = true;
      setLoading(true);
      const c = new AbortController();
      ctrl.current = c;
      const p = apiParams(query);
      p.set("sort", query.sort);
      if (query.sort === "random") p.set("seed", String(query.seed));
      p.set("offset", String(offset));
      p.set("limit", String(PAGE));
      if (!fresh && semRef.current !== "on") p.set("meaning", "false"); // one list, one mode while it scrolls
      get<ItemsPage>(`/api/items?${p}`, c.signal)
        .then((r) => {
          if (g !== gen.current) return; // a newer query took over
          setItems((old) => {
            if (fresh) return r.items;
            const seen = new Set(old.map((c) => c.id)); // the library changed between two pages
            return [...old, ...r.items.filter((c) => !seen.has(c.id))];
          });
          setTotal(r.total);
          setMs(r.ms);
          if (fresh) {
            semRef.current = r.semantic || "";
            setSemantic(r.semantic || "");
            setLike(r.like || "");
            setMeaning(r.meaning || 0);
          }
          setError(null);
          next.current = r.next;
        })
        .catch((e: unknown) => {
          if (g !== gen.current || (e as Error).name === "AbortError") return;
          setError(e instanceof ApiError ? e.message : String(e));
          next.current = null;
        })
        .finally(() => {
          if (g !== gen.current) return;
          busy.current = false;
          setLoading(false);
        });
    },
    [key], // eslint-disable-line react-hooks/exhaustive-deps
  );

  count.current = items.length;

  useEffect(() => {
    gen.current += 1;
    ctrl.current?.abort();
    busy.current = false;
    next.current = 0;
    setItems([]);
    setTotal(null);
    semRef.current = "";
    setSemantic("");
    setMeaning(0);
    setMeaningReady(false);
    if (!enabled) {
      next.current = null;
      return;
    }
    fetchPage(0, true);
    return () => ctrl.current?.abort();
  }, [key, nonce, fetchPage]);

  // While the meaning search starts (about 20 s after the first search), ask the server how
  // it goes; when it is on and this query has matches by meaning, an empty grid fills at once
  // and a grid with cards offers a button (nothing moves under the user).
  useEffect(() => {
    if (semantic !== "loading") return;
    const g = gen.current;
    let stop = false;
    let timer = 0;
    const live = () => !stop && g === gen.current;
    const tick = (n: number) => {
      if (!live()) return;
      if (n > 120) return setSemantic("off"); // about 3 minutes: give up quietly, words stay
      get<{ semantic: string }>("/api/search/state")
        .then((s) => {
          if (!live()) return;
          if (s.semantic === "loading") timer = window.setTimeout(() => tick(n + 1), 1500);
          else if (s.semantic !== "on") setSemantic(s.semantic);
          else {
            const p = apiParams(query);
            p.set("sort", query.sort);
            p.set("limit", "1");
            return get<ItemsPage>(`/api/items?${p}`).then((r) => {
              if (!live()) return;
              if (!r.meaning) setSemantic("on"); // nothing more to show for these words
              else if (count.current === 0) setNonce((x) => x + 1);
              else setMeaningReady(true);
            });
          }
        })
        .catch(() => {
          if (live()) timer = window.setTimeout(() => tick(n + 1), 3000);
        });
    };
    timer = window.setTimeout(() => tick(0), 1500);
    return () => {
      stop = true;
      window.clearTimeout(timer);
    };
  }, [semantic, nonce]); // eslint-disable-line react-hooks/exhaustive-deps

  const loadMore = useCallback(() => {
    if (busy.current || next.current === null || next.current === 0) return;
    fetchPage(next.current, false);
  }, [fetchPage]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  const patch = useCallback((fn: (c: Card) => Card) => setItems((old) => old.map(fn)), []);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  const drop = useCallback((ids: number[]) => {
    const gone = new Set(ids);
    const n = itemsRef.current.filter((c) => gone.has(c.id)).length;
    if (!n) return;
    setItems((old) => old.filter((c) => !gone.has(c.id)));
    setTotal((t) => (t === null ? t : Math.max(0, t - n)));
    if (next.current) next.current = Math.max(0, next.current - n); // the next page starts that much earlier
  }, []);

  // the cards loaded so far (plus `extra` that came back), page by page, swapped in at once
  const refresh = useCallback(
    (extra = 0) => {
      const g = gen.current;
      const want = Math.max(PAGE, itemsRef.current.length + extra);
      ctrl.current?.abort();
      const c = new AbortController();
      ctrl.current = c;
      busy.current = true;
      const got: Card[] = [];
      const step = (offset: number): Promise<void> => {
        const p = apiParams(query);
        p.set("sort", query.sort);
        if (query.sort === "random") p.set("seed", String(query.seed));
        p.set("offset", String(offset));
        p.set("limit", String(PAGE));
        if (semRef.current !== "on") p.set("meaning", "false");
        return get<ItemsPage>(`/api/items?${p}`, c.signal).then((r) => {
          if (g !== gen.current) return;
          const seen = new Set(got.map((x) => x.id));
          got.push(...r.items.filter((x) => !seen.has(x.id)));
          if (r.next !== null && got.length < want) return step(r.next);
          setItems(got);
          setTotal(r.total);
          setError(null);
          next.current = r.next;
        });
      };
      step(0)
        .catch((e: unknown) => {
          if (g !== gen.current || (e as Error).name === "AbortError") return;
          setError(e instanceof ApiError ? e.message : String(e));
        })
        .finally(() => {
          if (g === gen.current) busy.current = false;
        });
    },
    [key], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const totalRef = useRef(total);
  totalRef.current = total;
  const changed = useCallback(async (): Promise<boolean> => {
    const g = gen.current;
    const p = apiParams(query);
    p.set("sort", query.sort);
    p.set("limit", "1");
    if (semRef.current !== "on") p.set("meaning", "false");
    const r = await get<ItemsPage>(`/api/items?${p}`).catch(() => null);
    return !!r && g === gen.current && totalRef.current !== null && r.total !== totalRef.current;
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  return { items, total, loading, error, done: next.current === null, ms, semantic, meaning, meaningReady, like, loadMore, reload, patch, drop, refresh, changed };
}
