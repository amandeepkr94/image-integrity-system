import { assetUrl, errorMessage, fetchStegoRecoveryOptions, recoverStegoPassword, runDeepStegoScan } from "../lib/api";
import { Card, Disclaimer, Field, Pill } from "./ui";
import { useEffect, useRef, useState } from "react";

const CHECK_TONE = {
  suspicious: "warning",
  review: "neutral",
  clear: "ok",
  not_applicable: "not_available",
};

const CHECK_LABEL = {
  unavailable: "Unavailable",
  limited: "Limited",
  suspicious: "Indicator",
  review: "Review",
  clear: "No indicator",
  not_applicable: "N/A",
};

function pct(value) {
  return value === null || value === undefined ? null : `${(value * 100).toFixed(1)}%`;
}

function findingText(value) {
  return String(value ?? "")
    .replace(/\bAletheia\b/gi, "Statistical analysis")
    .replace(/\bStegoVeritas\b/gi, "File inspection")
    .replace(/\bzsteg\b/gi, "Hidden-data scan")
    .replace(/\bBinwalk\b/gi, "File-signature scan")
    .replace(/\bStegSeek\b/gi, "Password recovery");
}

function ExternalToolCard({ tool, accent }) {
  if (!tool) return null;
  const outcome = tool.outcome;
  const completed = tool.status === "completed";
  const notApplicable = tool.status === "not_applicable";
  const tone = outcome === "suspicious" ? "warning" : outcome === "review" ? "neutral" : completed ? "ok" : "not_available";
  const label = outcome === "suspicious"
    ? "Indicator"
    : outcome === "review"
      ? "Review"
      : completed
        ? "No indicator"
        : notApplicable
          ? "N/A"
        : tool.status === "timed_out"
          ? "Timed out"
          : "Coverage limited";
  const findings = tool.findings || [];
  const textCandidates = tool.text_candidates || [];

  return (
    <div className={`overflow-hidden rounded-xl border ${accent}`}>
      <div className="flex items-start justify-between gap-3 border-b border-white/[0.06] px-4 py-3">
        <div>
          <p className="text-sm font-semibold text-slate-100">{tool.engine}</p>
          <p className="mt-0.5 text-xs text-slate-500">
            {tool.mode || "Forensic scan"}
            {tool.version ? ` · v${tool.version.replace(/^v/i, "")}` : ""}
          </p>
        </div>
        <Pill tone={tone}>{label}</Pill>
      </div>
      <div className="space-y-3 px-4 py-3">
        <p className="text-sm leading-relaxed text-slate-300">{tool.message}</p>
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-500">
          {tool.duration_ms !== null && tool.duration_ms !== undefined && <span>Runtime: {(tool.duration_ms / 1000).toFixed(2)}s</span>}
          <span>Findings: {tool.finding_count || 0}</span>
          {tool.signature_count !== undefined && <span>Signatures scanned: {tool.signature_count}</span>}
          {tool.artifact_count !== undefined && <span>Artifacts retained: {tool.artifact_count}</span>}
          {tool.candidate_count !== undefined && <span>Text candidates: {tool.candidate_count}</span>}
        </div>
        {findings.length > 0 && (
          <ul className="space-y-1.5 text-xs text-slate-300">
            {findings.slice(0, 8).map((finding, index) => (
              <li key={`${tool.engine}-${index}`} className="rounded-lg border border-slate-800/80 bg-slate-950/50 px-2.5 py-2">
                {typeof finding === "string"
                  ? finding
                  : `${finding.layout || finding.offset_hex || finding.offset || "Finding"}: ${finding.description}`}
              </li>
            ))}
          </ul>
        )}
        {textCandidates.map((candidate, index) => (
          <div key={`${candidate.name}-${index}`} className="rounded-lg border border-amber-500/20 bg-amber-500/[0.06] p-2.5">
            <p className="text-[10px] font-semibold uppercase tracking-wide text-amber-300/80">Recovered text candidate · {candidate.name}</p>
            <pre className="mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-words font-mono text-xs text-amber-100">{candidate.text}</pre>
          </div>
        ))}
        {tool.limitation && <p className="text-xs leading-relaxed text-slate-500">{tool.limitation}</p>}
      </div>
    </div>
  );
}

function DeepToolSummary({ tools }) {
  const entries = Object.values(tools || {});
  if (!entries.length) return null;
  return (
    <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
      {entries.map((tool) => {
        const tone = tool.outcome === "suspicious" || tool.outcome === "payload_recovered"
          ? "warning"
          : tool.status === "completed" && tool.outcome === "no_indicator"
            ? "ok"
            : "neutral";
        const label = tool.outcome === "payload_recovered"
          ? "Payload recovered"
          : tool.outcome === "suspicious"
            ? "Indicator"
            : tool.status === "completed" && tool.outcome === "no_indicator"
              ? "No indicator"
              : tool.status === "not_applicable"
                ? "N/A"
                : tool.status === "unavailable"
                  ? "Unavailable"
                  : tool.status || "Review";
        return (
          <div key={tool.engine} className="rounded-xl border border-slate-800 bg-slate-950/45 p-3">
            <div className="flex items-start justify-between gap-2">
              <p className="text-xs font-semibold text-slate-200">{tool.engine}</p>
              <Pill tone={tone}>{label}</Pill>
            </div>
            <p className="mt-2 text-xs leading-relaxed text-slate-400">{tool.message}</p>
            {tool.models && (
              <div className="mt-2 grid grid-cols-2 gap-1">
                {Object.entries(tool.models).map(([name, score]) => (
                  <span key={name} className="rounded-md bg-slate-900 px-2 py-1 font-mono text-[10px] text-violet-200">
                    {name}: {(score.probability * 100).toFixed(1)}%
                  </span>
                ))}
              </div>
            )}
            {tool.text_preview && (
              <pre className="mt-2 max-h-24 overflow-auto whitespace-pre-wrap break-words rounded-md bg-slate-900 p-2 font-mono text-[10px] text-amber-100">
                {tool.text_preview}
              </pre>
            )}
            {tool.artifact_url && (
              <a href={assetUrl(tool.artifact_url)} download={tool.artifact_name || "payload.bin"} className="mt-2 inline-block text-xs font-semibold text-violet-300 underline">
                {tool.outcome === "payload_recovered" ? "Download recovered file" : "Download candidate for review"}
              </a>
            )}
            {tool.findings?.length > 0 && (
              <ul className="mt-2 space-y-1 break-words text-xs text-slate-300">
                {tool.findings.slice(0, 8).map((finding, index) => <li key={index}>{typeof finding === "string" ? finding : `${finding.field}: ${finding.value}`}</li>)}
              </ul>
            )}
          </div>
        );
      })}
    </div>
  );
}

function DeepScanControls({ stego, caseId, onUpdated }) {
  const [busy, setBusy] = useState(false);
  const [passwordBusy, setPasswordBusy] = useState(false);
  const [phase, setPhase] = useState("");
  const [error, setError] = useState(null);
  const deep = stego.deep_scan;
  const password = stego.password_recovery;
  const [options, setOptions] = useState(deep?.password_recovery_options || null);
  const [wordlist, setWordlist] = useState(null);
  const [wordlistSource, setWordlistSource] = useState("builtin");
  const wordlistRef = useRef(null);

  useEffect(() => {
    if (!caseId) return;
    let active = true;
    fetchStegoRecoveryOptions(caseId).then((value) => {
      if (active) {
        setOptions(value);
        if (!value.builtin_available) setWordlistSource("custom");
      }
    }).catch((err) => {
      if (active) setError(errorMessage(err, "Cannot check recovery availability."));
    });
    return () => { active = false; };
  }, [caseId]);

  async function runDeep() {
    setBusy(true);
    setPhase("Scanning & extracting…");
    setError(null);
    try {
      const result = await runDeepStegoScan(caseId);
      setOptions(result.steganography?.deep_scan?.password_recovery_options || options);
      onUpdated?.(result);
      const recoveryOptions = result.steganography?.deep_scan?.password_recovery_options || options;
      if (recoveryOptions?.supported && recoveryOptions.available && !result.steganography?.payload_recovery?.recovered) {
        if (wordlistSource === "builtin" && !recoveryOptions.builtin_available) {
          setError("Scan completed. The default dictionary is unavailable; upload a custom TXT wordlist for password recovery.");
        } else {
          if (wordlistSource === "custom" && !wordlistRef.current?.files?.[0]) {
            setError("Deep Scan completed. Upload a custom TXT wordlist to also run password recovery.");
            return;
          }
          setPhase("Trying dictionary & recovering…");
          const file = wordlistSource === "custom" ? wordlistRef.current?.files?.[0] || null : null;
          const recovery = await recoverStegoPassword(caseId, wordlistSource, file);
          onUpdated?.(recovery);
        }
      }
    } catch (err) {
      setError(errorMessage(err, "Deep steganography scan failed."));
    } finally {
      setBusy(false);
      setPhase("");
    }
  }

  async function runPasswordRecovery() {
    setPasswordBusy(true);
    setError(null);
    try {
      const file = wordlistSource === "custom" ? wordlistRef.current?.files?.[0] || null : null;
      const result = await recoverStegoPassword(caseId, wordlistSource, file);
      onUpdated?.(result);
    } catch (err) {
      setError(errorMessage(err, "Password recovery failed. Please try again."));
    } finally {
      setPasswordBusy(false);
    }
  }

  return (
    <div className="mb-4 rounded-xl border border-violet-500/25 bg-violet-500/[0.05] p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wider text-violet-200">Deep scan &amp; payload extraction</p>
          <p className="mt-1 max-w-3xl text-xs leading-relaxed text-slate-400">
            Searches the original image for hidden data and attempts supported extraction methods.
            Recovered text appears below; recovered files and candidates can be downloaded for review.
            For supported JPEG/BMP images, Deep Scan also tries the selected password dictionary when no payload has been recovered.
          </p>
        </div>
        <button
          type="button"
          onClick={runDeep}
          disabled={busy || passwordBusy || !caseId || !options}
          className="rounded-lg bg-violet-500 px-3 py-2 text-xs font-semibold text-white transition hover:bg-violet-400 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy ? phase : deep ? "Run deep scan again" : "Run deep scan & recover"}
        </button>
      </div>

      {deep && (
        <div className="mt-4 space-y-3">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Pill tone={deep.cross_verification?.status === "corroborated" ? "warning" : deep.status === "completed" ? "ok" : "neutral"}>
              {deep.cross_verification?.status === "corroborated" ? "Cross-verified" : deep.status}
            </Pill>
            <span className="text-slate-400">{deep.summary}</span>
          </div>
          <details className="rounded-lg border border-slate-800 p-3">
            <summary className="cursor-pointer text-xs text-slate-400">Detailed deep-scan results</summary>
            <div className="mt-3"><DeepToolSummary tools={deep.tools} /></div>
          </details>
        </div>
      )}

      {(options?.supported || deep?.password_recovery_recommended || password) && (
        <div className="mt-4 border-t border-violet-500/15 pt-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="text-xs font-semibold text-slate-200">Password recovery dictionary</p>
              <p className="text-[11px] text-slate-500">
                Choose the default dictionary or upload a TXT file for password recovery.
                {options?.custom_max_mb ? ` Maximum ${options.custom_max_mb} MB.` : ""}
              </p>
              {options?.available === false && <p className="text-xs text-amber-300">Password recovery is currently unavailable.</p>}
            </div>
            <button
              type="button"
              onClick={runPasswordRecovery}
              disabled={passwordBusy || busy || !caseId || !options?.available || (wordlistSource === "custom" ? !wordlist : !options?.builtin_available)}
              className="rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-xs font-semibold text-amber-200 hover:bg-amber-400/15 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {passwordBusy ? "Recovering hidden content…" : "Recover hidden content"}
            </button>
          </div>
          <fieldset disabled={busy || passwordBusy} className="mt-3 flex flex-wrap gap-4 text-xs text-slate-300">
            <legend className="mb-2 font-semibold">Password dictionary</legend>
            <label className="flex items-center gap-2"><input type="radio" name={`wordlist-${caseId}`} value="builtin" checked={wordlistSource === "builtin"} disabled={!options?.builtin_available} onChange={() => setWordlistSource("builtin")} />{options?.builtin_label || "Default dictionary"}{!options?.builtin_available ? " (unavailable)" : ""}</label>
            <label className="flex items-center gap-2"><input type="radio" name={`wordlist-${caseId}`} value="custom" checked={wordlistSource === "custom"} onChange={() => setWordlistSource("custom")} />Upload custom TXT wordlist</label>
          </fieldset>
          <div hidden={wordlistSource !== "custom"}>
            <input ref={wordlistRef} aria-label="Password recovery wordlist" type="file" accept=".txt,.lst,.dic" disabled={busy || passwordBusy} onChange={(event) => setWordlist(event.target.files?.[0] || null)} className="mt-3 block w-full text-xs text-slate-500 file:mr-3 file:rounded-md file:border-0 file:bg-slate-800 file:px-2.5 file:py-1.5 file:text-xs file:text-slate-300" />
            <p className="mt-2 text-[11px] text-slate-500">Use plain UTF-8 text with one password per line. The upload is deleted after this recovery attempt.</p>
          </div>
          {password && <p className="mt-2 text-xs text-slate-400">{
            password.recovered ? "Hidden content recovered."
              : password.status === "not_found" ? "No matching password was found in the selected dictionary."
              : password.status === "timed_out" ? "Recovery reached its time limit. Try a smaller dictionary or retry."
              : "Password recovery could not be completed."
          }</p>}
          {password?.text_preview && <pre className="mt-2 max-h-28 overflow-auto whitespace-pre-wrap rounded-md bg-slate-950 p-2 font-mono text-xs text-amber-100">{password.text_preview}</pre>}
        </div>
      )}

      {error && <p className="mt-3 rounded-lg border border-rose-500/25 bg-rose-500/10 p-2 text-xs text-rose-200">{error}</p>}
    </div>
  );
}

export default function SteganographyPanel({ stego, originalPreviewUrl, caseId, onStegoUpdated }) {
  if (!stego) return null;

  const checks = stego.checks || [];
  const analysed = stego.lsb_analysed_fraction;
  const unavailable = stego.available === false;
  const channelRates = Object.entries(stego.lsb_channel_embedding_rates || {});
  const alphaPrefix = stego.alpha_channel_prefix;
  const aletheia = stego.aletheia;
  const aletheiaScores = Object.entries(aletheia?.channel_scores || {});
  const externalTools = stego.external_tools;
  const verdict = stego.verdict;
  const verdictLabel = unavailable
    ? "Analysis unavailable"
    : verdict === "payload_recovered"
      ? "Hidden payload recovered"
      : stego.suspicious || verdict === "suspicious"
        ? "Hidden-data indicators found"
        : verdict === "review"
          ? "Finding for manual review"
        : verdict === "coverage_limited" || stego.analysis_status !== "complete"
          ? "No supported payload found · coverage limited"
          : "No supported payload found";
  const verdictTone = unavailable
    ? "not_available"
    : verdict === "payload_recovered" || stego.suspicious
      ? "warning"
      : verdict === "review"
        ? "neutral"
      : verdict === "coverage_limited" || stego.analysis_status !== "complete"
        ? "neutral"
        : "ok";

  return (
    <Card title="Steganography Detection">
      <DeepScanControls key={caseId} stego={stego} caseId={caseId} onUpdated={onStegoUpdated} />
      <div className="mb-3">
        <Pill tone={verdictTone}>{verdictLabel}</Pill>
        {stego.jpeg_dct && (
          <p className="mt-2 text-sm text-slate-300">{stego.jpeg_dct.message}</p>
        )}
      </div>

      {stego.indicators?.length > 0 && (
        <ul className="mb-3 space-y-1.5 text-sm text-amber-200">
          {stego.indicators.map((ind, i) => (
            <li key={i} className="flex gap-2">
              <span>•</span>
              {findingText(ind)}
            </li>
          ))}
        </ul>
      )}

      {(aletheia || externalTools) && (
        <details className="mb-4 rounded-xl border border-slate-800 p-3">
          <summary className="cursor-pointer text-sm text-slate-400">Detailed scan results</summary>
          <div className="mt-3">
      {aletheia && !(stego.jpeg_dct && aletheia.status === "not_applicable") && (
        <div className="mb-4 overflow-hidden rounded-xl border border-violet-500/25 bg-gradient-to-br from-violet-500/[0.09] via-slate-950/70 to-cyan-500/[0.06]">
          <div className="flex flex-wrap items-start justify-between gap-3 border-b border-violet-500/15 px-4 py-3">
            <div className="flex items-center gap-3">
              <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-violet-500/15 text-violet-300 ring-1 ring-violet-400/30">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-5 w-5">
                  <path strokeLinecap="round" strokeLinejoin="round" d="M4 12s3-5 8-5 8 5 8 5-3 5-8 5-8-5-8-5Z" />
                  <circle cx="12" cy="12" r="2.3" />
                </svg>
              </span>
              <div>
                <p className="text-sm font-semibold text-slate-100">Aletheia forensic scan</p>
                <p className="text-xs text-slate-500">{aletheia.mode || "Structural steganalysis"}</p>
              </div>
            </div>
            <Pill
              tone={
                aletheia.status === "suspicious"
                  ? "warning"
                  : aletheia.status === "review"
                    ? "neutral"
                    : aletheia.status === "no_indicator"
                      ? "ok"
                      : "not_available"
              }
            >
              {aletheia.status === "suspicious"
                ? "Indicator"
                : aletheia.status === "review"
                  ? "Review"
                  : aletheia.status === "no_indicator"
                    ? "No indicator"
                    : "Coverage limited"}
            </Pill>
          </div>
          <div className="space-y-3 px-4 py-3">
            <p className="text-sm leading-relaxed text-slate-300">{aletheia.message}</p>
            {aletheiaScores.length > 0 && (
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                {aletheiaScores.map(([channel, score]) => (
                  <div key={channel} className="rounded-lg border border-slate-800/80 bg-slate-950/60 px-3 py-2">
                    <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">{channel}</p>
                    <p className="mt-0.5 font-mono text-sm text-violet-200">{pct(score)}</p>
                  </div>
                ))}
              </div>
            )}
            <div className="grid gap-2 text-xs text-slate-500 sm:grid-cols-2">
              <p><span className="text-slate-400">Coverage:</span> {aletheia.coverage}</p>
              <p><span className="text-slate-400">Limit:</span> {aletheia.limitation}</p>
            </div>
          </div>
        </div>
      )}

      {externalTools && (
        <div className="mb-4">
          <div className="mb-2 flex flex-wrap items-end justify-between gap-2">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wider text-slate-300">External forensic engines</p>
              
            </div>
            <Pill tone={externalTools.coverage_complete ? "ok" : "neutral"}>
              {externalTools.coverage_complete ? "Applicable scans completed" : "Partial coverage"}
            </Pill>
          </div>
          <div className="grid gap-3 lg:grid-cols-2 2xl:grid-cols-3">
            <ExternalToolCard
              tool={externalTools.stegoveritas}
              accent="border-fuchsia-500/25 bg-gradient-to-br from-fuchsia-500/[0.08] to-slate-950/70"
            />
            <ExternalToolCard
              tool={externalTools.zsteg}
              accent="border-emerald-500/25 bg-gradient-to-br from-emerald-500/[0.08] to-slate-950/70"
            />
            <ExternalToolCard
              tool={externalTools.binwalk}
              accent="border-cyan-500/25 bg-gradient-to-br from-cyan-500/[0.08] to-slate-950/70"
            />
          </div>
        </div>
      )}

          </div>
        </details>
      )}

      {stego.payload_recovery && (
        <div
          className={`mb-4 rounded-xl border p-3 ${
            stego.payload_recovery.confirmed || stego.payload_recovery.recovered
              ? "border-rose-500/40 bg-rose-500/10"
              : "border-slate-700 bg-slate-950/50"
          }`}
        >
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-300">
            {stego.payload_recovery.recovered
              ? "Recovered payload"
              : stego.payload_recovery.candidate
                ? "Unconfirmed LSB text candidate"
                : stego.payload_recovery.confirmed
                  ? "Recognized payload framing"
                  : "Payload read-back"}
          </p>
          {stego.payload_recovery.recovered && stego.payload_recovery.text ? (
            <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-950 p-3 font-mono text-sm text-rose-100">
              {stego.payload_recovery.text}
            </pre>
          ) : stego.payload_recovery.candidate && stego.payload_recovery.text ? (
            <>
              <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-950 p-3 font-mono text-sm text-slate-300">
                {stego.payload_recovery.text}
              </pre>
              <p className="mt-2 text-sm text-slate-400">{stego.payload_recovery.note}</p>
            </>
          ) : (
            <p className="mt-1 text-sm text-slate-400">{stego.payload_recovery.recovered ? "A file was recovered. A readable text preview is not available; download the file to inspect its contents." : stego.payload_recovery.note}</p>
          )}
          {stego.payload_recovery.download_url && (
            <a href={assetUrl(stego.payload_recovery.download_url)} download={stego.payload_recovery.download_name || "recovered-payload.bin"} className="mt-3 inline-block rounded-lg bg-violet-500/20 px-3 py-2 text-xs font-semibold text-violet-200 underline">
              Download recovered payload
            </a>
          )}
          {stego.payload_recovery.method && (
            <details className="mt-2 text-xs text-slate-500">
              <summary className="cursor-pointer">{stego.payload_recovery.candidate ? "Read-back details" : "Recovery details"}</summary>
              <p className="mt-2">{stego.payload_recovery.method}</p>
              {stego.payload_recovery.length_bytes ? <p>{stego.payload_recovery.length_bytes} bytes</p> : null}
            </details>
          )}
        </div>
      )}

      {stego.lsb_preview_url && (
        <div className="mb-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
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
              LSB bit-plane{analysed && analysed < 1 ? ` (top ${Math.round(analysed * 100)}% of frame)` : ""}
            </p>
            <div className="aspect-video overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
              <img
                src={assetUrl(stego.lsb_preview_url)}
                alt="Least-significant-bit plane"
                className="h-full w-full object-contain"
                style={{ imageRendering: "pixelated" }}
              />
            </div>

          </div>
        </div>
      )}

      <details className="rounded-xl border border-slate-800 p-3">
        <summary className="cursor-pointer text-sm text-slate-400">Analysis measurements</summary>
        <div className="mt-3">
      {checks.length > 0 && (
        <ul className="mb-3 divide-y divide-slate-800/70 rounded-xl border border-slate-800">
          {checks.map((c) => (
            <li key={c.name} className="flex items-start gap-3 px-3 py-2 text-sm">
              <span className="w-24 shrink-0 pt-0.5">
                <Pill tone={CHECK_TONE[c.status] || "neutral"}>{CHECK_LABEL[c.status] || c.status}</Pill>
              </span>
              <span className="min-w-0">
                <span className="font-medium text-slate-200">{c.name}</span>
                <span className="block text-xs text-slate-400">{c.detail}</span>
              </span>
            </li>
          ))}
        </ul>
      )}

      <div>
        <Field
          label="Appended data after end-of-image"
          value={
            stego.trailing_data_bytes === null || stego.trailing_data_bytes === undefined
              ? null
              : `${stego.trailing_data_bytes.toLocaleString()} bytes`
          }
        />
        {stego.lsb_applicable && (
          <>
            <Field
              label="Pairs-of-values chi-square p"
              value={
                stego.lsb_chi_square_p_value === null || stego.lsb_chi_square_p_value === undefined
                  ? null
                  : stego.lsb_chi_square_p_value.toFixed(3)
              }
            />
            <Field label="Sequential LSB coverage" value={pct(stego.lsb_sequential_fraction)} />
            <Field label="Estimated LSB embedding rate" value={pct(stego.lsb_estimated_embedding_rate)} />
          </>
        )}
        {stego.lsb_channels_analysed?.length > 0 && (
          <Field label="Channels analyzed" value={stego.lsb_channels_analysed.join(", ")} />
        )}
        {alphaPrefix?.found && (
          <Field
            label="Alpha-channel symbol prefix"
            value={`${alphaPrefix.pixels.toLocaleString()} pixels · values ${alphaPrefix.minimum}-${alphaPrefix.maximum}`}
          />
        )}
      </div>

      {channelRates.length > 1 && (
        <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
          {channelRates.map(([channel, rate]) => (
            <div key={channel} className="rounded-lg border border-slate-800 bg-slate-950/50 px-3 py-2">
              <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">{channel}</p>
              <p className="mt-0.5 font-mono text-sm text-slate-200">{pct(rate) ?? "N/A"}</p>
            </div>
          ))}
        </div>
      )}

        </div>
      </details>

      <Disclaimer>Hidden-data indicators do not prove a concealed message. Incomplete checks cannot rule hidden content out.</Disclaimer>
    </Card>
  );
}
