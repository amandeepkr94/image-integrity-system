import { useCallback, useEffect, useState } from "react";
import { applyTechnique, assetUrl, fetchTechniques } from "../lib/api";
import { Card } from "./ui";

/**
 * Module 13 - Forensic Image Enhancement.
 *
 * The technique list and every control come from GET /api/techniques, so the
 * backend's TECHNIQUES table is the single source of truth - which is also
 * why removing a technique there removes it from this panel. Previews are on
 * demand and are never written into the case report.
 */

function defaultsFor(technique) {
  return Object.fromEntries(
    Object.entries(technique?.params || {}).map(([key, spec]) => [key, spec.default])
  );
}

function prettyOption(value) {
  return String(value).replace(/_/g, " ");
}

/** One single-series luminance histogram: 64 thin bars, one hue, hover for the bin. */
function Histogram({ bins, title, tone }) {
  if (!bins) return null;
  const width = 256 / bins.length;
  return (
    <div>
      <p className="mb-1 text-[11px] font-medium text-slate-500">{title}</p>
      <div
        className="flex h-16 items-end gap-px rounded-lg border border-slate-800 bg-slate-950/60 px-1 pt-1"
        role="img"
        aria-label={`${title} luminance histogram`}
      >
        {bins.map((v, i) => (
          <div
            key={i}
            className={`min-w-0 flex-1 rounded-t-sm ${tone}`}
            style={{ height: `${Math.max(2, v)}%` }}
            title={`Levels ${Math.round(i * width)}–${Math.round((i + 1) * width - 1)}: ${v}% of peak`}
          />
        ))}
      </div>
      <div className="mt-0.5 flex justify-between text-[10px] text-slate-600">
        <span>0 (black)</span>
        <span>255 (white)</span>
      </div>
    </div>
  );
}

function Control({ name, spec, value, onChange }) {
  if (spec.type === "bool") {
    return (
      <label className="flex items-center gap-2 text-xs text-slate-400" title={spec.help || undefined}>
        <input
          type="checkbox"
          checked={Boolean(value)}
          onChange={(e) => onChange(name, e.target.checked)}
          className="h-4 w-4 accent-cyan-400"
        />
        {spec.label}
      </label>
    );
  }
  if (spec.type === "select") {
    return (
      <label className="block" title={spec.help || undefined}>
        <span className="mb-1 block text-xs text-slate-400">{spec.label}</span>
        <select
          value={value ?? spec.default}
          onChange={(e) => onChange(name, e.target.value)}
          className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-sm text-slate-200 focus:border-cyan-400 focus:outline-none"
        >
          {spec.options.map((opt) => (
            <option key={opt} value={opt}>{prettyOption(opt)}</option>
          ))}
        </select>
      </label>
    );
  }
  const isInt = Number.isInteger(spec.step);
  return (
    <label className="block" title={spec.help || undefined}>
      <span className="mb-1 flex items-baseline justify-between text-xs">
        <span className="text-slate-400">{spec.label}</span>
        <span className="font-mono text-slate-300">
          {isInt ? Number(value ?? spec.default) : Number(value ?? spec.default).toFixed(2)}
        </span>
      </span>
      <input
        type="range"
        min={spec.min}
        max={spec.max}
        step={spec.step}
        value={value ?? spec.default}
        onChange={(e) => onChange(name, parseFloat(e.target.value))}
        className="w-full accent-cyan-400"
      />
    </label>
  );
}

/**
 * Renders as its own Card by default; with `embedded` it renders as a
 * section (divider + heading) inside the Image Enhancement card.
 */
export default function SpatialTechniquesPanel({ caseId, originalPreviewUrl, embedded = false }) {
  const [techniques, setTechniques] = useState([]);
  const [techniqueId, setTechniqueId] = useState(null);
  const [settings, setSettings] = useState({});
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [catalogError, setCatalogError] = useState(null);

  useEffect(() => {
    fetchTechniques()
      .then((data) => {
        const list = data.techniques || [];
        setTechniques(list);
        setCatalogError(null);
        if (list.length && !techniqueId) {
          setTechniqueId(list[0].id);
          setSettings(defaultsFor(list[0]));
        }
      })
      .catch(() => {
        setTechniques([]);
        setCatalogError("Image enhancement is unavailable right now. Try again later.");
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // A new case starts with a clean preview.
  useEffect(() => {
    setResult(null);
    setError(null);
  }, [caseId]);

  const technique = techniques.find((t) => t.id === techniqueId);

  const selectTechnique = useCallback(
    (id) => {
      setTechniqueId(id);
      setSettings(defaultsFor(techniques.find((t) => t.id === id)));
      setError(null);
    },
    [techniques]
  );

  const setParam = useCallback((name, value) => {
    setSettings((prev) => ({ ...prev, [name]: value }));
  }, []);

  if (!caseId) return null;

  if (techniques.length === 0) {
    const notice = (
      <p className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-300">
        {catalogError || "Loading technique catalog…"}
      </p>
    );
    return embedded ? (
      <section className="mt-6 border-t border-slate-800 pt-5">
        <h4 className="mb-3 text-sm font-semibold uppercase tracking-wide text-slate-300">
          Forensic Enhancement Techniques
        </h4>
        {notice}
      </section>
    ) : (
      <Card title="Image Enhancement">{notice}</Card>
    );
  }

  const apply = async () => {
    setBusy(true);
    setError(null);
    try {
      const next = await applyTechnique(caseId, techniqueId, settings);
      setResult(next);
      setSettings(next.settings || settings);
      if (!next.available) setError("A preview could not be created for this image. Try another enhancement.");
    } catch (err) {
      setError(err?.response?.status === 410
        ? "This report has expired. Upload the image again to create a preview."
        : "A preview could not be created. Try again later.");
    } finally {
      setBusy(false);
    }
  };

  const reset = () => {
    setSettings(defaultsFor(technique));
    setError(null);
  };

  const preview = result?.available ? result.preview_url : null;
  const showingCurrent = result?.technique === techniqueId;
  const histogram = showingCurrent ? result?.histogram : null;

  const body = (
    <>
      <div className="mb-4 flex flex-wrap gap-1.5">
        {techniques.map((t, i) => (
          <button
            key={t.id}
            type="button"
            onClick={() => selectTechnique(t.id)}
            className={`rounded-lg border px-2.5 py-1 text-xs transition-colors ${
              t.id === techniqueId
                ? "border-cyan-400/60 bg-cyan-500/10 text-cyan-300"
                : "border-slate-700 text-slate-400 hover:border-slate-500 hover:text-slate-200"
            }`}
          >
            <span className="mr-1 font-mono text-[10px] opacity-70">{i + 1}</span>
            {t.label}
          </button>
        ))}
      </div>
      {technique?.summary && (
        <p className="mb-4 text-xs leading-relaxed text-slate-500">{technique.summary}</p>
      )}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div>
          <p className="mb-1 text-xs font-medium text-slate-500">Original (analyzed)</p>
          <div className="aspect-video overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
            {originalPreviewUrl && (
              <img src={originalPreviewUrl} alt="Original" className="h-full w-full object-contain" />
            )}
          </div>
        </div>
        <div>
          <p className="mb-1 text-xs font-medium text-slate-500">
            {showingCurrent && result?.technique_label ? result.technique_label : "Technique preview"}
            {" "}(not analyzed)
          </p>
          <div className="relative aspect-video overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
            {preview && showingCurrent ? (
              <img src={assetUrl(preview)} alt="Technique preview" className="h-full w-full object-contain" />
            ) : (
              <div className="flex h-full items-center justify-center px-4 text-center text-xs text-slate-600">
                {technique ? `Set the parameters and click Apply to render “${technique.label}”.` : ""}
              </div>
            )}
            {busy && (
              <div className="absolute inset-0 flex items-center justify-center bg-slate-950/60 text-xs text-slate-300">
                Rendering…
              </div>
            )}
          </div>
        </div>
      </div>

      {histogram && (
        <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Histogram bins={histogram.before} title="Luminance histogram — before" tone="bg-slate-500" />
          <Histogram bins={histogram.after} title="Luminance histogram — after" tone="bg-cyan-400" />
        </div>
      )}

      {technique && (
        <div className="mt-4 grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-2">
          {Object.entries(technique.params).map(([name, spec]) => (
            <Control key={name} name={name} spec={spec} value={settings[name]} onChange={setParam} />
          ))}
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={apply}
          disabled={busy || !technique}
          className="rounded-lg bg-cyan-500 px-3.5 py-2 text-sm font-medium text-slate-950 transition-colors hover:bg-cyan-400 disabled:cursor-wait disabled:opacity-60"
        >
          {busy ? "Applying…" : "Apply technique"}
        </button>
        <button
          type="button"
          onClick={reset}
          disabled={busy}
          className="rounded-lg border border-slate-700 px-3.5 py-2 text-sm text-slate-300 transition-colors hover:border-slate-500 disabled:opacity-60"
        >
          Reset to defaults
        </button>
      </div>

      {error && (
        <p className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-sm text-rose-400">
          {error}
        </p>
      )}

      {showingCurrent && result?.steps_applied?.length > 0 && (
        <p className="mt-3 text-xs text-slate-500">Applied: {result.steps_applied.join(" · ")}</p>
      )}
    </>
  );

  if (embedded) {
    return (
      <section className="mt-6 border-t border-slate-800 pt-5">
        <h4 className="text-sm font-semibold uppercase tracking-wide text-slate-300">
          Forensic Enhancement Techniques
        </h4>
        <p className="mb-4 mt-0.5 text-xs text-slate-500">
          Adjust the controls to create a viewing preview. The original image is unchanged.
        </p>
        {body}
      </section>
    );
  }

  return (
    <Card
      title="Image Enhancement"
      subtitle="Non-destructive viewing aids; the original is what gets analyzed"
    >
      {body}
    </Card>
  );
}
