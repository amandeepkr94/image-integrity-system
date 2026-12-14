import { useCallback, useEffect, useRef, useState } from "react";
import { assetUrl, lookupDevice } from "../lib/api";

/**
 * Section 4 - the device panel: the phone's own reference photo shown at
 * phone proportions, the official gallery (front / back / side composites)
 * beside it, and the full configuration grouped the way spec sheets are.
 *
 * The frame is scaled from the device's real screen diagonal when the specs
 * report one, so a 6.8" Ultra renders visibly larger than a 6.1" compact.
 * When no photo is available nothing is invented - the frame stays an empty
 * outline and says so.
 *
 * The provider answers the search inside the case request; the full
 * configuration and gallery cost two more rate-limited calls and arrive a
 * little later, so while `enrichment_state` is "pending" the card re-fetches
 * every few seconds until they are in.
 */

// Summary spec keys worth promoting to the top of the list, in this order.
const PRIORITY_SPECS = [
  "display", "screen", "size", "dimensions", "chipset", "hardware", "processor", "cpu",
  "ram", "memory", "storage", "main camera", "camera", "battery", "os", "weight",
];

const POLL_MS = 8000;
const POLL_MAX = 12; // ~1.5 min: two provider calls at the free-plan gap, plus downloads

function screenInches(specs, groups) {
  const candidates = [
    ...Object.entries(specs || {}),
    ...Object.entries(groups?.Display || {}),
  ];
  for (const [key, value] of candidates) {
    if (!/display|screen|size/i.test(key)) continue;
    const match = String(value).match(/(\d\.?\d*)\s*(?:"|inch|in\b|”)/i);
    if (match) {
      const inches = parseFloat(match[1]);
      if (inches > 3 && inches < 15) return inches;
    }
  }
  return null;
}

function sortSpecs(specs) {
  const entries = Object.entries(specs || {});
  const rank = (key) => {
    const lower = key.toLowerCase();
    const index = PRIORITY_SPECS.findIndex((p) => lower.includes(p));
    return index === -1 ? PRIORITY_SPECS.length : index;
  };
  return entries.sort((a, b) => rank(a[0]) - rank(b[0]));
}

export default function PhonePreview({ model, manufacturer, caseId }) {
  const [state, setState] = useState({ loading: true, data: null, error: null });
  const [selectedImage, setSelectedImage] = useState(null);
  const polls = useRef(0);

  const load = useCallback(
    async (refresh = false, silent = false) => {
      if (!model) {
        setState({ loading: false, data: null, error: null });
        return;
      }
      if (!silent) {
        setState({ loading: true, data: null, error: null });
        setSelectedImage(null);
      }
      try {
        const data = await lookupDevice({ model, manufacturer, caseId, refresh });
        setState({ loading: false, data, error: null });
      } catch {
        if (!silent) {
          setState({ loading: false, data: null, error: "Device reference is unavailable. Try again later." });
        }
      }
    },
    [model, manufacturer, caseId],
  );

  useEffect(() => {
    polls.current = 0;
    // Device lookup is the external synchronization this effect owns.
    // oxlint-disable-next-line react/set-state-in-effect
    load();
  }, [load]);

  // Poll while the provider is still filling in the configuration/gallery.
  const pending = state.data?.enrichment_state === "pending";
  useEffect(() => {
    if (!pending || polls.current >= POLL_MAX) return undefined;
    const timer = setTimeout(() => {
      polls.current += 1;
      load(false, true);
    }, POLL_MS);
    return () => clearTimeout(timer);
  }, [pending, state.data, load]);

  if (!model) {
    return (
      <p className="text-sm text-slate-500">
        No device/camera model was recorded in this image's metadata, so there is nothing to look up.
      </p>
    );
  }

  const { loading, data, error } = state;
  const specs = sortSpecs(data?.specs);
  const groups = data?.spec_groups || {};
  const groupNames = Object.keys(groups);
  const gallery = data?.gallery || [];
  const inches = screenInches(data?.specs, groups);
  // 6.1" is the reference size; clamp so an outlier can't blow up the layout.
  const scale = inches ? Math.min(1.18, Math.max(0.82, inches / 6.1)) : 1;
  const heroImage = selectedImage || data?.image_url;
  // With no photo there is nothing to show at real size, so the empty outline
  // stays small instead of leaving a 470 px tall blank frame in the report.
  const noPhoto = !loading && !heroImage;
  const frameWidth = noPhoto ? 130 : Math.round(230 * scale);
  const frameHeight = Math.round(frameWidth * 2.05);

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-[auto_1fr]">
      {/* ---- photo column ---------------------------------------------- */}
      <div className="flex flex-col items-center gap-3">
        <div
          className="relative shrink-0 overflow-hidden rounded-[2rem] border-2 border-slate-700 bg-slate-950 shadow-lg shadow-black/40"
          style={{ width: frameWidth, height: frameHeight }}
        >
          {/* earpiece / notch bar, so an empty frame still reads as a phone */}
          <div className="absolute left-1/2 top-2.5 z-10 h-1.5 w-14 -translate-x-1/2 rounded-full bg-slate-700" />

          {loading && (
            <div className="flex h-full items-center justify-center text-xs text-slate-600">
              Loading…
            </div>
          )}

          {/* Product shots come on a white background; fill the frame, don't crop. */}
          {!loading && heroImage && (
            <img
              src={assetUrl(heroImage)}
              alt={data?.model_name || model}
              className="h-full w-full bg-white object-contain px-1 pb-1 pt-5"
            />
          )}

          {!loading && data && !heroImage && (
            <div className="flex h-full flex-col items-center justify-center gap-2 px-3 text-center">
              <svg className="h-6 w-6 text-slate-700" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6">
                <rect x="3" y="4" width="18" height="16" rx="2" />
                <path strokeLinecap="round" d="m3 3 18 18" />
              </svg>
              <span className="text-[10px] leading-tight text-slate-600">
                Reference photo not available
              </span>
            </div>
          )}
        </div>

        {inches && (
          <span className="rounded-full border border-slate-700 px-2 py-0.5 text-[11px] text-slate-400">
            {inches}" display
          </span>
        )}

        {/* Gallery: official front / back / side composites. Click to show
            one in the frame; the first tile restores the main image. */}
        {gallery.length > 0 && (
          <div className="flex max-w-[260px] flex-wrap justify-center gap-2">
            {[{ url: data.image_url, caption: "Main image" }, ...gallery.filter((g) => g.url !== data.image_url)].map(
              (g) => (
                <button
                  key={g.url}
                  type="button"
                  onClick={() => setSelectedImage(g.url)}
                  title={g.caption || "Official product photo"}
                  className={`h-16 w-16 overflow-hidden rounded-lg border bg-white transition-colors ${
                    heroImage === g.url ? "border-cyan-400" : "border-slate-700 hover:border-slate-500"
                  }`}
                >
                  <img src={assetUrl(g.url)} alt={g.caption || ""} className="h-full w-full object-contain" />
                </button>
              ),
            )}
          </div>
        )}
      </div>

      {/* ---- details column -------------------------------------------- */}
      <div className="min-w-0">
        {loading && <p className="text-sm text-slate-500">Resolving device reference…</p>}

        {error && <p className="text-sm text-rose-400">{error}</p>}

        {!loading && data && !data.matched && (
          <>
            <p className="text-sm text-slate-300">Reference photo not available for this model.</p>
            <p className="mt-1 text-xs leading-relaxed text-slate-500">No device reference is available for this model.</p>
            <p className="mt-3 text-xs text-slate-500">
              EXIF model string: <span className="font-mono text-slate-300">{model}</span>
            </p>
            <button
              type="button"
              onClick={() => load(true)}
              className="mt-3 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-300 transition-colors hover:border-cyan-500/50 hover:text-cyan-300"
            >
              Retry lookup
            </button>
          </>
        )}

        {!loading && data?.matched && (
          <>
            <div className="flex flex-wrap items-baseline gap-x-2">
              <h4 className="text-lg font-semibold text-slate-100">{data.model_name}</h4>
              <span
                className={`rounded-full border px-1.5 py-0.5 text-[10px] ${
                  data.match_confidence === "exact"
                    ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
                    : "border-amber-500/30 bg-amber-500/10 text-amber-400"
                }`}
              >
                {data.match_confidence}
              </span>
              {pending && (
                <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-700 px-2 py-0.5 text-[10px] text-slate-400">
                  <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-cyan-400" />
                  Loading more specifications &amp; photos…
                </span>
              )}
            </div>
            <p className="text-xs text-slate-500">
              {[data.brand, data.release_year].filter(Boolean).join(" · ")}
              {" · EXIF: "}
              <span className="font-mono">{model}</span>
            </p>

            {/* Summary rows from the search hit. */}
            <dl className="mt-3 grid grid-cols-1 gap-x-6 gap-y-1.5 sm:grid-cols-2">
              {specs.map(([key, value]) => (
                <div key={key} className="min-w-0 border-b border-slate-800/70 pb-1.5">
                  <dt className="text-[11px] uppercase tracking-wide text-slate-500">{key}</dt>
                  <dd className="text-sm text-slate-200">{value}</dd>
                </div>
              ))}
            </dl>

            {specs.length === 0 && groupNames.length === 0 && !pending && (
              <p className="mt-3 text-sm text-slate-500">
                No configuration details were returned for this model.
              </p>
            )}

            {/* Full configuration, one block per spec-sheet group. */}
            {groupNames.length > 0 && (
              <div className="mt-5 grid grid-cols-1 gap-4 md:grid-cols-2">
                {groupNames.map((name) => (
                  <section key={name} className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
                    <h5 className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-cyan-300/80">
                      {name}
                    </h5>
                    <dl className="space-y-1.5">
                      {Object.entries(groups[name]).map(([key, value]) => (
                        <div key={key} className="grid grid-cols-[92px_1fr] gap-2 text-xs">
                          <dt className="text-slate-500">{key}</dt>
                          <dd className="min-w-0 break-words text-slate-200">{value}</dd>
                        </div>
                      ))}
                    </dl>
                  </section>
                ))}
              </div>
            )}

            {data.enrichment_state === "failed" && (
              <p className="mt-3 text-xs text-amber-400/90">
                More specifications and photos could not be loaded. Use Refresh to try again later.
              </p>
            )}

            <p className="mt-3 flex flex-wrap items-center gap-x-2 text-[10px] text-slate-600">
              <span>
                Identifies a device model only, not a person.
              </span>
              <button
                type="button"
                onClick={() => load(true)}
                className="rounded border border-slate-800 px-1.5 py-0.5 text-slate-500 transition-colors hover:border-cyan-500/50 hover:text-cyan-300"
                title="Refresh device specifications and photos"
              >
                Refresh
              </button>
            </p>
          </>
        )}
      </div>
    </div>
  );
}
