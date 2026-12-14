import { useEffect, useState } from "react";
import { parseServerDate } from "../lib/api";

function formatRemaining(seconds) {
  if (seconds === null || seconds === undefined) return null;
  if (seconds <= 0) return "expired";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m > 0) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

/**
 * Case header: export, retention and removal, plus the live TTL countdown
 * from spec section 5 so the investigator can see how long they have before
 * the report auto-destructs.
 */
export default function ReportToolbar({
  recordId,
  caseNumber,
  filename,
  lifecycle,
  isAdmin,
  onDownloadPdf,
  onRemove,
  onRetain,
  onRelease,
}) {
  const [downloading, setDownloading] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [retaining, setRetaining] = useState(false);
  // A ticking clock, not a decrementing counter: remaining time is derived
  // from the expiry timestamp, so it stays correct even if the tab sleeps.
  const [now, setNow] = useState(() => Date.now());

  const retained = Boolean(lifecycle?.retained);
  const expiresAtMs = lifecycle?.expires_at ? parseServerDate(lifecycle.expires_at).getTime() : null;
  const isTicking = !retained && Boolean(expiresAtMs);

  useEffect(() => {
    if (!isTicking) return undefined;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [isTicking]);

  const remaining = expiresAtMs
    ? Math.max(0, Math.round((expiresAtMs - now) / 1000))
    : (lifecycle?.seconds_remaining ?? null);

  const wrap = (setter, fn) => async () => {
    setter(true);
    try {
      await fn();
    } finally {
      setter(false);
    }
  };

  const handleRemove = async () => {
    if (!window.confirm("Remove this photo and its analysis from history? This can't be undone.")) {
      return;
    }
    setRemoving(true);
    try {
      await onRemove(recordId);
    } finally {
      setRemoving(false);
    }
  };

  const countdown = formatRemaining(remaining);
  const urgent = !retained && remaining !== null && remaining < 600;

  return (
    <div className="flex flex-col gap-3 rounded-2xl border border-slate-800/80 bg-slate-900/70 shadow-xl shadow-black/30 backdrop-blur-sm p-4 lg:flex-row lg:items-center lg:justify-between">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium text-slate-200">{filename || "Analysis report"}</p>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-500">
          <span>{caseNumber || `Report #${recordId}`}</span>
          {retained ? (
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-emerald-400">
              🔒 Retained — exempt from auto-destruction
            </span>
          ) : (
            countdown && (
              <span
                className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${
                  urgent
                    ? "border-rose-500/30 bg-rose-500/10 text-rose-400"
                    : "border-amber-500/30 bg-amber-500/10 text-amber-400"
                }`}
                title={lifecycle?.note}
              >
                {remaining === 0 ? "Expired" : `⏳ Auto-destructs in ${countdown}`}
              </span>
            )
          )}
        </div>
      </div>

      <div className="flex shrink-0 flex-wrap gap-2">
        <button
          type="button"
          onClick={wrap(setDownloading, () => onDownloadPdf(recordId))}
          disabled={downloading}
          className="inline-flex items-center gap-2 rounded-lg bg-cyan-500 px-3.5 py-2 text-sm font-medium text-slate-950 transition-colors hover:bg-cyan-400 disabled:cursor-wait disabled:opacity-60"
        >
          {downloading ? (
            <svg className="h-4 w-4 animate-spin" viewBox="0 0 24 24" fill="none">
              <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
              <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z" />
            </svg>
          ) : (
            <svg className="h-4 w-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path strokeLinecap="round" strokeLinejoin="round" d="M12 3v12m0 0-4-4m4 4 4-4M4 17v2a2 2 0 002 2h12a2 2 0 002-2v-2" />
            </svg>
          )}
          {downloading ? "Generating…" : "Generate Final PDF Report"}
        </button>

        {isAdmin && (
          retained ? (
            <button
              type="button"
              onClick={wrap(setRetaining, () => onRelease(recordId))}
              disabled={retaining}
              title={`Put this report back under the ${lifecycle?.ttl_hours ?? 2}-hour TTL`}
              className="inline-flex items-center gap-2 rounded-lg border border-slate-700 px-3.5 py-2 text-sm text-slate-300 transition-colors hover:border-slate-500 disabled:opacity-60"
            >
              {retaining ? "Releasing…" : "Release retention"}
            </button>
          ) : (
            <button
              type="button"
              onClick={wrap(setRetaining, () => onRetain(recordId))}
              disabled={retaining}
              title="Keep this report beyond its TTL"
              className="inline-flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2 text-sm font-medium text-emerald-400 transition-colors hover:bg-emerald-500/20 disabled:opacity-60"
            >
              {retaining ? "Retaining…" : "Retain Report"}
            </button>
          )
        )}

        {/* Admin only: an examiner who could erase a case they had just run
            could drop any finding they disliked. Deletion is audited. */}
        {isAdmin && (
          <button
            type="button"
            onClick={handleRemove}
            disabled={removing}
            title="Delete this case and every file it generated. Recorded in the audit log."
            className="inline-flex items-center gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3.5 py-2 text-sm font-medium text-rose-400 transition-colors hover:bg-rose-500/20 disabled:cursor-wait disabled:opacity-60"
          >
            <svg className="h-4 w-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path strokeLinecap="round" strokeLinejoin="round" d="M6 7h12M9 7V5a1 1 0 011-1h4a1 1 0 011 1v2m2 0-1 13a1 1 0 01-1 1H8a1 1 0 01-1-1L6 7h12z" />
            </svg>
            {removing ? "Removing…" : "Delete Case"}
          </button>
        )}
      </div>
    </div>
  );
}

/**
 * The same export button, repeated at the end of the report so a reader who
 * has scrolled through everything does not have to go back up for it.
 */
export function ReportFooter({ recordId, caseNumber, onDownloadPdf }) {
  const [downloading, setDownloading] = useState(false);

  const download = async () => {
    setDownloading(true);
    try {
      await onDownloadPdf(recordId);
    } finally {
      setDownloading(false);
    }
  };

  return (
    <div className="flex flex-col items-center gap-3 rounded-2xl border border-slate-800/80 bg-slate-900/70 shadow-xl shadow-black/30 backdrop-blur-sm p-6 text-center">
      <p className="text-sm text-slate-400">
        End of analysis for{" "}
        <span className="font-medium text-slate-200">{caseNumber || `report #${recordId}`}</span>.
      </p>
      <button
        type="button"
        onClick={download}
        disabled={downloading}
        className="inline-flex items-center gap-2 rounded-lg bg-cyan-500 px-5 py-2.5 text-sm font-medium text-slate-950 transition-colors hover:bg-cyan-400 disabled:cursor-wait disabled:opacity-60"
      >
        {downloading ? (
          <svg className="h-4 w-4 animate-spin" viewBox="0 0 24 24" fill="none">
            <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
            <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z" />
          </svg>
        ) : (
          <svg className="h-4 w-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path strokeLinecap="round" strokeLinejoin="round" d="M12 3v12m0 0-4-4m4 4 4-4M4 17v2a2 2 0 002 2h12a2 2 0 002-2v-2" />
          </svg>
        )}
        {downloading ? "Generating…" : "Generate Final PDF Report"}
      </button>
      <p className="max-w-xl text-xs leading-relaxed text-slate-600">
        The PDF records the analysis findings and coverage for this case.
      </p>
    </div>
  );
}
