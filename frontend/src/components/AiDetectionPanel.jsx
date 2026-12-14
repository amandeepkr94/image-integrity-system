import { Card, Disclaimer, Pill } from "./ui";

function toneFor(percent) {
  if (percent === null || percent === undefined) return "neutral";
  if (percent < 30) return "ok";
  if (percent < 60) return "warning";
  return "danger";
}

const BAR = { ok: "bg-emerald-400", warning: "bg-amber-400", danger: "bg-rose-400", neutral: "bg-slate-600" };
const TEXT = { ok: "text-emerald-400", warning: "text-amber-400", danger: "text-rose-400", neutral: "text-slate-400" };

function DetectorScore({ label, percent }) {
  const available = Number.isFinite(percent);
  const tone = available ? toneFor(percent) : "neutral";
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
      <div className="mb-2 flex items-center justify-between gap-2 text-sm">
        <span className="text-slate-300">{label}</span>
        <span className={`font-semibold tabular-nums ${TEXT[tone]}`}>
          {available ? `${percent}%` : "Unavailable"}
        </span>
      </div>
      {available && (
        <div className="h-2 overflow-hidden rounded-full bg-slate-800" aria-hidden="true">
          <div className={`h-full rounded-full ${BAR[tone]}`} style={{ width: `${Math.min(100, Math.max(0, percent))}%` }} />
        </div>
      )}
    </div>
  );
}

function unavailableMessage(ai) {
  if (ai.status === "not_configured") return "AI and face-manipulation analysis is not enabled for this report.";
  if (ai.message) return ai.message;
  return "AI and face-manipulation analysis is unavailable for this image. Try again later.";
}

/**
 * AI-generated / deepfake analysis.
 *
 * One trained detector, so there is no consensus to show — just the score,
 * what the detector thinks produced the image, and an honest note that a
 * single vendor's answer has nothing corroborating it.
 */
export default function AiDetectionPanel({ ai }) {
  if (!ai) return null;

  return (
    <Card
      title="AI-Generated / Deepfake Analysis"
      subtitle={ai.provider ? `Model confidence from ${ai.provider}` : "AI generation and face-manipulation screening"}
    >
      {!ai.available ? (
        <p className="rounded-xl border border-slate-800/80 bg-slate-950/30 p-4 text-sm text-slate-400">
          {unavailableMessage(ai)}
        </p>
      ) : (
        <>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <DetectorScore label="AI generation" percent={ai.probability_percent} />
            <DetectorScore label="Face manipulation" percent={ai.face_manipulation_percent} />
          </div>

          {ai.likely_generator && (
            <div className="mt-3">
              <Pill tone="warning">Possible image generator: {ai.likely_generator}</Pill>
            </div>
          )}
        </>
      )}

      <Disclaimer>
        Treat these model scores as indicators for manual review.
        {ai.available && ai.provider === "Sightengine" && " Face-manipulation screening checks the two most prominent faces."}
      </Disclaimer>
    </Card>
  );
}
