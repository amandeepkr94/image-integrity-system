export function Card({ title, subtitle, children, className = "" }) {
  return (
    <div
      className={`rounded-2xl border border-slate-800/80 bg-[#32475b] backdrop-blur-sm p-5 shadow-xl shadow-black/30 ring-1 ring-white/[0.02] ${className}`}
    >
      {title && (
        <div className="mb-4">
          <h3 className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-slate-200">
            <span className="h-3.5 w-1 rounded-full bg-gradient-to-b from-cyan-400 to-indigo-500" />
            {title}
          </h3>
          {subtitle && <p className="mt-1 pl-3 text-xs text-slate-500">{subtitle}</p>}
        </div>
      )}
      {children}
    </div>
  );
}

const statusStyles = {
  ok: "bg-emerald-500/15 text-emerald-400 border-emerald-500/30",
  warning: "bg-amber-500/15 text-amber-400 border-amber-500/30",
  danger: "bg-rose-500/15 text-rose-400 border-rose-500/30",
  neutral: "bg-slate-500/15 text-slate-400 border-slate-500/30",
  not_available: "bg-slate-500/10 text-slate-500 border-slate-700",
};

export function Pill({ tone = "neutral", children }) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs font-medium ${statusStyles[tone] || statusStyles.neutral}`}
    >
      {children}
    </span>
  );
}

export function Field({ label, value }) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-slate-800/70 py-1.5 text-sm last:border-none">
      <span className="text-slate-500">{label}</span>
      <span className="font-medium text-slate-200 text-right break-all">
        {value === null || value === undefined || value === "" ? (
          <span className="text-slate-600">—</span>
        ) : (
          String(value)
        )}
      </span>
    </div>
  );
}

export function Disclaimer({ children }) {
  return (
    <p className="mt-3 flex items-start gap-2 rounded-lg bg-slate-950/50 border border-slate-800 p-2.5 text-xs leading-relaxed text-slate-400">
      <span>⚠️</span>
      <span>{children}</span>
    </p>
  );
}
