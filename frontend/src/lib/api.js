import axios from "axios";

// In dev, Vite proxies /api and /static to the FastAPI backend (see
// vite.config.js). In production, set VITE_API_BASE_URL to the deployed
// backend origin (e.g. https://api.yourapp.com) and this falls back to it.
const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || "";

// withCredentials is required: the session lives in an HttpOnly cookie, so it
// has to ride along on every cross-origin request.
export const api = axios.create({ baseURL: API_BASE_URL, withCredentials: true });

// Every endpoint returns JSON and every caller wants the body, so unwrap once
// here instead of in twenty near-identical functions.
const get = (url, config) => api.get(url, config).then((r) => r.data);
const post = (url, body, config) => api.post(url, body, config).then((r) => r.data);
const patch = (url, body) => api.patch(url, body).then((r) => r.data);
const del = (url) => api.delete(url).then((r) => r.data);

export function assetUrl(path) {
  if (!path) return null;
  if (path.startsWith("http")) return path;
  return `${API_BASE_URL}${path}`;
}

/**
 * The backend stores naive UTC timestamps and sends them without a zone
 * ("2026-09-30T15:38:07"). A browser reads that as *local* time, which in
 * IST puts every case 5.5 h in the past - a fresh report showed "expired".
 */
export function parseServerDate(iso) {
  if (!iso) return null;
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
}

/** Extracts the backend's human-readable `detail` from an axios error. */
export function errorMessage(error, fallback = "Something went wrong.") {
  if (error?.code === "ANALYSIS_RESULT_PENDING") {
    return error.message;
  }
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => item?.msg).filter(Boolean).join("; ") || fallback;
  }
  if (!error?.response && error?.code === "ERR_NETWORK") {
    return "Cannot connect right now. Please try again shortly.";
  }
  if (error?.response?.status === 504) {
    return "The server timed out while waiting for this request. If this was an image analysis, check Case History before uploading again.";
  }
  return error?.message || fallback;
}

// ---------------------------------------------------------------------------
// Auth (accounts are admin-provisioned - there is no signup call by design)
// ---------------------------------------------------------------------------
export const authStatus = () => get("/api/auth/status");
export const login = (username, password) => post("/api/auth/login", { username, password });
export const logout = () => post("/api/auth/logout");

// ---------------------------------------------------------------------------
// Cases
// ---------------------------------------------------------------------------
const delay = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

function createAnalysisRequestId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (character) => {
    const random = Math.floor(Math.random() * 16);
    return (character === "x" ? random : (random & 0x3) | 0x8).toString(16);
  });
}

async function recoverTimedOutAnalysis(requestId) {
  const deadline = Date.now() + 120_000;
  while (Date.now() < deadline) {
    let status;
    try {
      status = await get(`/api/analyze/status/${requestId}`);
    } catch (error) {
      if (error?.response?.status === 404) {
        throw new Error("The server could not confirm this analysis result. Check Case History before uploading again.");
      }
      if (error?.response?.status && ![502, 503, 504].includes(error.response.status)) {
        throw error;
      }
    }

    if (status?.status === "failed") {
      throw new Error("The server could not complete this analysis. No report was saved; you can retry the upload.");
    }
    if (status?.status === "complete" && status.record_id != null) {
      try {
        return await fetchReport(status.record_id);
      } catch (error) {
        if (error?.response?.status && ![502, 503, 504].includes(error.response.status)) {
          throw error;
        }
      }
    }
    await delay(2000);
  }

  const error = new Error(
    "The analysis is still running or its result could not be confirmed. Check Case History before uploading this image again.",
  );
  error.code = "ANALYSIS_RESULT_PENDING";
  throw error;
}

async function watchAnalysis(requestId, onAnalysisProgress, isStopped) {
  while (!isStopped()) {
    try {
      const status = await get(`/api/analyze/status/${requestId}`);
      if (isStopped()) return;
      onAnalysisProgress?.(status);
      if (status.status === "complete" || status.status === "failed") return;
    } catch {
      // The upload route may not have received the multipart body yet. Its
      // status appears once FastAPI starts processing the request.
    }
    await delay(1000);
  }
}

export async function analyzeImage(file, onUploadProgress, onAnalysisProgress) {
  const form = new FormData();
  form.append("file", file);
  const requestId = createAnalysisRequestId();
  let stopped = false;
  void watchAnalysis(requestId, onAnalysisProgress, () => stopped);
  try {
    return await post("/api/analyze", form, {
      headers: {
        "Content-Type": "multipart/form-data",
        "X-Analysis-Request-ID": requestId,
      },
      onUploadProgress: (event) => {
        onUploadProgress?.(event);
        if (event.total && event.loaded >= event.total) {
          onAnalysisProgress?.({ upload_sent: true });
        }
      },
    });
  } catch (error) {
    if (error?.response?.status !== 504) throw error;
    return recoverTimedOutAnalysis(requestId);
  } finally {
    stopped = true;
  }
}

export const fetchHistory = (limit = 50) => get("/api/history", { params: { limit } });
export const fetchReport = (id) => get(`/api/report/${id}`);
export const runDeepStegoScan = (id) => post(`/api/report/${id}/steganography/deep-scan`);
export const fetchStegoRecoveryOptions = (id) => get(`/api/report/${id}/steganography/recovery-options`);

export async function recoverStegoPassword(id, wordlistSource = "builtin", file = null) {
  const form = new FormData();
  form.append("wordlist_source", wordlistSource);
  if (file) form.append("wordlist", file);
  return post(`/api/report/${id}/steganography/password-recovery`, form, {
    headers: { "Content-Type": "multipart/form-data" },
  });
}

/** Admin only - an examiner cannot erase a case they have just analysed. */
export const deleteReport = (id) => del(`/api/report/${id}`);

/** Downloads the server-rendered PDF via the browser's normal save flow. */
export async function downloadReportPdf(id, suggestedName) {
  let blob;
  try {
    blob = await get(`/api/report/${id}/pdf`, { responseType: "blob" });
  } catch (error) {
    const body = error?.response?.data;
    if (body instanceof Blob && body.type.includes("json")) {
      try {
        error.response.data = JSON.parse(await body.text());
      } catch {
        // Keep the original HTTP error if its body is invalid.
      }
    }
    throw error;
  }
  const blobUrl = window.URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = blobUrl;
  link.download = suggestedName || `image-integrity-report-${id}.pdf`;
  document.body.appendChild(link);
  try {
    link.click();
  } finally {
    link.remove();
    window.setTimeout(() => window.URL.revokeObjectURL(blobUrl), 1000);
  }
}

// ---------------------------------------------------------------------------
// Sources the examiner opened, checked and put in the report
// ---------------------------------------------------------------------------
export const fetchCaseSources = (caseId) => get(`/api/report/${caseId}/sources`);

/** `match` is a row from a region's match list, or just { url } typed by hand. */
export const addCaseSource = (caseId, { region = "manual", ...match }) =>
  post(`/api/report/${caseId}/sources`, {
    region,
    url: match.url,
    title: match.title ?? null,
    website: match.website ?? null,
    thumbnail: match.thumbnail ?? null,
    found_by: match.found_by ?? null,
    similarity_percent: match.similarity_percent ?? null,
    date_discovered: match.date_discovered ?? null,
    date_source: match.date_source ?? null,
    assessment: match.assessment ?? null,
    note: match.note ?? null,
  });

export const updateCaseSource = (caseId, sourceId, { assessment, note }) =>
  patch(`/api/report/${caseId}/sources/${sourceId}`, {
    assessment: assessment || null,
    note: note || null,
  });

export const removeCaseSource = (caseId, sourceId) =>
  del(`/api/report/${caseId}/sources/${sourceId}`);

// ---------------------------------------------------------------------------
// Device model photo & specs lookup
// ---------------------------------------------------------------------------
export const lookupDevice = ({ model, manufacturer, caseId, refresh = false }) =>
  caseId
    ? get(`/api/case/${caseId}/device-lookup`, { params: { refresh } })
    : get("/api/device-lookup", { params: { model, manufacturer, refresh } });

// ---------------------------------------------------------------------------
// Image enhancement (rendered on demand, never stored in the report)
// ---------------------------------------------------------------------------
export const fetchTechniques = () => get("/api/techniques");
export const applyTechnique = (caseId, technique, params) =>
  post(`/api/techniques/${caseId}`, { technique, params });

// ---------------------------------------------------------------------------
// Admin panel
// ---------------------------------------------------------------------------
export const fetchUsers = () => get("/api/admin/users");
export const createUser = (payload) => post("/api/admin/users", payload);
export const updateUser = (userId, payload) => patch(`/api/admin/users/${userId}`, payload);
export const deleteUser = (userId) => del(`/api/admin/users/${userId}`);

export const fetchAuditLog = ({ limit = 100, offset = 0, action, caseId } = {}) =>
  get("/api/admin/audit-log", { params: { limit, offset, action, case_id: caseId } });

export const fetchSystemStatus = () => get("/api/admin/system");

// Which machines this deployment has been used from.
export const fetchDevices = () => get("/api/admin/devices");
export const deleteDevice = (deviceId) => del(`/api/admin/devices/${deviceId}`);

export const retainReport = (caseId) => post(`/api/admin/reports/${caseId}/retain`);
export const releaseReport = (caseId) => post(`/api/admin/reports/${caseId}/release`);
