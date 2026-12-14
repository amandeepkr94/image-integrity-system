import { useCallback, useEffect, useRef, useState } from "react";
import {
  analyzeImage,
  assetUrl,
  authStatus,
  deleteReport,
  downloadReportPdf,
  errorMessage,
  fetchHistory,
  fetchReport,
  login as loginRequest,
  logout as logoutRequest,
  releaseReport,
  retainReport,
} from "./lib/api";
import AdminPanel from "./components/AdminPanel";
import AiDetectionPanel from "./components/AiDetectionPanel";
import ElaPanel from "./components/ElaPanel";
import ManipulationPanel from "./components/ManipulationPanel";
import SpatialTechniquesPanel from "./components/SpatialTechniquesPanel";
import FacePanel from "./components/FacePanel";
import GpsPanel from "./components/GpsPanel";
import HashingPanel from "./components/HashingPanel";
import HistorySidebar from "./components/HistorySidebar";
import LoginScreen from "./components/LoginScreen";
import OcrPanel from "./components/OcrPanel";
import ReportToolbar, { ReportFooter } from "./components/ReportToolbar";
import RiskDashboard from "./components/RiskDashboard";
import SourceSearchPanel from "./components/SourceSearchPanel";
import SteganographyPanel from "./components/SteganographyPanel";
import UploadPanel from "./components/UploadPanel";
import Icon from "./components/icons";
import {
  BasicInfoCard,
  CameraDeviceCard,
  CameraSettingsCard,
  DateTimeCard,
  DeviceReferenceCard,
  IntegrityCard,
  MetadataConsistencyCard,
} from "./components/MetadataPanels";

export default function App() {
  const [booting, setBooting] = useState(true);
  const [user, setUser] = useState(null);
  const [authError, setAuthError] = useState(null);
  const [view, setView] = useState("analyzer"); // analyzer | admin

  const [report, setReport] = useState(null);
  const [isLoading, setIsLoading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [analysisProgress, setAnalysisProgress] = useState(null);
  const [showCompletedPipeline, setShowCompletedPipeline] = useState(false);
  const [analysisFilename, setAnalysisFilename] = useState("");
  const [error, setError] = useState(null);
  const [history, setHistory] = useState([]);
  const [activeId, setActiveId] = useState(null);
  const analysisPipelineRef = useRef(null);
  const caseRequest = useRef(0);
  const session = useRef(0);
  const navigateToSection = useCallback((sectionId) => {
    document.getElementById(`sec-${sectionId}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, []);

  useEffect(() => {
    if (!isLoading) return undefined;
    const frame = requestAnimationFrame(() => {
      analysisPipelineRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
    return () => cancelAnimationFrame(frame);
  }, [isLoading]);

  useEffect(() => {
    if (!showCompletedPipeline) return undefined;
    const timer = window.setTimeout(() => {
      setShowCompletedPipeline(false);
      setAnalysisProgress(null);
    }, 2600);
    return () => window.clearTimeout(timer);
  }, [showCompletedPipeline]);

  // ---- session bootstrap ------------------------------------------------
  useEffect(() => {
    authStatus()
      .then((status) => setUser(status.authenticated ? status.user : null))
      .catch(() => setUser(null))
      .finally(() => setBooting(false));
  }, []);

  const loadHistory = useCallback(async () => {
    const currentSession = session.current;
    try {
      const rows = await fetchHistory();
      if (session.current === currentSession) setHistory(rows);
    } catch (err) {
      // The history panel is a convenience - a failed load shouldn't block work.
      console.error("Failed to load history", err);
    }
  }, []);

  useEffect(() => {
    // Loading history is the external synchronization this effect owns.
    // oxlint-disable-next-line react/set-state-in-effect
    if (user) loadHistory();
  }, [user, loadHistory]);

  const handleLogin = useCallback(async (username, password) => {
    setAuthError(null);
    try {
      const data = await loginRequest(username, password);
      setUser(data.user);
    } catch (err) {
      setAuthError(errorMessage(err, "Sign-in failed."));
    }
  }, []);

  const resetSession = useCallback(() => {
    session.current += 1;
    caseRequest.current += 1;
    setUser(null);
    setReport(null);
    setActiveId(null);
    setHistory([]);
    setView("analyzer");
    setShowCompletedPipeline(false);
    setAnalysisProgress(null);
    setIsLoading(false);
    setProgress(0);
    setError(null);
  }, []);

  const handleLogout = useCallback(async () => {
    try {
      await logoutRequest();
    } finally {
      resetSession();
    }
  }, [resetSession]);

  // A 401 from any call means the session lapsed - drop straight to login.
  const guard = useCallback(
    (err) => {
      if (err?.response?.status === 401) {
        resetSession();
        setAuthError("Your session expired. Please sign in again.");
        return true;
      }
      return false;
    },
    [resetSession],
  );

  // ---- case actions ------------------------------------------------------
  const handleFileSelected = useCallback(
    async (file) => {
      const request = ++caseRequest.current;
      setError(null);
      setReport(null);
      setActiveId(null);
      setShowCompletedPipeline(false);
      setIsLoading(true);
      setProgress(0);
      setAnalysisFilename(file.name);
      setAnalysisProgress(createInitialAnalysisProgress());
      try {
        const data = await analyzeImage(file, (evt) => {
          if (request !== caseRequest.current) return;
          if (evt.total) setProgress(Math.round((evt.loaded / evt.total) * 100));
        }, (update) => {
          if (request !== caseRequest.current) return;
          if (update.upload_sent || (update.phase && update.phase !== "receiving")) {
            setProgress(100);
          }
          setAnalysisProgress((previous) => ({
            ...previous,
            ...update,
            modules: update.modules
              ? { ...(previous?.modules || {}), ...update.modules }
              : previous?.modules,
          }));
        });
        if (request !== caseRequest.current) return;
        setReport(data);
        setActiveId(data.record_id);
        setAnalysisProgress(createCompletedAnalysisProgress(data));
        setShowCompletedPipeline(true);
        setProgress(100);
        loadHistory();
      } catch (err) {
        if (request !== caseRequest.current) return;
        setShowCompletedPipeline(false);
        setAnalysisProgress(null);
        if (!guard(err)) {
          setError(errorMessage(err, "Analysis failed. Please try a different image."));
        }
      } finally {
        if (request === caseRequest.current) setIsLoading(false);
      }
    },
    [loadHistory, guard],
  );

  const handleSelectHistory = useCallback(
    async (id) => {
      const request = ++caseRequest.current;
      setError(null);
      setShowCompletedPipeline(false);
      setAnalysisProgress(null);
      try {
        const selectedReport = await fetchReport(id);
        if (request !== caseRequest.current) return;
        setReport(selectedReport);
        setActiveId(id);
      } catch (err) {
        if (request !== caseRequest.current) return;
        if (!guard(err)) setError(errorMessage(err, "Could not load that report."));
      }
    },
    [guard],
  );

  const handleDeleteReport = useCallback(
    async (id) => {
      const currentSession = session.current;
      setError(null);
      try {
        await deleteReport(id);
        if (session.current !== currentSession) return;
        setHistory((prev) => prev.filter((h) => h.id !== id));
        setReport((previous) => previous?.record_id === id ? null : previous);
        setActiveId((previous) => previous === id ? null : previous);
      } catch (err) {
        if (session.current !== currentSession) return;
        if (!guard(err)) setError(errorMessage(err, "Could not remove that photo."));
      }
    },
    [guard],
  );

  const handleDownloadPdf = useCallback(
    async (id) => {
      const currentSession = session.current;
      setError(null);
      try {
        const name = report?.case_number ? `${report.case_number}.pdf` : undefined;
        await downloadReportPdf(id, name);
      } catch (err) {
        if (session.current !== currentSession) return;
        if (!guard(err)) setError(errorMessage(err, "Could not generate the PDF report."));
      }
    },
    [report, guard],
  );

  const refreshCase = useCallback(
    async (id) => {
      const currentSession = session.current;
      const updated = await fetchReport(id);
      if (session.current !== currentSession) return;
      setReport((previous) => previous?.record_id === id ? updated : previous);
      loadHistory();
    },
    [loadHistory],
  );

  const handleRetain = useCallback(
    async (id) => {
      const currentSession = session.current;
      setError(null);
      try {
        await retainReport(id);
        if (session.current === currentSession) await refreshCase(id);
      } catch (err) {
        if (session.current !== currentSession) return;
        if (!guard(err)) setError(errorMessage(err, "Could not retain that report."));
      }
    },
    [refreshCase, guard],
  );

  const handleRelease = useCallback(
    async (id) => {
      const currentSession = session.current;
      setError(null);
      try {
        await releaseReport(id);
        if (session.current === currentSession) await refreshCase(id);
      } catch (err) {
        if (session.current !== currentSession) return;
        if (!guard(err)) setError(errorMessage(err, "Could not release that report."));
      }
    },
    [refreshCase, guard],
  );

  // ---- render ------------------------------------------------------------
  if (booting) {
    return (
      <div className="flex min-h-screen items-center justify-center text-sm text-slate-500">
        Loading…
      </div>
    );
  }

  if (!user) {
    return <LoginScreen onLogin={handleLogin} error={authError} />;
  }

  const previewUrl = report ? assetUrl(report.file?.preview_url) : null;

  return (
    <div className="min-h-screen text-slate-100">
      <header className="z-30 border-b border-slate-800/80 bg-[#32475b] backdrop-blur-md lg:sticky lg:top-0">
        <div className="flex w-full flex-col gap-3 px-6 py-3.5 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-cyan-400 to-indigo-500 text-slate-950 shadow-lg shadow-cyan-500/20">
              <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
                <path strokeLinecap="round" strokeLinejoin="round" d="M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6l7-3z" />
                <path strokeLinecap="round" strokeLinejoin="round" d="M9 12l2 2 4-4" />
              </svg>
            </div>
            <div>
              <h1 className="text-base font-bold leading-snug tracking-tight text-white sm:text-xl">
                Image Integrity &amp; Authenticity Detection System
              </h1>
              <p className="hidden text-xs text-slate-400 sm:block">
                Metadata, geolocation, integrity, OCR and manipulation signals — one transparent,
                risk-based assessment.
              </p>
            </div>
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-2">
            <div className="mr-1 flex items-center gap-2.5">
              <div className="flex h-8 w-8 items-center justify-center rounded-full bg-slate-800 text-xs font-bold uppercase text-cyan-300 ring-1 ring-slate-700">
                {(user.full_name || user.username).slice(0, 1)}
              </div>
              <div className="text-xs leading-tight">
                <p className="font-medium text-slate-200">{user.full_name || user.username}</p>
                <p className="text-slate-500">{user.role}</p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => setView(view === "admin" ? "analyzer" : "admin")}
              className={`rounded-lg border px-3 py-1.5 text-sm transition-colors ${
                view === "admin"
                  ? "border-cyan-500/50 bg-cyan-500/10 text-cyan-300"
                  : "border-slate-700 text-slate-300 hover:border-slate-500"
              }`}
            >
              {view === "admin" ? "← Back to cases" : user.is_admin ? "Admin panel" : "Account"}
            </button>
            <button
              type="button"
              onClick={handleLogout}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-sm text-slate-300 transition-colors hover:border-rose-500/50 hover:text-rose-400"
            >
              Sign out
            </button>
          </div>
        </div>
      </header>

      {/* Full viewport width: the report holds wide tables (OCR regions, reverse
          search, admin audit log) that had to scroll inside a 1280 px column. */}
      <main className="w-full px-6 py-8">
        {view === "admin" ? (
          user.is_admin ? (
            <AdminPanel />
          ) : (
            <div className="rounded-2xl border border-slate-800/80 bg-slate-900/70 p-6">
              <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-300">
                Account
              </h2>
              <p className="mt-2 text-sm text-slate-400">
                Signed in as <span className="text-slate-200">{user.username}</span> ({user.role}).
                The admin panel — user provisioning, the audit log and report retention — requires
                an administrator account.
              </p>
            </div>
          )
        ) : (
          // min-w-0 / minmax(0,1fr): grid items default to min-width:auto, so a
          // long hash or wide table would otherwise widen the column past the
          // viewport and put a horizontal scrollbar on the whole page.
          // Left column: the compact upload card above the case history, sticky
          // so "analyze another image" is always in reach while scrolling a report.
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-[300px_minmax(0,1fr)]">
            <aside className="min-w-0 space-y-6 lg:sticky lg:top-24 lg:self-start">
              <UploadPanel
                onFileSelected={handleFileSelected}
                isLoading={isLoading}
                progress={progress}
                error={error}
              />
              <HistorySidebar
                history={history}
                onSelect={handleSelectHistory}
                activeId={activeId}
                disabled={isLoading}
              />
            </aside>

            <div className="min-w-0 space-y-6">
              {(isLoading || showCompletedPipeline) && (
                <LiveAnalysisPipeline
                  pipelineRef={analysisPipelineRef}
                  progress={analysisProgress}
                  filename={analysisFilename}
                />
              )}

              {!isLoading && report && (
                <div key={report.record_id} className="space-y-6">
                  <ReportToolbar
                    recordId={report.record_id}
                    caseNumber={report.case_number}
                    filename={report.file?.original_filename}
                    lifecycle={report.lifecycle}
                    isAdmin={user.is_admin}
                    onDownloadPdf={handleDownloadPdf}
                    onRemove={handleDeleteReport}
                    onRetain={handleRetain}
                    onRelease={handleRelease}
                  />

                  <ReportNav />

                  {/* Report sections, top to bottom. Each <Section> is one entry of
                      REPORT_SECTIONS below: its id is the nav anchor. Two-column
                      rows use <Pair>. */}
                  <Section id="overview">
                    <RiskDashboard
                      risk={report.risk_assessment}
                      previewUrl={previewUrl}
                      basic={report.metadata?.basic_information}
                      sourceSearch={report.source_search}
                      analysisHealth={report.analysis_health}
                      hashing={report.hashing}
                      duplicate={report.duplicate_detection}
                      onNavigate={navigateToSection}
                    />
                  </Section>

                  <Pair>
                    <Section id="file">
                      <BasicInfoCard basic={report.metadata?.basic_information} />
                    </Section>
                    <Section id="metadata">
                      <DateTimeCard dateTime={report.metadata?.date_time} />
                    </Section>
                  </Pair>

                  <Section id="consistency">
                    <MetadataConsistencyCard consistency={report.metadata_consistency} />
                  </Section>

                  <Section id="integrity">
                    <IntegrityCard integrity={report.metadata_integrity} />
                  </Section>

                  <Pair>
                    <Section id="camera">
                      <CameraDeviceCard
                        camera={report.metadata?.camera_device}
                        caseId={report.record_id}
                      />
                    </Section>
                    <Section>
                      <CameraSettingsCard settings={report.metadata?.camera_settings} />
                    </Section>
                  </Pair>

                  <Section>
                    <DeviceReferenceCard
                      camera={report.metadata?.camera_device}
                      caseId={report.record_id}
                    />
                  </Section>

                  <Section id="gps">
                    <GpsPanel gps={report.gps} />
                  </Section>

                  <Section id="manipulation">
                    <ManipulationPanel manipulation={report.manipulation} originalPreviewUrl={previewUrl} />
                  </Section>

                  <Section id="ela">
                    <ElaPanel ela={report.ela} originalPreviewUrl={previewUrl} />
                  </Section>

                  <Section id="hashing">
                    <HashingPanel hashing={report.hashing} duplicate={report.duplicate_detection} />
                  </Section>

                  {/* Full width: carries the original / LSB bit-plane comparison. */}
                  <Section id="stego">
                    <SteganographyPanel
                      stego={report.steganography}
                      originalPreviewUrl={previewUrl}
                      caseId={report.record_id}
                      onStegoUpdated={(result) => setReport((previous) => previous?.record_id === result.record_id
                        ? { ...previous, steganography: result.steganography, risk_assessment: result.risk_assessment || previous.risk_assessment }
                        : previous)}
                    />
                  </Section>

                  <Section id="enhance">
                    <SpatialTechniquesPanel caseId={report.record_id} originalPreviewUrl={previewUrl} />
                  </Section>

                  {/* Full width: the per-detector breakdown is a table, and it is
                      the part of this module that carries the argument. */}
                  <Section id="ai">
                    <AiDetectionPanel ai={report.ai_deepfake} />
                  </Section>

                  <Section id="faces">
                    <FacePanel faces={report.face_object_detection} originalPreviewUrl={previewUrl} />
                  </Section>

                  <Section id="ocr">
                    <OcrPanel ocr={report.embedded_text} originalPreviewUrl={previewUrl} />
                  </Section>

                  <Section id="sources">
                    <SourceSearchPanel
                      search={report.source_search}
                      analysisHealth={report.analysis_health}
                      split={report.subject_background_split}
                      caseId={report.record_id}
                      initialSources={report.evidence_sources}
                    />
                  </Section>

                  <ReportFooter
                    recordId={report.record_id}
                    caseNumber={report.case_number}
                    onDownloadPdf={handleDownloadPdf}
                  />
                </div>
              )}

              {!isLoading && !report && <EmptyState isLoading={false} />}
            </div>
          </div>
        )}
      </main>

      <footer className="border-t border-slate-800/80 px-6 py-6 text-center text-xs text-slate-500">
        Image Integrity &amp; Authenticity Detection System — a multi-layer image forensics platform.
        No individual signal, or their combination, proves an image is authentic or manipulated.
      </footer>
    </div>
  );
}

// The checks the live pipeline shows in its middle ("parallel
// analysis") stage. They mirror what backend routers/analyze.py dispatches
// concurrently on upload. Wording and order only - nothing here runs anything.
// icon = a name from components/icons.jsx; tint = the icon tile's colours.
const PARALLEL_CHECKS = [
  { id: "metadata", name: "Metadata", icon: "tag", tint: "text-sky-300 bg-sky-500/10 ring-sky-400/25" },
  { id: "metadata_consistency", name: "Metadata consistency", icon: "shield", tint: "text-cyan-300 bg-cyan-500/10 ring-cyan-400/25" },
  { id: "gps", name: "GPS location", icon: "pin", tint: "text-emerald-300 bg-emerald-500/10 ring-emerald-400/25" },
  { id: "integrity", name: "Metadata integrity", icon: "shield", tint: "text-teal-300 bg-teal-500/10 ring-teal-400/25" },
  { id: "ela", name: "Error level (ELA)", icon: "layers", tint: "text-orange-300 bg-orange-500/10 ring-orange-400/25" },
  { id: "editing", name: "Editing indicators", icon: "layers", tint: "text-amber-300 bg-amber-500/10 ring-amber-400/25" },
  { id: "hashing", name: "Hash & duplicates", icon: "hash", tint: "text-slate-300 bg-slate-500/10 ring-slate-400/25" },
  { id: "steganography", name: "Steganography", icon: "eye", tint: "text-violet-300 bg-violet-500/10 ring-violet-400/25" },
  { id: "ai_detection", name: "AI / deepfake", icon: "sparkles", tint: "text-fuchsia-300 bg-fuchsia-500/10 ring-fuchsia-400/25" },
  { id: "face_detection", name: "Face detection", icon: "face", tint: "text-amber-300 bg-amber-500/10 ring-amber-400/25" },
  { id: "ocr", name: "OCR text", icon: "text", tint: "text-cyan-300 bg-cyan-500/10 ring-cyan-400/25" },
  { id: "source_search", name: "Reverse image search", icon: "globe", tint: "text-blue-300 bg-blue-500/10 ring-blue-400/25" },
];

function createInitialAnalysisProgress() {
  return {
    status: "processing",
    phase: "receiving",
    upload_sent: false,
    modules: Object.fromEntries(
      PARALLEL_CHECKS.map(({ id }) => [id, { status: "pending", message: null }]),
    ),
  };
}

const PIPELINE_MODULE_BY_NAME = {
  Metadata: "metadata",
  "Metadata consistency": "metadata_consistency",
  GPS: "gps",
  "Metadata integrity": "integrity",
  "Error level analysis": "ela",
  "PNG pixel variation": "ela",
  "Editing / manipulation indicators": "editing",
  Hashing: "hashing",
  Steganography: "steganography",
  "AI/deepfake detection": "ai_detection",
  "Face detection": "face_detection",
  "Embedded text": "ocr",
  "Reverse image search": "source_search",
};

function createCompletedAnalysisProgress(report) {
  const modules = Object.fromEntries(
    PARALLEL_CHECKS.map(({ id }) => [id, {
      status: "unavailable",
      message: "The report did not include a final status for this check.",
    }]),
  );

  for (const module of report.analysis_health?.modules || []) {
    const id = PIPELINE_MODULE_BY_NAME[module.module];
    if (id) modules[id] = { status: module.status, message: module.message || null };
  }

  if (report.duplicate_detection?.available === false) {
    modules.hashing = {
      status: "limited",
      message: report.duplicate_detection.message || "Duplicate lookup was unavailable.",
    };
  }

  return {
    status: "complete",
    phase: "complete",
    upload_sent: true,
    modules,
  };
}

function analysisStageStatus(phase, stage) {
  const completedInput = ["analysis", "risk_scoring", "saving", "complete"].includes(phase);
  const completedChecks = ["risk_scoring", "saving", "complete"].includes(phase);
  if (stage === "input") return completedInput ? "complete" : "running";
  if (stage === "checks") {
    if (completedChecks) return "complete";
    return phase === "analysis" ? "running" : "pending";
  }
  if (stage === "scoring") {
    if (["saving", "complete"].includes(phase)) return "complete";
    return phase === "risk_scoring" ? "running" : "pending";
  }
  if (stage === "output") {
    if (phase === "complete") return "complete";
    return phase === "saving" ? "running" : "pending";
  }
  return "pending";
}

function progressStatusLabel(status) {
  return ({
    pending: "Pending",
    running: "In progress",
    complete: "Complete",
    limited: "Limited",
    unavailable: "Unavailable",
    skipped: "Skipped",
    not_applicable: "Not applicable",
  })[status] || "Pending";
}

function progressStatusTone(status) {
  if (status === "complete") return "border-emerald-500/30 bg-emerald-500/10 text-emerald-300";
  if (status === "running") return "border-cyan-400/40 bg-cyan-500/10 text-cyan-200";
  if (status === "limited") return "border-amber-500/30 bg-amber-500/10 text-amber-300";
  if (status === "unavailable") return "border-rose-500/30 bg-rose-500/10 text-rose-300";
  return "border-slate-700 bg-slate-950/50 text-slate-500";
}

function ProgressMark({ status }) {
  if (status === "complete") return <span aria-hidden="true">✓</span>;
  if (status === "limited") return <span aria-hidden="true">!</span>;
  if (status === "unavailable") return <span aria-hidden="true">×</span>;
  if (status === "running") {
    return <span className="h-3 w-3 animate-spin rounded-full border-2 border-current border-r-transparent" aria-hidden="true" />;
  }
  return <span className="h-2 w-2 rounded-full bg-current" aria-hidden="true" />;
}

function LiveAnalysisPipeline({ progress, filename, pipelineRef }) {
  const phase = progress?.phase || "receiving";
  const complete = phase === "complete";
  const stages = [
    { key: "input", label: "Upload & processing", icon: "upload" },
    { key: "checks", label: "Analysis checks", icon: "shield" },
    { key: "scoring", label: "Review scoring", icon: "chart" },
    { key: "output", label: "Report", icon: "report" },
  ];
  const stageStates = stages.map((stage) => ({
    ...stage,
    status: analysisStageStatus(phase, stage.key),
  }));
  const phaseText = {
    receiving: progress?.upload_sent ? "Image sent; waiting for server validation." : "Sending the image to the server.",
    preparing: "Validating the image and preparing its analysis copy.",
    analysis: "Checks update as each analyzer finishes.",
    risk_scoring: "Combining findings from the available checks.",
    saving: "Saving the case report.",
    complete: "The report is ready below.",
  }[phase] || "Analysis is in progress.";
  const checkStatuses = PARALLEL_CHECKS.map((check) => ({
    ...check,
    status: progress?.modules?.[check.id]?.status || "pending",
  }));
  const finishedChecks = checkStatuses.filter((check) =>
    ["complete", "limited", "unavailable", "skipped", "not_applicable"].includes(check.status)
  ).length;
  const remainingChecks = checkStatuses.length - finishedChecks;
  const activeCheck = checkStatuses.find((check) => check.status === "running");
  const completionWidth = `${(finishedChecks / checkStatuses.length) * 100}%`;

  return (
    <section ref={pipelineRef} className="relative scroll-mt-24 overflow-hidden rounded-2xl border border-slate-800/80 bg-slate-900/50 p-6 shadow-xl shadow-black/30 backdrop-blur-sm sm:p-8" aria-live="polite">
      <div className="pointer-events-none absolute -top-32 left-1/2 h-64 w-[36rem] -translate-x-1/2 rounded-full bg-cyan-500/10 blur-3xl" />
      <div className="relative">
        <span className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11px] font-medium ${
          complete
            ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
            : "border-cyan-400/40 bg-cyan-500/10 text-cyan-200"
        }`}>
          <span className={`h-1.5 w-1.5 rounded-full ${complete ? "bg-emerald-400" : "animate-ping bg-cyan-300"}`} />
          {complete ? "Report ready" : "Analysis in progress"}
        </span>
        <h2 className="mt-4 break-words bg-gradient-to-r from-white via-cyan-100 to-indigo-200 bg-clip-text text-2xl font-bold tracking-tight text-transparent sm:text-3xl">
          {complete ? filename || "Analysis report" : `Analyzing ${filename || "your image"}…`}
        </h2>
        <p className="mt-2 text-sm text-slate-400">{phaseText}</p>

        <div className="mt-5 rounded-xl border border-slate-800 bg-slate-950/50 p-3.5">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-medium text-slate-200">
              {activeCheck ? `Current engine: ${activeCheck.name}` : phase === "analysis" ? "Analysis engines are preparing" : "Analysis queue"}
            </span>
            <span className="text-slate-400">
              {remainingChecks ? `${remainingChecks} check${remainingChecks === 1 ? "" : "s"} remaining` : "All checks finished"}
            </span>
          </div>
          <div
            className="relative h-2 overflow-hidden rounded-full bg-slate-800"
            role="progressbar"
            aria-label="Analysis checks completed"
            aria-valuemin={0}
            aria-valuemax={checkStatuses.length}
            aria-valuenow={finishedChecks}
            aria-valuetext={`${finishedChecks} checks finished, ${remainingChecks} remaining`}
          >
            <div className="h-full rounded-full bg-gradient-to-r from-cyan-400 to-indigo-400 transition-all duration-500" style={{ width: completionWidth }} />
            {activeCheck && (
              <div
                className="absolute inset-y-0 animate-pulse rounded-full bg-cyan-200/80"
                style={{
                  left: completionWidth,
                  width: `${Math.min(16, 100 - (finishedChecks / checkStatuses.length) * 100)}%`,
                }}
              />
            )}
          </div>
        </div>

        <div className="mt-6" role="group" aria-label="Analysis pipeline progress">
          <div className="grid grid-cols-4 gap-1.5" aria-hidden="true">
            {stageStates.map((stage) => (
              <div key={stage.key} className="h-2 overflow-hidden rounded-full bg-slate-800">
                <div className={`h-full rounded-full transition-colors ${
                  stage.status === "complete" ? "w-full bg-emerald-400"
                    : stage.status === "running" ? "h-full w-2/3 animate-pulse bg-cyan-400"
                      : "w-0"
                }`} />
              </div>
            ))}
          </div>
          <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4">
            {stageStates.map((stage) => (
              <div key={stage.key} className={`flex items-center gap-1.5 text-[11px] ${
                stage.status === "complete" ? "text-emerald-300"
                  : stage.status === "running" ? "text-cyan-200"
                    : "text-slate-500"
              }`}>
                <ProgressMark status={stage.status} />
                <span>{stage.label}</span>
              </div>
            ))}
          </div>
        </div>

        <div className="mt-8 rounded-2xl border border-cyan-400/30 bg-cyan-500/[0.035] p-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-xs font-semibold uppercase tracking-widest text-cyan-200">Analysis checks</h3>
            <span className="text-[11px] text-slate-500">{checkStatuses.length} independent checks</span>
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
            {checkStatuses.map((check, index) => {
              const result = progress?.modules?.[check.id] || { status: "pending" };
              const status = check.status;
              return (
                <div key={check.id} className={`min-w-0 rounded-xl border p-2.5 ${progressStatusTone(status)}`}>
                  <div className="flex items-center gap-2.5">
                    <span className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg ring-1 ${check.tint}`}>
                      <Icon name={check.icon} className="h-4 w-4" />
                    </span>
                    <span className="font-mono text-[10px] text-current/70">{String(index + 1).padStart(2, "0")}</span>
                    <span className="min-w-0 flex-1 truncate text-xs font-medium">{check.name}</span>
                    <span className="inline-flex shrink-0 items-center gap-1.5 text-[10px] font-medium">
                      <ProgressMark status={status} />
                      {progressStatusLabel(status)}
                    </span>
                  </div>
                  {result.message && <p className="mt-2 pl-10 text-[10px] leading-relaxed opacity-80">{result.message}</p>}
                </div>
              );
            })}
          </div>
        </div>

        <p className="mt-6 flex items-center justify-center gap-1.5 text-center text-[11px] text-slate-500">
          <Icon name="alert" className="h-3.5 w-3.5 text-amber-400/70" />
          Results are indicators for an examiner to review, not proof of authenticity or manipulation.
        </p>
      </div>
    </section>
  );
}

// The report's jump-to bar. id = the <Section id> it scrolls to.
const REPORT_SECTIONS = [
  { id: "overview", label: "Overview" },
  { id: "file", label: "File" },
  { id: "metadata", label: "Metadata" },
  { id: "consistency", label: "Consistency" },
  { id: "integrity", label: "Integrity" },
  { id: "camera", label: "Camera" },
  { id: "gps", label: "GPS" },
  { id: "manipulation", label: "Editing" },
  { id: "ela", label: "ELA" },
  { id: "hashing", label: "Hashing" },
  { id: "stego", label: "Stego" },
  { id: "enhance", label: "Enhance" },
  { id: "ai", label: "AI" },
  { id: "faces", label: "Faces" },
  { id: "ocr", label: "OCR" },
  { id: "sources", label: "Reverse search" },
];

/** One report block, with the anchor id the jump-to bar scrolls to. */
function Section({ id, children }) {
  return (
    // flex + *:flex-1 lets a card fill the row height when paired (see Pair).
    <section id={id ? `sec-${id}` : undefined} className="relative flex min-w-0 scroll-mt-40 flex-col *:flex-1">
      {children}
    </section>
  );
}

/** Two sections side by side on wide screens, stacked below that. */
function Pair({ children }) {
  return <div className="grid grid-cols-1 gap-6 xl:grid-cols-2">{children}</div>;
}

/** Sticky jump-to bar that highlights the section currently on screen. */
function ReportNav() {
  const [active, setActive] = useState("overview");

  useEffect(() => {
    const els = REPORT_SECTIONS.map((s) => document.getElementById(`sec-${s.id}`)).filter(Boolean);
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries.filter((e) => e.isIntersecting);
        if (visible.length) {
          const top = visible.reduce((a, b) => (a.boundingClientRect.top < b.boundingClientRect.top ? a : b));
          setActive(top.target.id.replace("sec-", ""));
        }
      },
      { rootMargin: "-160px 0px -55% 0px" },
    );
    els.forEach((el) => observer.observe(el));
    return () => observer.disconnect();
  }, []);

  const jump = (id) => {
    document.getElementById(`sec-${id}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
    setActive(id);
  };

  return (
    <nav className="z-20 -mx-1 rounded-2xl border border-slate-800/80 bg-slate-950/80 p-1.5 shadow-lg shadow-black/30 backdrop-blur-md lg:sticky lg:top-[84px]">
      <div className="flex flex-wrap gap-1">
        {REPORT_SECTIONS.map((s) => (
          <button
            key={s.id}
            type="button"
            onClick={() => jump(s.id)}
            className={`inline-flex shrink-0 items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-xs font-medium transition-colors ${
              active === s.id
                ? "bg-gradient-to-r from-cyan-500/20 to-indigo-500/20 text-cyan-200 ring-1 ring-cyan-400/40"
                : "text-slate-400 hover:bg-slate-800/70 hover:text-slate-200"
            }`}
          >
            {s.label}
          </button>
        ))}
      </div>
    </nav>
  );
}

function EmptyState({ isLoading }) {
  return (
    <div className="relative overflow-hidden rounded-2xl border border-slate-800/80 bg-slate-900/50 p-6 shadow-xl shadow-black/30 backdrop-blur-sm sm:p-8">
      <div className="pointer-events-none absolute -top-32 left-1/2 h-64 w-[36rem] -translate-x-1/2 rounded-full bg-cyan-500/10 blur-3xl" />

      <div className="relative mx-auto max-w-2xl text-center">
        <span
          className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11px] font-medium ${
            isLoading
              ? "border-cyan-400/40 bg-cyan-500/10 text-cyan-200"
              : "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
          }`}
        >
          <span className={`h-1.5 w-1.5 rounded-full ${isLoading ? "animate-ping bg-cyan-300" : "bg-emerald-400"}`} />
          {isLoading ? "Analysis in progress" : "System ready"}
        </span>
        <h2 className="mt-4 bg-gradient-to-r from-white via-cyan-100 to-indigo-200 bg-clip-text text-2xl font-bold tracking-tight text-transparent sm:text-3xl">
          {isLoading ? "Analyzing your image…" : "Ready to analyze"}
        </h2>
        <p className="mx-auto mt-2 max-w-xl text-sm leading-relaxed text-slate-400">
          {isLoading
            ? "Every check below is running. The full report appears here when they finish."
            : "Upload an image from the panel on the left. It flows through this pipeline: independent checks run side by side, and their signals are combined into one risk assessment."}
        </p>
      </div>

      <div className="relative mt-10 flex flex-col items-stretch xl:flex-row xl:items-center">
        <PipeStage
          stage="Input"
          icon="upload"
          title="Upload & preprocessing"
          text="File type, size & integrity checks, SHA‑256"
          active={isLoading}
        />
        <PipeArrow active={isLoading} />

        <div
          className={`relative mt-4 min-w-0 flex-1 rounded-2xl border p-4 pt-5 transition-colors xl:mt-0 xl:border-2 xl:border-cyan-400/60 xl:px-0 xl:shadow-[0_0_8px_rgba(34,211,238,0.35)] ${
            isLoading
              ? "border-cyan-400/50 bg-cyan-500/[0.04] shadow-lg shadow-cyan-500/10"
              : "border-slate-700/80 bg-slate-950/40"
          }`}
        >
          <span className="absolute -top-3 left-4 z-10 inline-flex items-center gap-1.5 rounded-full border border-cyan-500/30 bg-slate-950 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-widest text-cyan-300">
            Analysis
            <span className="text-slate-500">·</span>
            <span className="normal-case tracking-normal text-slate-400">{PARALLEL_CHECKS.length} checks in parallel</span>
          </span>
          <div className="relative grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-[14px_minmax(0,1fr)_minmax(0,1fr)_14px] xl:gap-x-0">
            {PARALLEL_CHECKS.map((c, i) => {
              const leftColumn = i % 2 === 0;
              const branch = (
                <span
                  className={`hidden h-0.5 self-center xl:block pipe-flow-x ${isLoading ? "pipe-fast" : ""}`}
                />
              );
              return [
                leftColumn && <span key={`${c.name}-in`} className="contents">{branch}</span>,
                <div
                  key={c.name}
                  className={`group flex min-w-0 items-center gap-2.5 rounded-xl border border-slate-800 bg-slate-900/70 px-2.5 py-2 transition-colors hover:border-slate-600 hover:bg-slate-800/60 ${
                    leftColumn ? "xl:mr-1" : "xl:ml-1"
                  }`}
                >
                  <span
                    className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-lg ring-1 ${c.tint} ${
                      isLoading ? "animate-pulse" : ""
                    }`}
                    style={isLoading ? { animationDelay: `${i * 110}ms` } : undefined}
                  >
                    <Icon name={c.icon} className="h-4 w-4" />
                  </span>
                  <span className="shrink-0 font-mono text-[10px] text-slate-500">{String(i + 1).padStart(2, "0")}</span>
                  <span className="text-xs font-bold leading-tight text-slate-300 group-hover:text-slate-100">{c.name}</span>
                </div>,
                !leftColumn && <span key={`${c.name}-out`} className="contents">{branch}</span>,
              ];
            })}
          </div>
        </div>

        <PipeArrow active={isLoading} />
        <PipeStage
          stage="Scoring"
          icon="chart"
          title="Review points"
          text="Shows which findings contribute points for review"
          active={isLoading}
        />
        <PipeArrow active={isLoading} />
        <PipeStage
          stage="Output"
          icon="report"
          title="Report & PDF"
          text="Dashboard, enhancement tools & a downloadable case report"
          active={isLoading}
        />
      </div>

      <p className="relative mt-8 flex items-center justify-center gap-1.5 text-center text-[11px] text-slate-500">
        <Icon name="alert" className="h-3.5 w-3.5 text-amber-400/70" />
        Every result is an indicator for an examiner to review — not proof of authenticity or manipulation.
      </p>
    </div>
  );
}

function PipeStage({ stage, icon, title, text, active }) {
  return (
    <div className="relative rounded-2xl border border-slate-800 bg-gradient-to-b from-slate-900 to-slate-950 p-4 shadow-lg shadow-black/30 xl:w-36">
      <span className="absolute -top-2.5 left-4 rounded-full border border-slate-700 bg-slate-950 px-2 py-0.5 text-[9px] font-bold uppercase tracking-widest text-slate-400 xl:left-1/2 xl:-translate-x-1/2">
        {stage}
      </span>
      <div className="flex items-center gap-3 xl:flex-col xl:text-center">
        <div
          className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-cyan-400 to-indigo-500 text-slate-950 shadow-lg shadow-cyan-500/20 ${
            active ? "animate-pulse" : ""
          }`}
        >
          <Icon name={icon} className="h-5 w-5" strokeWidth={2} />
        </div>
        <div>
          <p className="text-sm font-bold text-slate-100">{title}</p>
          <p className="mt-0.5 text-[11px] leading-snug text-slate-500">{text}</p>
        </div>
      </div>
    </div>
  );
}

function PipeArrow({ active }) {
  const speed = active ? "pipe-fast" : "";
  return (
    <div className="flex shrink-0 items-center justify-center">
      <div className="flex flex-col items-center xl:flex-row">
        <span
          className={`-my-1 h-2.5 w-2.5 rounded-full bg-cyan-400 ring-4 ring-cyan-400/15 xl:-mx-1 xl:my-0 ${
            active ? "animate-pulse" : ""
          }`}
        />
        <span className={`block h-7 w-0.5 xl:hidden pipe-flow-y ${speed}`} />
        <span className={`hidden h-0.5 w-8 xl:block pipe-flow-x ${speed}`} />
        <svg className="-mt-0.5 h-3 w-3 rotate-90 text-cyan-400 drop-shadow-[0_0_4px_rgba(34,211,238,0.6)] xl:-ml-0.5 xl:mt-0 xl:rotate-0" viewBox="0 0 12 12" fill="currentColor">
          <path d="M1 1l10 5-10 5z" />
        </svg>
      </div>
    </div>
  );
}
