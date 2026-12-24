// A work page's header: cover, title, author or credits, counts, and the actions
// that make sense for the kind of work. Below it the app shows the work's pictures in the
// usual grid (the sidebar and search still apply inside the work).
import { useState } from "react";
import { WorkHead } from "../api";
import { ROLE_LABELS, WORK_LABELS as KIND_LINE } from "../labels";
import { EMPTY, href, navigate, Query, toggle } from "../route";
import { workLine } from "./Shelf";

const ROLE = ROLE_LABELS;
const SECTIONS_SHORT = 10;
const CREDITS_SHORT = 4;

type Props = {
  head: WorkHead;
  query: Query; // the page's filters (the work's own one included)
  onChange: (q: Query) => void;
  onSimilar: (id: number) => void;
};

export function WorkHeader({ head, query, onChange, onSimilar }: Props) {
  const [allSections, setAllSections] = useState(false);
  const book = head.kind === "book";
  const sec = head.sections;
  const values = sec ? (allSections ? sec.values : sec.values.slice(0, SECTIONS_SHORT)) : [];
  const [allCredits, setAllCredits] = useState(false);
  const everyCredit = (head.credits || []).filter((c) => c.name);
  const credits = allCredits ? everyCredit : everyCredit.slice(0, CREDITS_SHORT);
  return (
    <section className="work-head" aria-label="About this work">
      <div className="work-head-cover">{head.cover?.thumb ? <img src={head.cover.thumb} alt="" /> : <span className="work-nocover">No cover</span>}</div>
      <div className="work-head-main">
        <p className="work-kind">{KIND_LINE[head.group] || head.kind}{head.format ? ` · ${head.format}` : ""}</p>
        <h1 className="work-head-title" title={head.full_title || head.title}>
          {head.title}
          {head.year ? <span className="muted"> ({head.year})</span> : null}
        </h1>
        {head.author && <p className="work-head-author">{head.author}</p>}
        <p className="work-head-meta">{[head.kind === "folder" && head.collection ? `In ${head.collection}` : "", workLine(head, true)].filter(Boolean).join(" · ")}</p>
        {head.note && <p className="small work-note">{head.note}</p>}
        {credits.length > 0 && (
          <div className="chips work-credits">
            {credits.map((c, i) =>
              c.facet ? (
                <button key={i} className="chip" onClick={() => navigate(href("grid", { ...EMPTY, tag: [`${c.facet}:${c.name}`] }))} title={`Everything by ${c.name} in the library`}>
                  <span className="chip-facet">{ROLE[c.role] || c.role.replace(/_/g, " ")}</span> {c.name}
                </button>
              ) : (
                <span key={i} className="chip static">
                  <span className="chip-facet">{ROLE[c.role] || c.role.replace(/_/g, " ")}</span> {c.name}
                </span>
              ),
            )}
            {everyCredit.length > CREDITS_SHORT && (
              <button className="link small" onClick={() => setAllCredits((a) => !a)}>
                {allCredits ? "Fewer" : `${everyCredit.length - CREDITS_SHORT} more`}
              </button>
            )}
          </div>
        )}
        {sec && sec.values.length > 0 && (
          <div className="chips work-sections" role="group" aria-label={sec.facet}>
            {head.kind === "game" && !!head.counts.videos && (
              <button className={"chip" + (query.kind.includes("video") ? " active" : "")} aria-pressed={query.kind.includes("video")} onClick={() => onChange({ ...query, kind: toggle(query.kind, "video") })}>
                Videos <span className="count">{head.counts.videos}</span>
              </button>
            )}
            {values.map((v) => {
              const tag = `${sec.facet}:${v.value}`;
              const on = query.tag.includes(tag);
              return (
                <button key={v.value} className={"chip" + (on ? " active" : "")} aria-pressed={on} onClick={() => onChange({ ...query, tag: on ? query.tag.filter((t) => t !== tag) : [...query.tag, tag] })}>
                  {v.value} <span className="count">{v.count.toLocaleString("en-US")}</span>
                </button>
              );
            })}
            {sec.values.length > SECTIONS_SHORT && (
              <button className="link small" onClick={() => setAllSections((a) => !a)}>
                {allSections ? "Fewer" : `${sec.values.length - SECTIONS_SHORT} more`}
              </button>
            )}
          </div>
        )}
      </div>
      <div className="work-head-actions">
        {book && (
          <div className="seg" role="group" aria-label="Show">
            <button className={"seg-btn" + (!query.pages ? " on" : "")} aria-pressed={!query.pages} onClick={() => query.pages && onChange({ ...query, pages: false })} title="The pictures of the book, in book order">
              Pictures <span className="count">{head.counts.pictures.toLocaleString("en-US")}</span>
            </button>
            <button className={"seg-btn" + (query.pages ? " on" : "")} aria-pressed={query.pages} onClick={() => !query.pages && onChange({ ...query, pages: true, kind: [] })} title="Every page of the book, to read it through">
              Pages <span className="count">{(head.counts.pages || 0).toLocaleString("en-US")}</span>
            </button>
          </div>
        )}
        <div className="row">
          {head.cover && (
            <button className="btn" onClick={() => onSimilar(head.cover!.id)} title="Pictures in the whole library that look like this cover">
              Find similar
            </button>
          )}
          {book && head.book_item && !head.broken && (
            <a className="btn ghost" href={`/api/items/${head.book_item}/original`} target="_blank" rel="noreferrer" title="Open the book file in a new tab">
              Open file
            </a>
          )}
          {book && head.book_item && (
            <button className="btn ghost" onClick={() => navigate(href("review", EMPTY, head.book_item))} title="Check how the book was cut into pictures">
              Check cuts
            </button>
          )}
        </div>
      </div>
    </section>
  );
}
