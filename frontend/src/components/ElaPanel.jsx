import { assetUrl } from "../lib/api";
import { Card, Disclaimer, Field, Pill } from "./ui";

export default function ElaPanel({ ela, originalPreviewUrl }) {
  if (!ela) return null;

  if (!ela.applicable) {
    return (
      <Card title="Error Level Analysis (ELA)">
        <p className="text-sm text-slate-400">{ela.message}</p>
      </Card>
    );
  }

  // Older reports have no counts_toward_risk key; they were JPEG-only.
  const png = ela.coverage === "png_pixel_residual";
  const informational = ela.counts_toward_risk === false;
  const heatmap = assetUrl(ela.heatmap_url);

  return (
    <Card title={png ? "PNG pixel variation" : "Error Level Analysis (ELA)"}>
      {informational && (
        <div className="mb-3">
          {!png && <Pill tone="neutral">Recompression preview only</Pill>}
          <p className="mt-2 text-sm text-slate-400">{ela.message}</p>
        </div>
      )}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div>
          <p className="mb-1 text-xs font-medium text-slate-500">Original</p>
          <div className="aspect-video overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
            {originalPreviewUrl && (
              <img src={originalPreviewUrl} alt="Original" className="h-full w-full object-contain" />
            )}
          </div>
        </div>
        <div>
          <p className="mb-1 text-xs font-medium text-slate-500">
            {png ? "Local pixel variation" : "ELA Heatmap"}{ela.display_gain ? ` (residual × ${ela.display_gain})` : ""}
          </p>
          <div className="aspect-video overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
            {heatmap && <img src={heatmap} alt={png ? "Local PNG pixel variation" : "ELA heatmap"} className="h-full w-full object-contain" />}
          </div>
        </div>
      </div>
      <div className="mt-4">
        {(!informational || !ela.coverage) && ela.suspicious_score != null && (
          <Field
            label={informational ? "Residual score (reference only)" : "Local ELA review score"}
            value={`${ela.suspicious_score} / 100`}
          />
        )}
        <Field label="Mean residual error" value={ela.mean_error} />
        <Field label="Std. deviation of error" value={ela.std_error} />
        {ela.suspicious_region_note && <Field label="Region note" value={ela.suspicious_region_note} />}
      </div>
      <Disclaimer>{ela.disclaimer}</Disclaimer>
    </Card>
  );
}
