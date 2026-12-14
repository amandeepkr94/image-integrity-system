import { useCallback, useRef, useState } from "react";

// Mirrors MAX_UPLOAD_SIZE_MB on the backend. Checking here means an oversize
// file is refused the instant it is picked, instead of after it has streamed
// all the way to the server only to be bounced by Module 01.
const MAX_UPLOAD_MB = Number(import.meta.env.VITE_MAX_UPLOAD_MB) || 150;
const MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024;

/**
 * Compact upload card. It lives in the left column above the case history
 * (see App.jsx), so it is sized for ~300 px rather than the full page width.
 */
export default function UploadPanel({ onFileSelected, isLoading, progress, error }) {
  const [isDragging, setIsDragging] = useState(false);
  const [localError, setLocalError] = useState(null);
  const inputRef = useRef(null);

  const handleFiles = useCallback(
    (files) => {
      if (!files || files.length === 0) return;
      const file = files[0];
      if (file.size > MAX_UPLOAD_BYTES) {
        setLocalError(
          `${file.name} is ${(file.size / (1024 * 1024)).toFixed(1)} MB - the limit is ${MAX_UPLOAD_MB} MB.`
        );
        return;
      }
      setLocalError(null);
      onFileSelected(file);
    },
    [onFileSelected]
  );

  const shownError = error || localError;
  const openPicker = () => !isLoading && inputRef.current?.click();

  return (
    <div className="rounded-2xl border border-slate-800/80 bg-[#32475b] p-4 shadow-xl shadow-black/30 backdrop-blur-sm">
      <div className="mb-3 flex items-center justify-between">
        <h3 className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-slate-200">
          <span className="h-3.5 w-1 rounded-full bg-gradient-to-b from-cyan-400 to-indigo-500" />
          New analysis
        </h3>
        <span className="text-[10px] font-medium uppercase tracking-wider text-slate-500">
          max {MAX_UPLOAD_MB} MB
        </span>
      </div>

      <div
        role="button"
        tabIndex={0}
        aria-label="Upload an image for analysis"
        onDragOver={(e) => {
          e.preventDefault();
          setIsDragging(true);
        }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setIsDragging(false);
          if (!isLoading) handleFiles(e.dataTransfer.files);
        }}
        onClick={openPicker}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && openPicker()}
        className={`group flex cursor-pointer flex-col items-center rounded-xl border-2 border-dashed px-4 py-5 text-center transition-all ${
          isDragging
            ? "border-cyan-400 bg-cyan-400/10"
            : "border-slate-700 bg-[#435e71] hover:border-cyan-500/60 hover:bg-[#48667b]"
        } ${isLoading ? "cursor-wait" : ""}`}
      >
        <input
          ref={inputRef}
          type="file"
          accept=".jpg,.jpeg,.png,.tiff,.tif,.webp,.bmp,.dib,.gif,.heic,.heif,.hif,.avif,image/*"
          className="hidden"
          onClick={(e) => e.stopPropagation()}
          onChange={(e) => {
            handleFiles(e.target.files);
            e.target.value = ""; // allow re-picking the same file
          }}
        />

        <div
          className={`flex h-11 w-11 items-center justify-center rounded-xl bg-gradient-to-br from-cyan-500/20 to-indigo-500/20 text-cyan-300 ring-1 ring-cyan-400/30 transition-transform group-hover:scale-105 ${
            isLoading ? "animate-pulse" : ""
          }`}
        >
          <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path strokeLinecap="round" strokeLinejoin="round" d="M12 16V4m0 0-4 4m4-4 4 4M4 16v2a2 2 0 002 2h12a2 2 0 002-2v-2" />
          </svg>
        </div>

        <p className="mt-3 text-sm font-medium text-slate-200">
          {isLoading ? "Analyzing image…" : isDragging ? "Drop to analyze" : "Drop image or click"}
        </p>
        <p className="mt-0.5 text-[11px] leading-relaxed text-slate-500">
          JPG · PNG · TIFF · WebP · BMP · GIF · HEIC · AVIF
        </p>

        {!isLoading && (
          <span className="mt-3 inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 shadow-lg shadow-cyan-500/20 transition-colors group-hover:bg-cyan-400">
            Choose image
          </span>
        )}

        {isLoading && (
          <div className="mt-3 w-full">
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
              <div
                className="h-full rounded-full bg-gradient-to-r from-cyan-400 to-indigo-400 transition-all"
                style={{ width: `${progress}%` }}
              />
            </div>
            <p className="mt-1.5 text-[11px] text-slate-500">
              {progress < 100 ? "Uploading image…" : "Image sent · analysis in progress…"}
            </p>
          </div>
        )}
      </div>

      {shownError && (
        <p className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {shownError}
        </p>
      )}
    </div>
  );
}
