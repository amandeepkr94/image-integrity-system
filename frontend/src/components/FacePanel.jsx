import { assetUrl } from "../lib/api";
import { Card } from "./ui";

export default function FacePanel({ faces, originalPreviewUrl }) {
  if (!faces) return null;
  const imageUrl = assetUrl(faces.annotated_image_url) || originalPreviewUrl;

  return (
    <Card title="Face / Object / Position Detection">
      <div className="grid grid-cols-1 gap-4 md:grid-cols-[1fr_auto]">
        <div className="aspect-video max-h-[420px] w-full overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
          {imageUrl && <img src={imageUrl} alt="Detections" className="h-full w-full object-contain" />}
        </div>
        <div className="min-w-[12rem] space-y-2">
          {Object.entries(faces.counts || {}).length === 0 && (
            <div className="rounded-xl border border-slate-800 bg-slate-950/40 px-4 py-5 text-center">
              <p className="text-2xl font-bold text-slate-300">{faces.available === false ? "—" : "0"}</p>
              <p className="mt-1 text-xs text-slate-500">{faces.available === false ? "Face analysis unavailable" : "faces detected"}</p>
            </div>
          )}
          {Object.entries(faces.counts || {}).map(([label, count]) => (
            <div key={label} className="flex items-center justify-between rounded-lg bg-slate-950/40 px-3 py-2 text-sm">
              <span className="text-slate-400">{label}</span>
              <span className="font-semibold text-slate-100">{count}</span>
            </div>
          ))}
        </div>
      </div>
      {faces.detections?.length > 0 && (
        <div className="mt-3 space-y-1 text-xs text-slate-500">
          {faces.detections.map((d, i) => (
            <p key={i}>
              {d.label} {i + 1}
              {typeof d.confidence === "number" && (
                <span className="ml-1 rounded border border-emerald-500/30 bg-emerald-500/10 px-1 text-[10px] text-emerald-400">
                  {Math.round(d.confidence * 100)}%
                </span>
              )}
              {" "}→ X: {d.x} Y: {d.y} W: {d.width} H: {d.height}
            </p>
          ))}
        </div>
      )}
      <p className="mt-3 text-xs text-slate-500">
        Face detections may be missed or mistaken and do not identify a person. Other objects are not assessed.
        {typeof faces.analysis_scale === "number" && faces.analysis_scale < 1 && " A reduced-resolution image was checked; small faces may be missed."}
      </p>
    </Card>
  );
}
