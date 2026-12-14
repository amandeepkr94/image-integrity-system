import { assetUrl } from "../lib/api";
import { editingCoverage } from "../lib/reportStatus";
import { Card, Disclaimer, Field, Pill } from "./ui";

const CHECK_TITLES = {
  clone_detection: "Copy-move / clone detection",
  noise_analysis: "Local noise consistency",
};

function statusDetails(status, available = true) {
  if (status === "review") return { tone: "warning", label: "Review recommended" };
  if (status === "no_indicator") return { tone: "ok", label: "No obvious indicator" };
  if (status === "limited") return { tone: "neutral", label: "Limited coverage" };
  if (status === "unavailable" || !available) return { tone: "neutral", label: "Unavailable" };
  if (status === "not_applicable") return { tone: "neutral", label: "Not applicable" };
  if (status === "skipped") return { tone: "neutral", label: "Skipped" };
  return { tone: "neutral", label: "Not assessed" };
}

const fallbackMessages = {
  review: "This check found a pattern for manual review.",
  no_indicator: "The assessed areas showed no obvious indicator for this check.",
  limited: "This check had limited usable image detail.",
  unavailable: "This check could not run for this report.",
};

export default function ManipulationPanel({ manipulation, originalPreviewUrl }) {
  if (!manipulation) {
    return (
      <Card title="Editing / Manipulation Indicators" subtitle="Review possible signs of image editing">
        <Pill tone="neutral">Not analyzed</Pill>
        <p className="mt-3 text-sm text-slate-400">This saved report predates the editing checks.</p>
      </Card>
    );
  }

  const { status, available, message, working_width: width, working_height: height, analysis_scale: scale } = manipulation;
  const overall = statusDetails(status, available);
  const coverage = editingCoverage(manipulation);
  const preview = assetUrl(manipulation.preview_url);
  const summary = status === "limited" && coverage.checks.length ? null : message || fallbackMessages[status];
  const reduced = Number.isFinite(scale) && scale > 0 && scale < 1;

  return (
    <Card title="Editing / Manipulation Indicators" subtitle="Review possible signs of image editing">
      <div className="flex flex-wrap items-center gap-2">
        <Pill tone={overall.tone}>{overall.label}</Pill>
        {coverage.summary && <span className="text-sm text-slate-300">{coverage.summary}</span>}
      </div>

      {summary && <p className="mt-3 text-sm leading-relaxed text-slate-300">{summary}</p>}

      {coverage.checks.length > 0 && (
        <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
          {coverage.checks.map(([key, check]) => {
            const title = check.title || CHECK_TITLES[key] || key.replaceAll("_", " ");
            const state = statusDetails(check.status);
            const reason = check.message || fallbackMessages[check.status];
            return (
              <div key={key} className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
                <p className="mb-2 text-sm font-medium text-slate-200">{title}</p>
                <Pill tone={state.tone}>{state.label}</Pill>
                {reason && <p className="mt-2 text-xs leading-relaxed text-slate-400">{reason}</p>}
                {key === "jpeg_recompression" && check.preview_url && (
                  <a href="#sec-ela" className="mt-2 inline-block text-xs text-cyan-300 underline">Inspect JPEG heatmap</a>
                )}
              </div>
            );
          })}
        </div>
      )}

      {preview && (
        <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
          {originalPreviewUrl && (
            <div>
              <p className="mb-1 text-xs font-medium text-slate-500">Original</p>
              <div className="aspect-video overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
                <img src={originalPreviewUrl} alt="Original image for editing review" className="h-full w-full object-contain" />
              </div>
            </div>
          )}
          <div>
            <p className="mb-1 text-xs font-medium text-slate-500">Candidate regions for review</p>
            <div className="aspect-video overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
              <img src={preview} alt="Candidate editing regions highlighted for manual review" className="h-full w-full object-contain" />
            </div>
          </div>
        </div>
      )}

      {(width > 0 && height > 0) || reduced ? (
        <div className="mt-3">
          {width > 0 && height > 0 && <Field label="Clone and noise analysis dimensions" value={`${width} × ${height} px`} />}
          {reduced && <p className="mt-1 text-xs text-slate-500">The checks used {Math.round(scale * 100)}% of the original dimensions. They may miss small details at this size.</p>}
        </div>
      ) : null}

      <p className="mt-4 text-xs leading-relaxed text-slate-500">
        {preview ? "Compare the marked areas with the original and the " : "See the "}
        <a href="#sec-ela" className="text-cyan-300 underline decoration-cyan-500/40 underline-offset-2 hover:text-cyan-200">ELA compression check</a>.
      </p>
      <Disclaimer>
        Use these findings to guide manual review. Editing can escape these checks.
      </Disclaimer>
    </Card>
  );
}
