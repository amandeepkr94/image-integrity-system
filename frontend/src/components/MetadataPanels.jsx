import DeviceLookupChip from "./DeviceLookupChip";
import PhonePreview from "./PhonePreview";
import { Card, Field, Pill } from "./ui";

export function BasicInfoCard({ basic }) {
  if (!basic) return null;
  return (
    <Card title="Basic Information">
      <Field label="File name" value={basic.file_name} />
      <Field label="File type" value={basic.file_type} />
      <Field
        label="File size"
        value={
          basic.file_size_bytes
            ? basic.file_size_bytes >= 1024 * 1024
              ? `${(basic.file_size_bytes / (1024 * 1024)).toFixed(2)} MB`
              : `${(basic.file_size_bytes / 1024).toFixed(1)} KB`
            : null
        }
      />
      <Field label="Width / Height" value={basic.width && basic.height ? `${basic.width} × ${basic.height}` : null} />
      <Field label="Resolution" value={basic.resolution} />
      <Field label="Aspect ratio" value={basic.aspect_ratio} />
    </Card>
  );
}

export function DateTimeCard({ dateTime }) {
  if (!dateTime) return null;
  return (
    <Card title="Date & Time">
      <Field label="Original capture date" value={dateTime.original_capture_date} />
      <Field label="Capture time" value={dateTime.capture_time} />
      <Field label="Modification date" value={dateTime.modification_date} />
      <Field label="Timezone" value={dateTime.timezone} />
    </Card>
  );
}

export function CameraDeviceCard({ camera, caseId }) {
  if (!camera) return null;
  return (
    <Card title="Camera / Device">
      {/* Two columns only on very wide screens - it shares a row with Camera
          Settings (App.jsx <Pair>), and a long model string needs the room. */}
      <div className="grid grid-cols-1 gap-x-8 gap-y-2 2xl:grid-cols-2">
        <Field label="Manufacturer" value={camera.manufacturer} />
        {/* The phone icon sits immediately right of the model value and its
            card expands inline there - no navigation (spec 4.1). */}
        <DeviceLookupChip
          label="Device / camera model"
          model={camera.model}
          manufacturer={camera.manufacturer}
          caseId={caseId}
        />
        <Field label="Lens make" value={camera.lens_make} />
        <Field label="Lens model" value={camera.lens_model} />
        <Field label="Focal length" value={camera.focal_length} />
        <Field label="35mm equivalent" value={camera.focal_length_35mm_equivalent} />
      </div>
    </Card>
  );
}

export function DeviceReferenceCard({ camera, caseId }) {
  if (!camera) return null;
  return (
    <Card
      title="Device Reference"
      subtitle="Matched phone, shown at its real display size with full configuration"
    >
      <PhonePreview
        model={camera.model}
        manufacturer={camera.manufacturer}
        caseId={caseId}
      />
    </Card>
  );
}

export function CameraSettingsCard({ settings }) {
  if (!settings) return null;
  return (
    <Card title="Camera Settings">
      <Field label="ISO" value={settings.iso} />
      <Field label="Aperture" value={settings.aperture} />
      <Field label="Shutter speed" value={settings.shutter_speed} />
      <Field label="Exposure program" value={settings.exposure_program} />
      <Field label="Flash" value={settings.flash} />
      <Field label="White balance" value={settings.white_balance} />
      <Field label="Metering mode" value={settings.metering_mode} />
    </Card>
  );
}

export function IntegrityCard({ integrity }) {
  if (!integrity) return null;
  const warnings = integrity.warnings || [];
  const observations = integrity.observations || [];
  return (
    <Card title="Metadata Integrity Analysis" subtitle="Indicators, not proof of manipulation">
      <div className="mb-3 flex flex-wrap gap-2">
        {integrity.checks?.map((c, i) => (
          <Pill key={i} tone={c.status === "ok" ? "ok" : c.status === "warning" ? "warning" : "not_available"}>
            {c.check}
          </Pill>
        ))}
      </div>
      {warnings.length > 0 && (
        <ul className="space-y-2">
          {warnings.map((w, i) => (
            <li key={i} className="flex gap-2 rounded-lg border border-amber-500/20 bg-amber-500/5 p-2.5 text-sm text-amber-200">
              <span>⚠</span>
              <span>{w}</span>
            </li>
          ))}
        </ul>
      )}
      {observations.length > 0 && (
        <div className="mt-3 rounded-lg border border-slate-700/70 bg-slate-950/40 p-3">
          <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-400">Metadata notes</p>
          <ul className="space-y-2">
            {observations.map((note, i) => (
              <li key={i} className="flex gap-2 text-sm text-slate-300">
                <span className="text-cyan-400">ℹ</span>
                <span>{note}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {warnings.length === 0 && integrity.available === false ? (
        <p className="text-sm text-slate-400">{integrity.message || "Metadata integrity could not be evaluated."}</p>
      ) : warnings.length === 0 && observations.length === 0 ? (
        <p className="text-sm text-emerald-400">No metadata-integrity warnings detected.</p>
      ) : null}
    </Card>
  );
}

export function MetadataConsistencyCard({ consistency }) {
  const result = consistency || {};
  const warnings = result.warnings || [];
  const observations = result.observations || [];
  const comparisonChecks = new Set([
    "Creation vs modification date",
    "Camera / lens pairing",
    "Camera make / model consistency",
  ]);
  const hasComparableData = result.checks?.some(
    (check) => comparisonChecks.has(check.check) && check.status === "ok"
  );

  return (
    <Card title="Metadata Consistency Analysis" subtitle="Cross-field comparisons; indicators, not proof of manipulation">
      <div className="mb-3 flex flex-wrap gap-2">
        {result.checks?.map((check, index) => (
          <Pill key={index} tone={check.status === "ok" ? "ok" : check.status === "warning" ? "warning" : "not_available"}>
            {check.check}
          </Pill>
        ))}
      </div>
      <p className="mb-3 rounded-lg border border-slate-800 bg-slate-950/40 p-3 text-xs leading-relaxed text-slate-400">
        Visible OCR dates are compared with the best available embedded capture date (EXIF DateTimeOriginal, then XMP capture date, then container creation date). EXIF capture, digitized and modification fields are checked against corresponding XMP or container timestamps. Camera make/model fields are compared only when brands can be normalized. These are review signals, not proof of editing.
      </p>
      {warnings.length > 0 && (
        <ul className="space-y-2">
          {warnings.map((warning, index) => (
            <li key={index} className="flex gap-2 rounded-lg border border-amber-500/20 bg-amber-500/5 p-2.5 text-sm text-amber-200">
              <span>⚠</span>
              <span>{warning}</span>
            </li>
          ))}
        </ul>
      )}
      {observations.length > 0 && (
        <div className="mt-3 rounded-lg border border-slate-700/70 bg-slate-950/40 p-3">
          <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-400">Consistency notes</p>
          <ul className="space-y-2">
            {observations.map((note, index) => (
              <li key={index} className="flex gap-2 text-sm text-slate-300">
                <span className="text-cyan-400">ℹ</span>
                <span>{note}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {result.available === false ? (
        <p className="text-sm text-slate-400">{result.message || "Metadata consistency could not be evaluated."}</p>
      ) : !consistency ? (
        <p className="text-sm text-slate-400">This saved report predates separate metadata-consistency analysis.</p>
      ) : warnings.length === 0 && !hasComparableData ? (
        <p className="text-sm text-slate-400">Insufficient comparable metadata to assess consistency. This check does not detect pixel editing.</p>
      ) : warnings.length === 0 && observations.length === 0 ? (
        <p className="text-sm text-emerald-400">No major metadata inconsistency detected.</p>
      ) : null}
    </Card>
  );
}
