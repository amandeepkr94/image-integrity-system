import { Disclaimer } from "./ui";
import { sourceSearchSummary } from "../lib/reportStatus";

const levelStyles = {
  "LOW RISK": {
    text: "text-emerald-400",
    dot: "bg-emerald-400",
    ring: "stroke-emerald-400",
    bg: "from-emerald-500/15 to-emerald-500/5 border-emerald-500/30",
    glow: "shadow-emerald-500/10",
  },
  "MEDIUM RISK": {
    text: "text-amber-400",
    dot: "bg-amber-400",
    ring: "stroke-amber-400",
    bg: "from-amber-500/15 to-amber-500/5 border-amber-500/30",
    glow: "shadow-amber-500/10",
  },
  "HIGH RISK": {
    text: "text-rose-400",
    dot: "bg-rose-400",
    ring: "stroke-rose-400",
    bg: "from-rose-500/15 to-rose-500/5 border-rose-500/30",
    glow: "shadow-rose-500/10",
  },
};

function ScoreRing({ score, limit, level }) {
  const style = levelStyles[level] || levelStyles["MEDIUM RISK"];
  const radius = 52;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference - (score / limit) * circumference;

  return (
    <div className="relative flex h-36 w-36 items-center justify-center">
      <svg className="h-36 w-36 -rotate-90" viewBox="0 0 120 120" aria-hidden="true">
        <circle cx="60" cy="60" r={radius} strokeWidth="9" className="fill-none stroke-slate-800" />
        <circle
          cx="60"
          cy="60"
          r={radius}
          strokeWidth="9"
          strokeLinecap="round"
          className={`fill-none transition-all duration-700 ${style.ring}`}
          style={{ strokeDasharray: circumference, strokeDashoffset: offset }}
        />
      </svg>
      <div className="absolute flex flex-col items-center">
        <span className={`font-bold tabular-nums ${style.text}`}>
          <span className="text-3xl">{score}</span> <span className="text-sm">/ {limit}</span>
        </span>
        <span className="text-[10px] font-medium uppercase tracking-widest text-slate-500">review points</span>
      </div>
    </div>
  );
}

// Names on the left of the status grid. The values on the right come from the
// backend (services/risk_engine.py -> "dashboard").
const dashboardLabels = {
  metadata: "Metadata",
  gps: "GPS",
  camera_information: "Camera information",
  date_time: "Date / time",
  metadata_consistency: "Metadata consistency",
  metadata_integrity: "Metadata integrity",
  ela: "ELA",
  manipulation: "Editing / manipulation",
  sha256: "SHA-256",
  duplicate_detection: "Duplicate detection",
  steganography: "Steganography",
  ai_deepfake: "AI / deepfake",
  embedded_text: "Embedded text (OCR)",
  source_search: "Reverse image search",
};

const dashboardTargets = {
  metadata: "file",
  gps: "gps",
  camera_information: "camera",
  date_time: "metadata",
  metadata_consistency: "consistency",
  metadata_integrity: "integrity",
  ela: "ela",
  manipulation: "manipulation",
  sha256: "hashing",
  duplicate_detection: "hashing",
  steganography: "stego",
  ai_deepfake: "ai",
  embedded_text: "ocr",
  source_search: "sources",
};

// The backend prefixes each value with a coloured emoji; turn that into a tone.
const EMOJI_TONE = { "🟢": "ok", "🟡": "warning", "🔴": "danger", "⚪": "neutral" };

const TONE = {
  ok: {
    dot: "bg-[#00ff88]",
    text: "text-[#00ff88]",
    row: "border-[#00ff88]/40 border-l-[#00ff88]/80 bg-gradient-to-r from-[#00ff88]/15 to-[#00ff88]/5 hover:border-[#00ff88]/70",
  },
  warning: {
    dot: "bg-[#f4e111]",
    text: "text-[#f4e111]",
    row: "border-[#f4e111]/40 border-l-[#f4e111]/80 bg-gradient-to-r from-[#f4e111]/15 to-[#f4e111]/5 hover:border-[#f4e111]/70",
  },
  danger: {
    dot: "bg-[#f71010]",
    text: "text-[#f71010]",
    row: "border-[#f71010]/40 border-l-[#f71010]/80 bg-gradient-to-r from-[#f71010]/15 to-[#f71010]/5 hover:border-[#f71010]/70",
  },
  neutral: {
    dot: "bg-slate-500",
    text: "text-slate-400",
    row: "border-slate-800 border-l-slate-600/60 bg-slate-950/50 hover:border-slate-700",
  },
};

function textTone(label) {
  const value = label.toLowerCase();
  if (value.includes("high indication")) return "danger";
  if (
    value.includes("review recommended") ||
    value.includes("suspicious") ||
    value.includes("moderate indication") ||
    value.includes("match found")
  ) return "warning";
  if (
    !value ||
    value.includes("unavailable") ||
    value.includes("not available") ||
    value.includes("not present") ||
    value.includes("not applicable") ||
    value.includes("limited") ||
    value.includes("skipped") ||
    value.includes("exact comparison only") ||
    value.includes("insufficient") ||
    value.includes("not analyzed") ||
    value.includes("not assessed") ||
    value.includes("informational")
  ) return "neutral";
  return "ok";
}

function parseStatus(value, key) {
  const text = String(value ?? "");
  const emoji = Object.keys(EMOJI_TONE).find((e) => text.startsWith(e));
  const label = emoji ? text.slice(emoji.length).trim() : text;
  return {
    tone: key === "embedded_text" ? "neutral" : emoji ? EMOJI_TONE[emoji] : textTone(label),
    label,
  };
}

function formatBytes(bytes) {
  if (!bytes) return null;
  return bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(2)} MB` : `${(bytes / 1024).toFixed(1)} KB`;
}

export default function RiskDashboard({ risk, previewUrl, basic, sourceSearch, analysisHealth, hashing, duplicate, onNavigate }) {
  if (!risk) return null;
  const style = levelStyles[risk.risk_level] || levelStyles["MEDIUM RISK"];
  const dashboard = { ...risk.dashboard, manipulation: risk.dashboard?.manipulation ?? "Not analyzed" };
  if (hashing?.available === false) dashboard.sha256 = "Unavailable";
  if (duplicate?.available === false) dashboard.duplicate_detection = "Unavailable";
  else if (duplicate?.match_found === false && hashing?.phash_available === false) {
    dashboard.duplicate_detection = "Limited · no exact match";
  }
  const sourceState = sourceSearchSummary(sourceSearch, analysisHealth);
  delete dashboard.source_search;
  const rows = Object.entries(dashboard).map(([key, value]) => ({
    key,
    name: dashboardLabels[key] || key,
    ...parseStatus(value, key),
  }));
  rows.push({ key: "source_search", name: dashboardLabels.source_search, ...sourceState });
  const limit = risk.score_limit ?? 100;
  const { medium = 25, high = 55 } = risk.score_thresholds || {};
  const factors = risk.contributing_factors || [];
  const breakdown = risk.scoring_breakdown || [];
  const scoredLabels = new Set(breakdown.map(({ label }) => label));
  const observations = factors.filter((factor) => !scoredLabels.has(factor));

  return (
    <div className="rounded-2xl border border-slate-800/80 bg-[#32475b] p-5 shadow-xl shadow-black/30 backdrop-blur-sm">
      <h3 className="mb-5 rounded-xl border border-[#263b4a] bg-[#32475b] px-6 py-5 text-base font-semibold text-[#d5e0e9]">
        FINAL REPORT — OVERALL ASSESSMENT
      </h3>

      {/* Row 1: image | score | contributing factors.  Row 2: status grid. */}
      <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 xl:grid-cols-[240px_220px_minmax(0,1fr)]">
          <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-950/60">
            <div className="flex aspect-[4/3] items-center justify-center bg-slate-950">
              {previewUrl ? (
                <img src={previewUrl} alt="Analyzed image" className="h-full w-full object-contain" />
              ) : (
                <span className="text-xs text-slate-600">No preview</span>
              )}
            </div>
            {basic && (
              <div className="space-y-0.5 border-t border-slate-800 px-3 py-2.5 text-xs">
                <p className="truncate font-medium text-slate-200" title={basic.file_name}>
                  {basic.file_name}
                </p>
                <p className="text-slate-500">
                  {[basic.file_type, basic.width && basic.height ? `${basic.width}×${basic.height}` : null, formatBytes(basic.file_size_bytes)]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              </div>
            )}
          </div>

          <div
            className={`flex flex-col items-center justify-center gap-2 rounded-xl border bg-gradient-to-b p-5 shadow-lg ${style.bg} ${style.glow}`}
          >
            <ScoreRing score={risk.risk_score} limit={limit} level={risk.risk_level} />
            <span className={`text-lg font-bold tracking-wide ${style.text}`}>{risk.risk_level}</span>
            <span className="whitespace-nowrap font-mono text-[10px] text-slate-500">
              <span className="text-emerald-400/80">0–{medium - 1}</span> · <span className="text-amber-400/80">{medium}–{high - 1}</span> ·{" "}
              <span className="text-rose-400/80">{high}–{limit}</span>
            </span>
            {!risk.score_method && <span className="text-xs text-slate-400">Historical scoring rules</span>}
          </div>

        <div className="flex flex-col rounded-xl border border-slate-800 bg-slate-950/40 p-4 sm:col-span-2 xl:col-span-1">
          <h4 className="mb-3 text-xs font-semibold uppercase tracking-wide text-slate-400">
            Contributing factors
          </h4>
          {breakdown.length > 0 || observations.length > 0 ? (
            <ul className="space-y-2 text-sm text-slate-300">
              {breakdown.map(({ label, points }, i) => (
                <li key={`score-${i}`} className="flex gap-2.5 rounded-lg bg-slate-900/60 px-3 py-2">
                  <span className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${style.dot}`} />
                  <span className="flex-1">{label}</span>
                  <span className="shrink-0 font-mono text-xs text-slate-400">{points > 0 ? `+${points}` : points} pts</span>
                </li>
              ))}
              {observations.map((factor, i) => (
                <li key={`finding-${i}`} className="rounded-lg bg-slate-900/60 px-3 py-2">
                  {factor.replace(/^(\d+) overlaid text regions? detected \(stamp\/watermark\) - review for overlay forgery\.$/i,
                    "Possible stamps or watermarks detected in $1 text region(s). This saved score counted the OCR classification.")}
                </li>
              ))}
            </ul>
          ) : (
            <p className="flex flex-1 items-center justify-center rounded-lg border border-dashed border-slate-800 p-4 text-center text-sm text-slate-500">
              The available checks returned no scored indicators.
            </p>
          )}
        </div>
      </div>

      <div className="mt-5 grid grid-cols-1 gap-2 sm:grid-cols-2 2xl:grid-cols-3">
          {rows.map((r) => {
            const t = TONE[r.tone];
            return (
              <button
                type="button"
                key={r.key}
                onClick={() => onNavigate?.(dashboardTargets[r.key])}
                aria-label={`Open ${r.name} section`}
                disabled={!dashboardTargets[r.key] || !onNavigate}
                className={`flex cursor-pointer items-center justify-between gap-3 rounded-lg border border-l-2 px-3 py-2.5 text-left text-sm transition-colors duration-200 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 disabled:cursor-default ${t.row}`}
              >
                <span className={t.text}>{r.name}</span>
                <span className={`inline-flex items-center gap-1.5 text-right font-medium ${t.text}`}>
                  <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${t.dot}`} />
                  {r.label}
                </span>
              </button>
            );
          })}
      </div>

      <Disclaimer>{risk.disclaimer}</Disclaimer>
    </div>
  );
}
