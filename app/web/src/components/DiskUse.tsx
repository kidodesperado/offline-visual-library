// Stats, "Disk use": what takes the space, in words a person knows, how much is free,
// and how big the library may grow on this PC. Adding it up takes some seconds, so this block
// asks for it on its own.
import { useCallback, useEffect, useRef, useState } from "react";
import { allowDisk, clearDisk, Disk, errorText, getDisk } from "../api";
import { sizeText } from "../adding";

const GB = 1024 ** 3;

export function DiskUse({ toast }: { toast: (m: string) => void }) {
  const [d, setD] = useState<Disk | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [clearing, setClearing] = useState(false);
  const [changing, setChanging] = useState(false);
  const load = useCallback(
    (signal?: AbortSignal) =>
      getDisk(signal).then(
        (x) => {
          setD(x);
          setError(null);
        },
        (e: unknown) => {
          if ((e as Error).name !== "AbortError") setError(errorText(e));
        },
      ),
    [],
  );
  useEffect(() => {
    const c = new AbortController();
    void load(c.signal);
    return () => c.abort();
  }, [load]);
  const clear = async () => {
    if (clearing) return;
    setClearing(true);
    try {
      toast((await clearDisk()).text);
      await load();
    } catch (e) {
      toast(errorText(e));
    }
    setClearing(false);
  };
  const most = Math.max(1, ...(d?.parts || []).map((p) => p.bytes));
  return (
    <>
      <h3>Disk use</h3>
      {error ? (
        <p className="error small">{error}</p>
      ) : !d ? (
        <p className="muted small">
          <span className="spinner" aria-hidden /> Adding it up… (a few seconds)
        </p>
      ) : (
        <>
          <p className={"small" + (d.room.state === "ok" ? "" : " warn")}>{d.room.text}</p>
          <table className="table disk-use">
            <tbody>
              {d.parts.map((p) => (
                <tr key={p.id}>
                  <td>
                    {p.title}
                    <span className="small muted disk-note">{p.note}</span>
                    <div className="bar" aria-hidden>
                      <span style={{ width: `${(100 * p.bytes) / most}%` }} />
                    </div>
                    {p.id === "cache" && d.can_clear > 1024 * 1024 && (
                      <button className="btn small" onClick={() => void clear()} aria-disabled={clearing || undefined}>
                        {clearing ? "Clearing…" : `Clear ${sizeText(d.can_clear)}`}
                      </button>
                    )}
                  </td>
                  <td className="num">{sizeText(p.bytes)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {changing ? (
            <Limit
              d={d}
              onDone={(text) => {
                setChanging(false);
                if (text) toast(text);
                if (text) void load();
              }}
            />
          ) : (
            <p className="small">
              {sizeText(d.total)} of {sizeText(d.limit)} used ·{" "}
              <button className="link small" onClick={() => setChanging(true)} title="How big the library may grow on this PC">
                Change…
              </button>
            </p>
          )}
        </>
      )}
    </>
  );
}

/** How big the library may grow on this PC, in whole gigabytes. `onDone(null)`: nothing changed. */
function Limit({ d, onDone }: { d: Disk; onDone: (text: string | null) => void }) {
  const [gb, setGb] = useState(String(Math.round(d.limit / GB)));
  const [error, setError] = useState<string | null>(null);
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => field.current?.select(), []);
  const n = Number(gb);
  const save = async () => {
    if (!Number.isInteger(n) || n < 1) return setError("Give the size in whole gigabytes.");
    try {
      onDone((await allowDisk(n)).text);
    } catch (e) {
      setError(errorText(e));
      field.current?.focus();
    }
  };
  return (
    <form
      className="disk-limit small"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.stopPropagation();
        onDone(null);
      }}
    >
      <label>
        The library may grow to
        <input ref={field} type="text" inputMode="numeric" value={gb} onChange={(e) => (setGb(e.target.value.trim()), setError(null))} aria-invalid={!!error} aria-describedby="disk-most" autoFocus />
        GB
      </label>
      <button className="btn small" type="submit">
        Save
      </button>
      <button className="btn ghost small" type="button" onClick={() => onDone(null)}>
        Cancel
      </button>
      <p id="disk-most" className={error ? "error" : "muted"} role={error ? "alert" : undefined}>
        {error || `At most ${d.most_gb.toLocaleString("en-US")} GB on this drive.`}
      </p>
    </form>
  );
}
