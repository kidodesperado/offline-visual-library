// A folded list of files with a reason for each: what cannot be added, what did not come in, what an Update left.
import { NameReason } from "../api";
import { middleEllipsis } from "../labels";

/** "3 files can't be added": opens a list with each name and the reason. */
export function FileList({ title, rows, total = rows.length }: { title: string; rows: NameReason[]; total?: number }) {
  return (
    <details className="file-list small">
      <summary>{title}</summary>
      <ul>
        {rows.map((r, i) => (
          <li key={i}>
            <span className="file-name" title={r.name}>
              {middleEllipsis(r.name, 52)}
            </span>
            {r.reason && <span className="muted">{r.reason}</span>}
          </li>
        ))}
        {total > rows.length && <li className="muted">and {(total - rows.length).toLocaleString("en-US")} more</li>}
      </ul>
    </details>
  );
}
