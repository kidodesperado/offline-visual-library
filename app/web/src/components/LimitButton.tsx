// "Allow up to 80 GB": the way on when the library is at its own size limit. What was
// refused goes on by itself afterwards.
import { useState } from "react";
import { allowDisk, errorText, SizeLimit } from "../api";

type Props = { limit: SizeLimit; onDone: () => void; toast: (m: string) => void };

export function LimitButton({ limit, onDone, toast }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const allow = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      toast((await allowDisk(limit.suggest_gb)).text);
      onDone();
    } catch (e) {
      setError(errorText(e));
    }
    setBusy(false);
  };
  return (
    <>
      <button className="btn primary" onClick={() => void allow()} aria-disabled={busy || undefined} title={`How big the library may grow on this PC. Now: ${limit.now_gb} GB`}>
        Allow up to {limit.suggest_gb} GB
      </button>
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
    </>
  );
}
