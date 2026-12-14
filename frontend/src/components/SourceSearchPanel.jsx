import { useEffect, useMemo, useState } from "react";
import {
  addCaseSource,
  assetUrl,
  errorMessage,
  fetchCaseSources,
  removeCaseSource,
  updateCaseSource,
} from "../lib/api";
import { sourceSearchSummary } from "../lib/reportStatus";
import { Card, Pill } from "./ui";

const STATUS_TONE = { ok: "ok", error: "danger", not_configured: "not_available" };

const REGION_ICON = { full: "🖼️", subject: "🧍", background: "🏞️", manual: "🔗" };

const REGION_NAME = {
  full: "Full image",
  subject: "Subject",
  background: "Background",
  manual: "Entered by hand",
};

// Mirrors _ASSESSMENTS in backend/app/routers/history.py. Deliberately short,
// and deliberately without an "authentic"/"forged" option: this records where
// an image has been seen, which is not a claim about whether it was edited.
const ASSESSMENTS = [
  { value: "", label: "Kept for review" },
  { value: "possible_origin", label: "Possible earlier publication / origin" },
  { value: "republication", label: "Same image, republished" },
  { value: "related", label: "Related context" },
];

/**
 * Modules 07 + 11.
 *
 * The image is searched as three separate surfaces — the whole frame, the
 * subject with its background removed, and the background with the subject
 * painted out — because each one answers a different question. A tab per
 * surface keeps those answers from being read as one list.
 *
 * Two things this panel deliberately does not do: invent a similarity
 * percentage where the provider did not publish one, and present a date
 * guessed from a URL as though the provider had reported it. Both are
 * labelled for what they are.
 *
 * What a provider returns is a lead. Deciding which of thirty visually similar
 * pages is actually the earlier publication takes a person opening them, so
 * every match carries an Add control: open the link, judge it, and put it in
 * the report. Confirmed links are stored separately from the provider results
 * and print under their own heading in the PDF, with the name of whoever
 * vouched for them.
 */
export default function SourceSearchPanel({ search, split, caseId, initialSources, analysisHealth }) {
  const regions = search?.regions || [];
  const [active, setActive] = useState(regions[0]?.region || "full");
  const [sources, setSources] = useState(initialSources || []);
  const [busyUrl, setBusyUrl] = useState(null);
  const [error, setError] = useState(null);

  // Re-read from the server whenever the open case changes. The report prop
  // carries the list too, but it is a snapshot from load time and goes stale
  // the moment anything is added here.
  useEffect(() => {
    if (!caseId) return undefined;
    let cancelled = false;
    fetchCaseSources(caseId)
      .then((rows) => {
        if (!cancelled) setSources(rows);
      })
      .catch(() => {
        /* The panel still works from the report snapshot. */
      });
    return () => {
      cancelled = true;
    };
  }, [caseId]);

  const addedByUrl = useMemo(
    () => new Map(sources.map((s) => [s.url, s])),
    [sources],
  );

  async function handleAdd(match, region) {
    if (!caseId) return;
    setBusyUrl(match.url);
    setError(null);
    try {
      const saved = await addCaseSource(caseId, { region, ...match });
      setSources((prev) =>
        prev.some((s) => s.id === saved.id) ? prev : [...prev, saved],
      );
    } catch (err) {
      setError(errorMessage(err, "Could not add that source to the report."));
    } finally {
      setBusyUrl(null);
    }
  }

  async function handleRemove(source) {
    if (!caseId) return;
    setBusyUrl(source.url);
    setError(null);
    try {
      await removeCaseSource(caseId, source.id);
      setSources((prev) => prev.filter((s) => s.id !== source.id));
    } catch (err) {
      setError(errorMessage(err, "Could not remove that source."));
    } finally {
      setBusyUrl(null);
    }
  }

  async function handleAnnotate(source, patch) {
    if (!caseId) return;
    // Optimistic: typing a note should not wait on a round trip per keystroke
    // blur, and a failure puts the server's copy back.
    setSources((prev) => prev.map((s) => (s.id === source.id ? { ...s, ...patch } : s)));
    try {
      const saved = await updateCaseSource(caseId, source.id, {
        assessment: patch.assessment ?? source.assessment,
        note: patch.note ?? source.note,
      });
      setSources((prev) => prev.map((s) => (s.id === saved.id ? saved : s)));
    } catch (err) {
      setError(errorMessage(err, "Could not save that note."));
      setSources((prev) => prev.map((s) => (s.id === source.id ? source : s)));
    }
  }

  const region = regions.find((r) => r.region === active) || regions[0];
  const summary = sourceSearchSummary(search, analysisHealth);

  return (
    <Card
      title="Reverse Image & Online Source Analysis"
      subtitle="Find related images and possible earlier sources"
    >
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Pill tone={summary.tone}>{summary.label}</Pill>
        <Pill tone={sources.length ? "ok" : "neutral"}>
          {sources.length} confirmed in report
        </Pill>
        {split?.method && (
          <Pill tone={split.reliable ? "neutral" : "warning"}>
            Split: {split.method}
            {split.foreground_percent != null && ` · ${split.foreground_percent}% foreground`}
            {split.face_coverage_percent != null && ` · ${split.face_coverage_percent}% face covered`}
          </Pill>
        )}
      </div>

      {error && (
        <p className="mb-4 rounded-xl border border-rose-500/30 bg-rose-500/5 p-3 text-xs text-rose-300">
          {error}
        </p>
      )}

      {summary.message && (
        <p className="mb-4 rounded-xl border border-slate-800/80 bg-slate-950/30 p-4 text-sm text-slate-400">
          {summary.message}
        </p>
      )}

      {split?.message && !split.reliable && split.available === false && (
        <p className="mb-4 rounded-xl border border-slate-800/80 bg-slate-950/30 p-3 text-xs leading-relaxed text-slate-400">
          {split.message}
        </p>
      )}

      {split?.message && !split.reliable && split.available !== false && (
        <p className="mb-4 rounded-xl border border-amber-500/25 bg-amber-500/5 p-3 text-xs leading-relaxed text-amber-200/85">
          {split.message} Check the subject and background previews before interpreting their matches.
        </p>
      )}

      {regions.length > 0 && (
        <>
          <div className="flex flex-wrap gap-2">
            {regions.map((r) => (
              <button
                key={r.region}
                type="button"
                onClick={() => setActive(r.region)}
                className={`rounded-lg border px-3 py-2 text-sm transition-colors ${
                  r.region === active
                    ? "border-cyan-500/50 bg-cyan-500/10 text-cyan-300"
                    : "border-slate-800 text-slate-400 hover:border-slate-600"
                }`}
              >
                <span className="mr-1.5">{REGION_ICON[r.region]}</span>
                {r.label}
                <span className="ml-2 rounded-full bg-slate-800/80 px-1.5 py-0.5 text-[10px] text-slate-300">
                  {r.match_count}
                </span>
              </button>
            ))}
          </div>

          {region && (
            <RegionView
              key={`${caseId || "unsaved"}-${region.region}`}
              region={region}
              searchConfigured={Boolean(search?.configured)}
              caseId={caseId}
              addedByUrl={addedByUrl}
              busyUrl={busyUrl}
              onAdd={handleAdd}
            />
          )}
        </>
      )}

      <ConfirmedSources
        sources={sources}
        caseId={caseId}
        busyUrl={busyUrl}
        onAdd={handleAdd}
        onRemove={handleRemove}
        onAnnotate={handleAnnotate}
      />

      {search?.note && (
        <p className="mt-4 flex items-start gap-2.5 rounded-xl border border-sky-900/40 bg-sky-950/20 p-3 text-xs leading-relaxed text-sky-300/90">
          <span className="shrink-0 text-sm">ℹ️</span>
          <span>{search.note}</span>
        </p>
      )}
    </Card>
  );
}

function RegionView({ region, searchConfigured, caseId, addedByUrl, busyUrl, onAdd }) {
  // display_url is the transparent PNG for the subject cut-out; image_url is
  // the JPEG the providers are pointed at. Showing the JPEG here would put a
  // white matte over the one thing this view exists to let you judge.
  const image = assetUrl(region.display_url || region.image_url);
  const privacyNote = (region.providers || []).find((p) => p.privacy_note)?.privacy_note;
  const [searchDetailsOpen, setSearchDetailsOpen] = useState(true);
  const providers = region.providers || [];
  const hasCompletedProvider = providers.some((provider) => provider.status === "ok");

  return (
    <div className="mt-4 space-y-4">
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[220px_minmax(0,1fr)]">
        <div>
          {image ? (
            // A checkerboard behind the cut-out: with a transparent PNG it is
            // the only way to see whether the segmentation actually cut where
            // it should have.
            <div
              className="overflow-hidden rounded-xl border border-slate-800"
              style={{
                backgroundImage:
                  "linear-gradient(45deg,#1e293b 25%,transparent 25%),linear-gradient(-45deg,#1e293b 25%,transparent 25%),linear-gradient(45deg,transparent 75%,#1e293b 75%),linear-gradient(-45deg,transparent 75%,#1e293b 75%)",
                backgroundSize: "16px 16px",
                backgroundPosition: "0 0,0 8px,8px -8px,-8px 0",
              }}
            >
              <img
                src={image}
                alt={region.label}
                className="h-auto w-full object-contain"
                loading="lazy"
              />
            </div>
          ) : (
            <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-6 text-center text-xs text-slate-600">
              No image for this surface
            </div>
          )}
          {region.purpose && (
            <p className="mt-2 text-[11px] leading-relaxed text-slate-500">{region.purpose}</p>
          )}
        </div>

        <div className="min-w-0 space-y-3">
          {providers.length > 0 && (
            <details
              className="rounded-lg border border-slate-800 p-3"
              open={searchDetailsOpen}
              onToggle={(event) => setSearchDetailsOpen(event.currentTarget.open)}
            >
              <summary className="cursor-pointer text-xs text-slate-400">Search details</summary>
              <div className="mt-3 space-y-2">
                <div className="flex flex-wrap gap-2">
                  {providers.map((provider) => (
                    <Pill key={provider.id} tone={STATUS_TONE[provider.status] || "neutral"}>
                      {provider.name}
                      {provider.status === "ok"
                        ? ` · ${provider.match_count}`
                        : ` · ${provider.status.replace("_", " ")}`}
                    </Pill>
                  ))}
                </div>

                {providers
                  .filter((provider) => provider.message && provider.status !== "ok")
                  .map((provider) => (
                    <p key={provider.id} className="text-xs leading-relaxed text-slate-500">
                      <span className="text-slate-400">{provider.name}:</span> {provider.message}
                    </p>
                  ))}
              </div>
            </details>
          )}

          {privacyNote && (
            <p className="rounded-lg border border-amber-500/25 bg-amber-500/5 p-2.5 text-xs leading-relaxed text-amber-200/85">
              {privacyNote}
            </p>
          )}
        </div>
      </div>

      {region.matches?.length > 0 ? (
        <div className="overflow-x-auto rounded-xl border border-slate-800/80 bg-slate-950/40">
          <table className="w-full min-w-[820px] table-fixed text-left text-sm">
            <thead>
              <tr className="border-b border-slate-800 bg-slate-900/60 text-xs font-semibold uppercase tracking-wider text-slate-400">
                <th className="px-4 py-3">Match &amp; source</th>
                <th className="w-32 px-4 py-3">Domain</th>
                <th className="w-40 px-4 py-3">Date online</th>
                <th className="w-36 px-4 py-3 text-right">Found by</th>
                <th className="w-32 px-4 py-3 text-right">In report</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {region.matches.map((m, i) => (
                <tr key={`${m.url}-${i}`} className="transition-colors hover:bg-slate-800/30">
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-3">
                      {m.thumbnail ? (
                        <img
                          src={m.thumbnail}
                          alt=""
                          className="h-11 w-11 shrink-0 rounded-lg border border-slate-700/80 bg-slate-900 object-cover"
                          loading="lazy"
                          onError={(e) => {
                            e.currentTarget.style.display = "none";
                          }}
                        />
                      ) : (
                        <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg border border-slate-800 bg-slate-900 text-slate-600">
                          🔍
                        </div>
                      )}
                      <div className="min-w-0 flex-1">
                        <a
                          href={m.url}
                          target="_blank"
                          rel="noreferrer"
                          className="line-clamp-1 font-medium text-cyan-300 hover:text-cyan-200 hover:underline"
                          title={m.title || m.url}
                        >
                          {m.title || m.website || m.url}
                        </a>
                        <p className="mt-0.5 truncate font-mono text-xs text-slate-500">{m.url}</p>
                      </div>
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    <span
                      className="inline-block max-w-full truncate rounded-md border border-slate-700/50 bg-slate-800/80 px-2 py-1 text-xs font-medium text-slate-300"
                      title={m.website}
                    >
                      {m.website}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    {m.date_discovered ? (
                      <>
                        <span className="font-mono text-xs text-slate-300">
                          {m.date_discovered}
                        </span>
                        {/* Provenance matters: a crawl date reported by TinEye
                            and a date parsed out of a permalink are different
                            kinds of evidence against an EXIF capture date. */}
                        <span className="mt-0.5 block text-[10px] text-slate-600">
                          {m.date_source}
                        </span>
                      </>
                    ) : (
                      <span className="text-xs italic text-slate-600">Not published by source</span>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right">
                    <div className="flex flex-wrap justify-end gap-1">
                      {(m.found_by || []).map((name) => (
                        <span
                          key={name}
                          className={`rounded-full border px-2 py-0.5 text-[10px] ${
                            (m.found_by || []).length > 1
                              ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                              : "border-slate-700 bg-slate-800/60 text-slate-400"
                          }`}
                        >
                          {name}
                        </span>
                      ))}
                    </div>
                    {m.similarity_percent != null && (
                      <span className="mt-1 block text-[10px] text-slate-500">
                        {m.similarity_percent}% similar (provider-reported)
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right">
                    <AddControl
                      caseId={caseId}
                      added={addedByUrl.get(m.url)}
                      busy={busyUrl === m.url}
                      onAdd={() => onAdd(m, region.region)}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="rounded-xl border border-slate-800/80 bg-slate-950/30 p-4 text-sm text-slate-400">
          {region.message || (!searchConfigured
            ? "No search was run for this view because online source search is unavailable."
            : hasCompletedProvider
              ? "No public matches were returned by providers that completed this search."
              : "No provider completed a search for this view.")}
        </p>
      )}
    </div>
  );
}

/** Add control for one match row. Removing is done in the confirmed list below. */
function AddControl({ caseId, added, busy, onAdd }) {
  if (!caseId) {
    return <span className="text-[10px] italic text-slate-600">Save the case first</span>;
  }
  if (added) {
    return (
      <span className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2 py-1 text-xs font-medium text-emerald-300">
        ✓ In report
      </span>
    );
  }
  return (
    <button
      type="button"
      disabled={busy}
      onClick={onAdd}
      className="rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-1.5 text-xs font-medium text-cyan-300 transition-colors hover:border-cyan-400 hover:bg-cyan-500/20 disabled:opacity-50"
    >
      {busy ? "Adding…" : "+ Add"}
    </button>
  );
}

/**
 * The links that actually made it into the report, across all three surfaces,
 * plus anywhere to paste one this tool never found.
 */
function ConfirmedSources({ sources, caseId, busyUrl, onAdd, onRemove, onAnnotate }) {
  const [manualUrl, setManualUrl] = useState("");

  if (!caseId) return null;

  function submitManual(event) {
    event.preventDefault();
    const url = manualUrl.trim();
    if (!url) return;
    onAdd({ url }, "manual");
    setManualUrl("");
  }

  return (
    <div className="mt-6 rounded-xl border border-slate-800 bg-slate-950/30 p-4">
      <div className="mb-1 flex flex-wrap items-baseline justify-between gap-2">
        <h4 className="text-sm font-semibold text-slate-200">
          Sources confirmed for this report
        </h4>
        <span className="text-xs text-slate-500">
          {sources.length} link{sources.length === 1 ? "" : "s"}
        </span>
      </div>
      <p className="mb-3 text-xs leading-relaxed text-slate-500">
        Verify a source before adding it. Only confirmed links appear in the exported report.
      </p>

      {sources.length === 0 ? (
        <p className="rounded-lg border border-slate-800/80 bg-slate-950/40 p-3 text-xs text-slate-500">
          Nothing confirmed yet. Open the matches above, check them, and press Add on the ones
          that belong in the report.
        </p>
      ) : (
        <ul className="space-y-2">
          {sources.map((s) => (
            <li
              key={s.id}
              className="rounded-lg border border-slate-800 bg-slate-900/50 p-3"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <a
                    href={s.url}
                    target="_blank"
                    rel="noreferrer"
                    className="line-clamp-1 text-sm font-medium text-cyan-300 hover:text-cyan-200 hover:underline"
                    title={s.title || s.url}
                  >
                    {s.title || s.website || s.url}
                  </a>
                  <p className="mt-0.5 truncate font-mono text-[11px] text-slate-500">{s.url}</p>
                  <p className="mt-1 text-[10px] text-slate-500">
                    <span className="mr-1">{REGION_ICON[s.region] || "🔗"}</span>
                    {REGION_NAME[s.region] || s.region}
                    {s.found_by?.length > 0 && ` · found by ${s.found_by.join(", ")}`}
                    {s.date_discovered && ` · ${s.date_discovered} (${s.date_source || "date source not stated"})`}
                    {s.added_by && ` · added by ${s.added_by}`}
                  </p>
                </div>
                <button
                  type="button"
                  disabled={busyUrl === s.url}
                  onClick={() => onRemove(s)}
                  className="shrink-0 rounded-lg border border-slate-700 px-2 py-1 text-[11px] text-slate-400 transition-colors hover:border-rose-500/40 hover:text-rose-300 disabled:opacity-50"
                >
                  Remove
                </button>
              </div>

              <div className="mt-2 flex flex-col gap-2 sm:flex-row">
                <select
                  value={s.assessment || ""}
                  onChange={(e) => onAnnotate(s, { assessment: e.target.value })}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-300 focus:border-cyan-500/50 focus:outline-none"
                >
                  {ASSESSMENTS.map((a) => (
                    <option key={a.value} value={a.value}>
                      {a.label}
                    </option>
                  ))}
                </select>
                <input
                  type="text"
                  defaultValue={s.note || ""}
                  placeholder="Why this link matters (optional)"
                  // Saved on blur rather than per keystroke: one audit entry
                  // per thought, not per character.
                  onBlur={(e) => {
                    if ((e.target.value || "") !== (s.note || "")) {
                      onAnnotate(s, { note: e.target.value });
                    }
                  }}
                  className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-300 placeholder:text-slate-600 focus:border-cyan-500/50 focus:outline-none"
                />
              </div>
            </li>
          ))}
        </ul>
      )}

      <form onSubmit={submitManual} className="mt-3 flex flex-col gap-2 sm:flex-row">
        <input
          type="url"
          value={manualUrl}
          onChange={(e) => setManualUrl(e.target.value)}
          placeholder="https://… — a source you found outside this tool"
          className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-300 placeholder:text-slate-600 focus:border-cyan-500/50 focus:outline-none"
        />
        <button
          type="submit"
          disabled={!manualUrl.trim()}
          className="rounded-lg border border-slate-700 px-3 py-2 text-xs font-medium text-slate-300 transition-colors hover:border-cyan-500/40 hover:text-cyan-300 disabled:opacity-40"
        >
          Add link
        </button>
      </form>
    </div>
  );
}
