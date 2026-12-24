// Facet helpers for the sidebar. Plain functions (type imports only), so the tests
// can run them in Node (app/tests/test_web.py).
import type { FacetGroup } from "./api";

const fold = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").replace(/\u0131/g, "i").toLowerCase();

/** The facets of the current results laid over those of the page with no filter (`base`): every
 * group and value of the page stays listed, values the results do not have get a count of 0 (shown
 * greyed), so the sidebar does not shrink or jump while filtering, and an empty result still shows
 * every group. Values the results have keep their order (most first); the zeros follow.
 * A value is only known to be 0 when the current list is complete: a cut list (`more` > 0) may hold
 * it past the cut, so then no zeros are added (the full list, loaded on Show all, has them). */
export function mergeGroups(cur: FacetGroup[], base: FacetGroup[] | null): FacetGroup[] {
  if (!base) return cur;
  const curFacets = new Map(cur.flatMap((g) => g.facets.map((f) => [f.facet, f] as const)));
  const used = new Set<string>();
  const out: FacetGroup[] = base.map((g) => ({
    group: g.group,
    facets: g.facets.map((bf) => {
      const cf = curFacets.get(bf.facet);
      used.add(bf.facet);
      const values = cf ? [...cf.values] : [];
      const seen = new Set(values.map((v) => fold(v.value)));
      const complete = !cf || !cf.more;
      if (complete) for (const v of bf.values) if (!seen.has(fold(v.value))) values.push({ value: v.value, count: 0, selected: false, ...(v.auto ? { auto: true } : {}) });
      return { facet: bf.facet, values, more: cf ? cf.more : 0 };
    }),
  }));
  for (const g of cur) {
    const extra = g.facets.filter((f) => !used.has(f.facet));
    if (!extra.length) continue;
    const at = out.find((x) => x.group === g.group);
    if (at) at.facets.push(...extra);
    else out.push({ group: g.group, facets: extra });
  }
  return out;
}

/** "Hide low resolution": the Quality values that are not Low, ticked together. */
export const NOT_LOW = ["Quality:High", "Quality:Medium"];

export function hidesLow(tags: string[]): boolean {
  const t = new Set(tags.map(fold));
  return NOT_LOW.every((x) => t.has(fold(x))) && !t.has(fold("Quality:Low"));
}

export function setHideLow(tags: string[], on: boolean): string[] {
  const rest = tags.filter((t) => !fold(t).startsWith("quality:"));
  return on ? [...rest, ...NOT_LOW] : rest;
}
