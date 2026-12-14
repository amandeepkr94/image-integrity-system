import { parseServerDate } from "../lib/api";
import { Card, Pill } from "./ui";

const riskTone = {
  "LOW RISK": "ok",
  "MEDIUM RISK": "warning",
  "HIGH RISK": "danger",
};

/**
 * Previously analysed cases.
 *
 * Read-only by design: there is no delete control here. Being able to analyse
 * an image and then erase the result from the same list is how an unwanted
 * finding quietly disappears. Cases leave on the TTL clock, or an
 * administrator removes one and the audit log records it.
 */
export default function HistorySidebar({ history, onSelect, activeId, disabled = false }) {
  return (
    <Card
      title="Previously Analyzed Images"
      subtitle={`${history.length} record(s) in this session's database`}
    >
      {history.length === 0 && (
        <p className="rounded-xl border border-dashed border-slate-800 px-3 py-4 text-center text-xs text-slate-500">
          No images analyzed yet.
        </p>
      )}
      {/* Height leaves room for the upload card above it in the sticky column. */}
      <div className="max-h-[calc(100vh-24rem)] min-h-[160px] space-y-2 overflow-y-auto pr-1">
        {history.map((h) => (
          <div
            key={h.id}
            onClick={() => !disabled && onSelect(h.id)}
            role="button"
            aria-disabled={disabled}
            tabIndex={disabled ? -1 : 0}
            onKeyDown={(e) => !disabled && e.key === "Enter" && onSelect(h.id)}
            className={`w-full rounded-xl border p-2.5 text-left transition-colors ${disabled ? "cursor-wait opacity-60" : "cursor-pointer"} ${
              activeId === h.id
                ? "border-cyan-500/50 bg-[#2c5367] shadow-md shadow-cyan-500/10"
                : `border-slate-800 bg-[#1e2c3f] ${disabled ? "" : "hover:border-slate-600 hover:bg-slate-900/60"}`
            }`}
          >
            <p className="truncate text-sm font-medium text-slate-200">{h.original_filename}</p>
            {h.case_number && (
              <p className="truncate font-mono text-[10px] text-slate-500">{h.case_number}</p>
            )}
            <div className="mt-1.5 flex items-center justify-between gap-2">
              <span className="text-[11px] text-slate-500">
                {parseServerDate(h.created_at).toLocaleString([], { dateStyle: "short", timeStyle: "short" })}
              </span>
              <Pill tone={riskTone[h.risk_level] || "neutral"}>{h.risk_level}</Pill>
            </div>
            {h.lifecycle && (
              <p className="mt-1 text-[10px]">
                {h.lifecycle.retained ? (
                  <span className="text-emerald-500">🔒 retained</span>
                ) : (
                  <span className="text-amber-500/80">
                    ⏳ expires in{" "}
                    {Math.max(0, Math.round((h.lifecycle.seconds_remaining ?? 0) / 60))} min
                  </span>
                )}
              </p>
            )}
          </div>
        ))}
      </div>
    </Card>
  );
}
