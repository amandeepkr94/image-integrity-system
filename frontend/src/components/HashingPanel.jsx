import { useState } from "react";
import { Card, Pill } from "./ui";

/** One hash: label, the value in monospace, and a copy button. */
function HashRow({ label, value }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard can be blocked (non-HTTPS origin, permissions); the value is still selectable.
    }
  };

  return (
    <div className="flex flex-col gap-1 border-b border-slate-800/70 py-2 last:border-none sm:flex-row sm:items-center sm:gap-3">
      <span className="w-44 shrink-0 text-sm text-slate-500">{label}</span>
      <code className="min-w-0 flex-1 break-all rounded-md bg-slate-950/60 px-2 py-1 font-mono text-xs text-slate-200">
        {value || "—"}
      </code>
      {value && (
        <button
          type="button"
          onClick={copy}
          className="shrink-0 self-start rounded-md border border-slate-700 px-2 py-1 text-[11px] text-slate-400 transition-colors hover:border-cyan-500/50 hover:text-cyan-300 sm:self-auto"
        >
          {copied ? "Copied ✓" : "Copy"}
        </button>
      )}
    </div>
  );
}

export default function HashingPanel({ hashing, duplicate }) {
  if (!hashing) return null;
  const limited = hashing.phash_available === false ||
    (duplicate?.compared_hashes?.length > 0 && !duplicate.compared_hashes.includes("pHash"));
  return (
    <Card title="Image Hashing & Duplicate Detection">
      <p className="mb-2 text-xs leading-relaxed text-slate-500">
        Cryptographic digests identify exact file bytes. Perceptual hashes compare visual similarity and can help match resized or recompressed images.
      </p>
      <h3 className="mt-3 text-xs font-semibold uppercase tracking-wider text-slate-400">Cryptographic digests</h3>
      <HashRow label="SHA-256" value={hashing.sha256} />
      <HashRow label="SHA-384" value={hashing.sha384} />
      <HashRow label="SHA-512" value={hashing.sha512} />
      <HashRow label="SHA3-256" value={hashing.sha3_256} />
      <HashRow label="MD5 (legacy compatibility)" value={hashing.md5} />
      <h3 className="mt-3 text-xs font-semibold uppercase tracking-wider text-slate-400">Similarity fingerprints</h3>
      <HashRow label="pHash (perceptual)" value={hashing.phash} />
      <HashRow label="dHash (difference)" value={hashing.dhash} />
      <HashRow label="aHash (average)" value={hashing.ahash} />
      {hashing.phash_note && <p className="mt-2 text-xs text-slate-400">{hashing.phash_note}</p>}
      <p className="mt-2 text-xs leading-relaxed text-slate-500">
        Hashes support exact-file or visual-similarity comparison; they do not detect every edit or prove image authenticity. pHash is also used for duplicate matching.
      </p>

      {duplicate && (
        <div className="mt-4 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
          <div className="mb-1.5 flex items-center gap-2">
            <Pill tone={duplicate.available === false ? "neutral" : duplicate.match_found ? "warning" : limited ? "neutral" : "ok"}>
              {duplicate.available === false ? "Duplicate comparison unavailable" : duplicate.match_found
                ? duplicate.match_type === "exact"
                  ? `Duplicate (${(duplicate.match_basis || ["SHA-256"]).join(" + ")})`
                  : "Possible duplicate (pHash)"
                : limited ? "No exact duplicate match" : "No duplicate match"}
            </Pill>
          </div>
          <p className="text-sm text-slate-400">{duplicate.message}</p>
        </div>
      )}
    </Card>
  );
}
