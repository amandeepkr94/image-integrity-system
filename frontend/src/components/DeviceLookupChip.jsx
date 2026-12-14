import { useCallback, useState } from "react";
import { assetUrl, lookupDevice } from "../lib/api";

/**
 * Section 4.1 - the phone-icon device lookup.
 *
 * Renders a small phone-shaped icon immediately to the right of the
 * Device/Camera model value, and only when a model string was actually
 * extracted. Clicking it expands a card inline, at that same spot - the panel
 * never navigates or switches views. Once a lookup has resolved it is kept in
 * component state, so collapsing and re-expanding costs nothing.
 */
export default function DeviceLookupChip({
  model,
  manufacturer,
  caseId,
  label = "Device / camera model",
  onResolved,
}) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);

  const runLookup = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await lookupDevice({ model, manufacturer, caseId });
      setResult(data);
      onResolved?.(data);
    } catch {
      setError("Device reference is unavailable. Try again later.");
    } finally {
      setLoading(false);
    }
  }, [model, manufacturer, caseId, onResolved]);

  const toggle = async () => {
    const next = !open;
    setOpen(next);
    if (next && !result && !loading) {
      await runLookup();
    }
  };

  // Dimmed once a lookup has come back with no match (spec 4.1 fallback).
  const dimmed = result && !result.matched;

  return (
    <div className="border-b border-slate-800/70 py-1.5 text-sm last:border-none">
      {/* Line 1: the metadata value, with the phone icon immediately to its right. */}
      <div className="flex items-baseline justify-between gap-3">
        <span className="text-slate-500">{label}</span>
        <span className="flex items-center text-right font-medium text-slate-200">
          {model || <span className="text-slate-600">—</span>}
          {/* The icon only renders when a model string was actually extracted. */}
          {model && (
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        aria-label={
          dimmed
            ? "No reference device matched this model"
            : `Show reference photo and specs for ${model}`
        }
        title={
          dimmed
            ? "Reference photo not available for this model"
            : "Show reference photo & specs for this device"
        }
        className={`ml-2 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md border align-middle transition-colors ${
          dimmed
            ? "cursor-default border-slate-800 text-slate-600"
            : open
              ? "border-cyan-500/50 bg-cyan-500/15 text-cyan-300"
              : "border-slate-700 text-slate-400 hover:border-cyan-500/50 hover:text-cyan-300"
        }`}
      >
        {loading ? (
          <svg className="h-3.5 w-3.5 animate-spin" viewBox="0 0 24 24" fill="none">
            <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
            <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z" />
          </svg>
        ) : (
          // phone-shaped icon
          <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <rect x="6" y="2.5" width="12" height="19" rx="2.5" />
            <line x1="10.5" y1="5.5" x2="13.5" y2="5.5" strokeLinecap="round" />
            <circle cx="12" cy="18.5" r="1" fill="currentColor" stroke="none" />
          </svg>
        )}
      </button>
          )}
        </span>
      </div>

      {/* Line 2: the card expands inline at this same spot, full width of the
          field row - the panel never navigates or switches views. */}
      {open && (
        <div className="mt-2 w-full rounded-xl border border-slate-700 bg-slate-950/70 p-3">
          {loading && <p className="text-xs text-slate-500">Looking up device reference…</p>}

          {error && <p className="text-xs text-rose-400">{error}</p>}

          {result && !result.matched && (
            <div>
              <p className="text-sm text-slate-300">Reference photo not available for this model.</p>
              <p className="mt-1 text-xs leading-relaxed text-slate-500">No device reference is available for this model.</p>
            </div>
          )}

          {result && result.matched && (
            <div className="flex gap-3">
              <div className="flex h-24 w-16 shrink-0 items-center justify-center overflow-hidden rounded-lg border border-slate-800 bg-slate-900">
                {result.image_url ? (
                  <img
                    src={assetUrl(result.image_url)}
                    alt={result.model_name}
                    className="h-full w-full object-contain"
                  />
                ) : (
                  <span className="px-1 text-center text-[9px] leading-tight text-slate-600">
                    no reference photo
                  </span>
                )}
              </div>

              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-baseline gap-x-2">
                  <p className="text-sm font-semibold text-slate-100">{result.model_name}</p>
                  <span
                    className={`rounded-full border px-1.5 py-0.5 text-[10px] ${
                      result.match_confidence === "exact"
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
                        : "border-amber-500/30 bg-amber-500/10 text-amber-400"
                    }`}
                  >
                    {result.match_confidence}
                  </span>
                </div>
                <p className="text-xs text-slate-500">
                  {[result.brand, result.release_year].filter(Boolean).join(" · ")}
                </p>

                <dl className="mt-2 space-y-1">
                  {Object.entries(result.specs || {})
                    .slice(0, 5)
                    .map(([key, value]) => (
                      <div key={key} className="flex gap-2 text-xs">
                        <dt className="shrink-0 text-slate-500">{key}:</dt>
                        <dd className="min-w-0 text-slate-300">{value}</dd>
                      </div>
                    ))}
                </dl>

                <p className="mt-1.5 text-[10px] text-slate-600">
                  Identifies a device model only, not a person.
                </p>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
