"""
"Final Report" PDF export - turns the exact JSON report produced by
/api/analyze (or replayed by /api/report/{id}) into a downloadable,
shareable PDF snapshot of the dashboard, embedding the ELA heatmap and the
face/object annotated image that were generated for that analysis.

Built with reportlab (Platypus) rather than an HTML->PDF/browser pipeline so
this runs as a plain, lightweight Python dependency in production - no
headless-browser process needed at request time.
"""
import io
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape, quoteattr

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    Image as RLImage,
    KeepTogether,
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.config import STATIC_DIR
from app.services.hashing import normalize_duplicate_report

INK = colors.HexColor("#0f172a")
SUBTLE = colors.HexColor("#64748b")
GOOD = colors.HexColor("#059669")
WARN = colors.HexColor("#d97706")
BAD = colors.HexColor("#dc2626")
CARD_BG = colors.HexColor("#f8fafc")
BORDER = colors.HexColor("#e2e8f0")

RISK_COLORS = {"LOW RISK": GOOD, "MEDIUM RISK": WARN, "HIGH RISK": BAD}

styles = getSampleStyleSheet()
STYLE_TITLE = ParagraphStyle("Title2", parent=styles["Title"], fontSize=19, textColor=INK, spaceAfter=2)
STYLE_SUBTITLE = ParagraphStyle("Subtitle", parent=styles["Normal"], fontSize=9.5, textColor=SUBTLE, spaceAfter=14)
STYLE_H2 = ParagraphStyle("H2", parent=styles["Heading2"], fontSize=13, textColor=colors.HexColor("#1e3a8a"),
                          spaceBefore=16, spaceAfter=6, keepWithNext=True)
STYLE_BODY = ParagraphStyle("Body2", parent=styles["Normal"], fontSize=9.5, textColor=colors.HexColor("#334155"),
                             leading=13.5)
STYLE_SMALL = ParagraphStyle("Small", parent=styles["Normal"], fontSize=8, textColor=SUBTLE, leading=11)
STYLE_WARN_ITEM = ParagraphStyle("WarnItem", parent=STYLE_BODY, textColor=colors.HexColor("#92400e"))
STYLE_RISK_LEVEL = ParagraphStyle("RiskLevel", parent=styles["Title"], fontSize=20, alignment=TA_CENTER)
STYLE_RISK_SCORE = ParagraphStyle("RiskScore", parent=styles["Normal"], fontSize=10, alignment=TA_CENTER,
                                   textColor=SUBTLE)


def _static_path(url: str | None) -> Path | None:
    if not isinstance(url, str) or not url.startswith("/static/"):
        return None
    root = STATIC_DIR.resolve()
    try:
        relative = unquote(urlsplit(url).path.removeprefix("/static/"))
        path = (root / relative).resolve()
        return path if path.is_relative_to(root) and path.is_file() else None
    except (OSError, ValueError, RuntimeError):
        return None


_EMOJI_COLOR = {
    "\U0001F7E2": GOOD,   # 🟢
    "\U0001F7E1": WARN,   # 🟡
    "\U0001F534": BAD,    # 🔴
    "⚪": SUBTLE,     # ⚪
}


def _status_paragraph(value: str) -> Paragraph:
    """Translate status symbols in legacy reports to PDF-safe bullets."""
    if not value:
        return Paragraph("—", STYLE_BODY)
    value = str(value)
    for emoji, c in _EMOJI_COLOR.items():
        if value.startswith(emoji):
            text = value[len(emoji):].strip()
            return Paragraph(f"<font color='{c.hexval()}'>&bull;</font> {escape(text)}", STYLE_BODY)
    return Paragraph(escape(value), STYLE_BODY)


def _kv_table(rows, col_widths=(51 * mm, 118 * mm), *, word_wrap_values: bool = False):
    data = []
    value_style = (
        ParagraphStyle("BreakableValue", parent=STYLE_BODY, wordWrap="CJK")
        if word_wrap_values else STYLE_BODY
    )
    for label, value in rows:
        display = "—" if value in (None, "", []) else str(value)
        data.append([
            Paragraph(f"<font color='#64748b'>{escape(str(label))}</font>", STYLE_BODY),
            Paragraph(escape(display), value_style),
        ])
    table = Table(data, colWidths=list(col_widths), hAlign="LEFT", splitInRow=1)
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -2), 0.5, BORDER),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _section_card(title, flowable):
    header = Paragraph(title, STYLE_H2)
    return KeepTogether([header, flowable])


def _analysis_coverage(health: dict) -> list:
    title = Paragraph("Analysis Coverage", STYLE_H2)
    modules = health.get("modules") or []
    if not modules:
        return [title, Paragraph("This saved report has no analyzer coverage record.", STYLE_SMALL)]

    completed = sum(module.get("status") == "complete" for module in modules)
    total = len(modules)
    not_applicable = sum(module.get("status") == "not_applicable" for module in modules)
    coverage = f"{completed} of {total} tracked checks completed."
    if not_applicable:
        coverage += f" {not_applicable} did not apply."
    labels = {
        "limited": "Limited", "unavailable": "Unavailable", "not_applicable": "Not applicable",
        "skipped": "Skipped", "failed": "Failed",
    }
    rows = []
    for module in modules:
        status = module.get("status")
        if status == "complete":
            continue
        description = labels.get(status, "Status unknown")
        if module.get("message"):
            description += f". {module['message']}"
        rows.append((module.get("module"), description))
    result = [title, Paragraph(coverage, STYLE_BODY)]
    if rows:
        result.append(_kv_table(rows, col_widths=(51 * mm, 118 * mm)))
    return result


def _device_block(device: dict) -> list:
    """Section 4.1 - the device reference photo + spec snippet, rendered from
    the cached lookup. Shows the honest no-match line when nothing resolved."""
    if not device:
        return []

    story = [Paragraph("Device Reference (matched from metadata)", STYLE_H2)]

    if not device.get("matched"):
        story.append(Paragraph(
            escape(str(device.get("message") or "Reference photo not available for this model.")),
            STYLE_BODY,
        ))
        return story

    specs = device.get("specs") or {}
    rows = [
        ("Matched model", device.get("model_name")),
        ("Brand", device.get("brand")),
        ("Release year", device.get("release_year")),
        ("Match confidence", device.get("match_confidence")),
        ("Resolved from", {
            "mobileapi": "MobileAPI.dev device database (cached)",
        }.get(device.get("source"), device.get("source"))),
    ]
    # Key specs, matching what the inline card shows in the UI: the grouped
    # configuration when enrichment has run, the search summary otherwise.
    groups = device.get("spec_groups") or {}
    if groups:
        for group in ("Display", "Platform", "Memory", "Main camera", "Battery", "Body"):
            for key, value in list((groups.get(group) or {}).items())[:2]:
                rows.append((f"{group} - {key}", value))
    else:
        for key, value in list(specs.items())[:5]:
            rows.append((key, value))

    specs_table = _kv_table(rows, col_widths=(45 * mm, 80 * mm))
    photo_path = _static_path(device.get("image_url"))

    if photo_path:
        photo = RLImage(str(photo_path), width=38 * mm, height=50 * mm, kind="proportional")
        layout = Table([[photo, specs_table]], colWidths=[42 * mm, 130 * mm])
        layout.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (0, 0), 0),
        ]))
        story.append(layout)
    else:
        story.append(specs_table)
        if device.get("message"):
            story.append(Paragraph(f"<i>{escape(str(device['message']))}</i>", STYLE_SMALL))

    story.append(Paragraph(
        "<i>Device lookup identifies a hardware model only - it carries no information about "
        "the image owner and must not be used to identify or profile individuals.</i>",
        STYLE_SMALL,
    ))
    return story


def _image_comparison(file_info: dict, artifact_path: Path | None, artifact_caption: str) -> Table | None:
    images, captions = [], []
    preview_path = _static_path(file_info.get("preview_url"))
    if preview_path:
        images.append(RLImage(str(preview_path), width=75 * mm, height=52 * mm, kind="proportional"))
        captions.append(Paragraph(
            "Normalized display preview" if file_info.get("preview_is_normalized") else "Submitted image preview",
            STYLE_SMALL,
        ))
    if artifact_path:
        images.append(RLImage(str(artifact_path), width=75 * mm, height=52 * mm, kind="proportional"))
        captions.append(Paragraph(artifact_caption, STYLE_SMALL))
    if not images:
        return None

    table = Table([images, captions], colWidths=[84 * mm] * len(images))
    table.setStyle(TableStyle([
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    return table


def _source_url(value: str) -> str:
    """Retain the full displayed URL and allow standard web links in the PDF."""
    display = escape(value)
    try:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.hostname:
            display = f"<link href={quoteattr(value)}>{display}</link>"
    except ValueError:
        pass
    return f"<font size=6 color='{SUBTLE.hexval()}'>{display}</font>"


def _report_timestamp(value: str | None) -> str | None:
    if not value:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return f"{value} UTC"
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def generate_report_pdf(
    report: dict,
    record_id: int,
    created_at: str | None = None,
    case_number: str | None = None,
    lifecycle: dict | None = None,
    exported_by: str | None = None,
) -> bytes:
    report = normalize_duplicate_report(report)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        topMargin=18 * mm, bottomMargin=16 * mm, leftMargin=18 * mm, rightMargin=18 * mm,
        title=case_number or f"Image Integrity Report #{record_id}",
    )
    story = []

    file_info = report.get("file") or {}
    risk = report.get("risk_assessment") or {}
    metadata = report.get("metadata") or {}
    gps = report.get("gps") or {}
    integrity = report.get("metadata_integrity") or {}
    consistency = report.get("metadata_consistency") or {}
    ela = report.get("ela") or {}
    manipulation = report.get("manipulation") or {}
    hashing = report.get("hashing") or {}
    duplicate = report.get("duplicate_detection") or {}
    stego = report.get("steganography") or {}
    ai = report.get("ai_deepfake") or {}
    faces = report.get("face_object_detection") or {}
    split = report.get("subject_background_split") or {}
    search = report.get("source_search") or {}
    confirmed = report.get("evidence_sources") or []
    ocr = report.get("embedded_text") or {}
    device = report.get("device_lookup") or {}
    lifecycle = lifecycle or report.get("lifecycle") or {}
    case_label = str(case_number or report.get("case_number") or f"Report #{record_id}")
    analyzed_at = _report_timestamp(lifecycle.get("created_at") or created_at)
    exported_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    # ---- Header -----------------------------------------------------------
    story.append(Paragraph("Image Integrity &amp; Authenticity Detection System", STYLE_TITLE))
    title_details = [case_label, file_info.get("original_filename") or "Unknown file"]
    export_details = [f"Exported {exported_at}"]
    if analyzed_at:
        export_details.insert(0, f"Analyzed {analyzed_at}")
    if exported_by:
        export_details.append(f"Exported by {exported_by}")
    story.append(Paragraph(
        "<br/>".join(" &nbsp;·&nbsp; ".join(escape(str(item)) for item in line)
                     for line in (title_details, export_details)),
        STYLE_SUBTITLE,
    ))
    story.append(HRFlowable(width="100%", thickness=1, color=BORDER, spaceAfter=10))

    # ---- Risk assessment ----------------------------------------------------
    score = risk.get("risk_score")
    level = risk.get("risk_level") if score is not None else None
    color = RISK_COLORS.get(level, SUBTLE)
    level_style = ParagraphStyle("RiskLevelColored", parent=STYLE_RISK_LEVEL, textColor=color)
    score_limit = risk.get("score_limit", 100)
    score_text = f"{score} / {score_limit}" if score is not None else "Unavailable"
    risk_block = [[
        Paragraph(escape(score_text), level_style),
    ], [
        Paragraph(escape(str(level or "Review score")),
                  ParagraphStyle("lvl2", parent=STYLE_RISK_SCORE, textColor=color, fontSize=11)),
    ]]
    dash = risk.get("dashboard") or {}
    dash_labels = {
        "metadata": "Metadata", "gps": "GPS", "camera_information": "Camera information",
        "date_time": "Date / time", "metadata_consistency": "Metadata consistency",
        "metadata_integrity": "Metadata integrity", "ela": "ELA",
        "manipulation": "Editing / manipulation",
        "sha256": "SHA-256", "duplicate_detection": "Duplicate detection",
        "steganography": "Steganography", "ai_deepfake": "AI / deepfake", "embedded_text": "Embedded text",
    }
    dash_rows = [[Paragraph(escape(str(dash_labels.get(k, k))), STYLE_BODY), _status_paragraph(v)]
                 for k, v in dash.items()]
    score_cell = Table(risk_block, colWidths=[48 * mm], hAlign="LEFT")
    score_cell.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1, color),
        ("BACKGROUND", (0, 0), (-1, -1), colors.Color(color.red, color.green, color.blue, alpha=0.07)),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 14),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    story.append(Paragraph("FINAL REPORT — OVERALL ASSESSMENT", ParagraphStyle("AssessmentHeading", parent=STYLE_H2, textColor=colors.HexColor("#d5e0e9"), backColor=colors.HexColor("#32485a"), borderPadding=6, spaceAfter=12)))
    if dash_rows:
        dash_table = Table(dash_rows, colWidths=[54 * mm, 62 * mm])
        dash_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
            ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, BORDER),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        header_row = Table([[score_cell, dash_table]], colWidths=[51 * mm, 118 * mm])
        header_row.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ]))
        story.append(header_row)
    else:
        story.append(score_cell)

    score_method = risk.get("score_method")
    if score_method:
        story.append(Spacer(1, 6))
        thresholds = risk.get("score_thresholds") or {}
        method_rows = [("Scoring method", score_method)]
        if thresholds.get("medium") is not None and thresholds.get("high") is not None:
            method_rows.append(("Review thresholds",
                                f"Medium at {thresholds['medium']} points, high at {thresholds['high']} points."))
        story.append(_kv_table(method_rows, col_widths=(51 * mm, 118 * mm)))
        breakdown = risk.get("scoring_breakdown") or []
        if breakdown:
            story.append(_kv_table([
                (f"+{item['points']} points", item.get("label")) for item in breakdown
            ], col_widths=(51 * mm, 118 * mm)))

    factors = risk.get("contributing_factors") or []
    if factors and not score_method:
        story.append(Spacer(1, 6))
        story.append(Paragraph("Contributing factors", STYLE_BODY))
        story.append(ListFlowable(
            [ListItem(Paragraph(escape(str(f)), STYLE_BODY), leftIndent=8) for f in factors],
            bulletType="bullet", start="•",
        ))
    if risk.get("disclaimer"):
        story.append(Spacer(1, 6))
        story.append(Paragraph(f"<i>{escape(str(risk['disclaimer']))}</i>", STYLE_SMALL))
    story.extend(_analysis_coverage(report.get("analysis_health") or {}))

    # ---- Metadata -----------------------------------------------------------
    basic = metadata.get("basic_information") or {}
    dt = metadata.get("date_time") or {}
    cam = metadata.get("camera_device") or {}
    container_meta = metadata.get("container_metadata") or {}
    settings = metadata.get("camera_settings") or {}

    file_size = file_info.get("file_size_bytes", basic.get("file_size_bytes"))
    story.append(_section_card("Basic Information", _kv_table([
        ("File name", file_info.get("original_filename") or basic.get("file_name")),
        ("Decoded format", file_info.get("detected_format") or basic.get("file_type")),
        ("Detected MIME type", file_info.get("sniffed_mime")),
        ("File size", f"{file_size:,} bytes" if isinstance(file_size, int) else None),
        ("Resolution", file_info.get("resolution") or basic.get("resolution")),
        ("Aspect ratio", file_info.get("aspect_ratio") or basic.get("aspect_ratio")),
        ("Frame count", file_info.get("frame_count")),
    ])))

    # Module 01's intake trace. It belongs in an exported report: it is the
    # record of which validation checks the file passed before anything else
    # was allowed to run on it.
    steps = (report.get("preprocessing") or {}).get("pipeline_steps") or []
    if steps:
        story.append(Paragraph(
            "Intake validation · " + escape(" · ".join(
                f"{s.get('step') or s.get('name') or 'Check'} — {s.get('status')}"
                + (f" ({s.get('detail')})" if s.get("detail") else "")
                for s in steps if isinstance(s, dict)
            )),
            STYLE_SMALL,
        ))
        story.append(Spacer(1, 4))
    story.append(_section_card("Date &amp; Time", _kv_table([
        ("Original capture date", dt.get("original_capture_date")), ("Capture time", dt.get("capture_time")),
        ("EXIF digitized date", dt.get("digitized_date")),
        ("Modification date", dt.get("modification_date")), ("Timezone", dt.get("timezone")),
        ("XMP DateCreated / CreateDate / DateTimeOriginal",
         dt.get("xmp_date_created") or dt.get("xmp_create_date") or dt.get("xmp_datetime_original")),
        ("XMP ModifyDate", dt.get("xmp_modify_date")),
        ("Container creation date", dt.get("container_date_created")),
        ("Container modification date", dt.get("container_date_modified")),
    ])))

    # Module 04A - Metadata consistency follows the extracted metadata fields.
    story.append(Paragraph("Metadata Consistency Analysis", STYLE_H2))
    consistency_warnings = consistency.get("warnings") or []
    consistency_observations = consistency.get("observations") or []
    consistency_checks = consistency.get("checks") or []
    if consistency_checks:
        story.append(_kv_table([
            (check.get("check"), check.get("status")) for check in consistency_checks
        ]))
    if consistency_warnings:
        story.append(ListFlowable(
            [ListItem(Paragraph(
                escape(str(warning)),
                STYLE_WARN_ITEM,
            ), leftIndent=8) for warning in consistency_warnings],
            bulletType="bullet",
        ))
    if consistency_observations:
        story.append(Paragraph("Consistency notes:", STYLE_SMALL))
        story.append(ListFlowable(
            [ListItem(Paragraph(escape(str(note)), STYLE_SMALL), leftIndent=8)
             for note in consistency_observations],
            bulletType="bullet",
        ))
    has_comparable_consistency = any(
        check.get("status") == "ok" for check in consistency_checks
    )
    if consistency.get("available") is False:
        story.append(Paragraph(
            escape(str(consistency.get("message") or "Metadata consistency analysis was unavailable.")),
            STYLE_BODY,
        ))
    elif not consistency_checks and not consistency_warnings:
        story.append(Paragraph(
            "This saved report does not contain a separate metadata-consistency result.", STYLE_BODY
        ))
    elif not consistency_warnings and not has_comparable_consistency:
        story.append(Paragraph("Insufficient comparable metadata to assess consistency.", STYLE_BODY))
    elif not consistency_warnings and not consistency_observations:
        story.append(Paragraph("No major metadata inconsistency detected.", STYLE_BODY))

    story.append(_section_card("Camera / Device", _kv_table([
        ("Manufacturer", cam.get("manufacturer")), ("Model", cam.get("model")),
        ("XMP manufacturer", cam.get("xmp_manufacturer")), ("XMP model", cam.get("xmp_model")),
        ("Container make", container_meta.get("make")), ("Container model", container_meta.get("model")),
        ("Lens make", cam.get("lens_make")), ("Lens model", cam.get("lens_model")),
        ("Focal length", cam.get("focal_length")),
    ])))
    # Section 4.1: the matched device photo and spec snippet must also appear
    # in the Metadata section of the exported report, taken from the cached
    # lookup rather than re-calling the API at export time.
    story.extend(_device_block(device))

    story.append(_section_card("Camera Settings", _kv_table([
        ("ISO", settings.get("iso")), ("Aperture", settings.get("aperture")),
        ("Shutter speed", settings.get("shutter_speed")), ("Flash", settings.get("flash")),
        ("White balance", settings.get("white_balance")),
    ])))

    # ---- GPS ------------------------------------------------------------
    story.append(Paragraph("GPS &amp; Geolocation Intelligence", STYLE_H2))
    if gps.get("available"):
        story.append(_kv_table([
            ("Coordinate source", gps.get("coordinate_source") or "EXIF GPS IFD"),
            ("Latitude", gps.get("latitude")), ("Longitude", gps.get("longitude")),
            ("Altitude", f"{gps['altitude_m']} m" if gps.get("altitude_m") is not None else None),
            ("GPS timestamp", gps.get("timestamp_utc")),
            ("Reverse-geocoded place", gps.get("place_name")),
            ("Geocoding service", gps.get("geocoder")),
        ]))
    else:
        story.append(Paragraph(
            escape(str(gps.get("message") or "GPS not available.")), STYLE_BODY,
        ))

    # ---- Metadata integrity ------------------------------------------------
    story.append(Paragraph("Metadata Integrity Analysis", STYLE_H2))
    warnings = integrity.get("warnings") or []
    observations = integrity.get("observations") or []
    integrity_checks = integrity.get("checks") or []
    if integrity_checks:
        story.append(_kv_table([
            (check.get("check"), check.get("status")) for check in integrity_checks
        ]))
    if warnings:
        story.append(ListFlowable(
            [ListItem(Paragraph(
                escape(str(w)),
                STYLE_WARN_ITEM,
            ), leftIndent=8) for w in warnings],
            bulletType="bullet",
        ))
    if observations:
        story.append(Paragraph("Metadata notes:", STYLE_SMALL))
        story.append(ListFlowable(
            [ListItem(Paragraph(escape(str(note)), STYLE_SMALL), leftIndent=8)
             for note in observations],
            bulletType="bullet",
        ))
    if not integrity or integrity.get("available") is False:
        story.append(Paragraph(
            escape(str(integrity.get("message") or "Metadata integrity analysis was unavailable.")),
            STYLE_BODY,
        ))
    elif not warnings and not observations:
        story.append(Paragraph("No metadata-integrity warnings detected.", STYLE_BODY))

    # ---- Pixel editing indicators -----------------------------------------
    story.append(Paragraph("Editing / Manipulation Indicators", STYLE_H2))
    if manipulation:
        story.append(_kv_table([
            ("Assessment", manipulation.get("label") or manipulation.get("status")),
            ("Summary", manipulation.get("message")),
            ("Score contribution", "This summary adds zero points. Applicable JPEG findings are scored under ELA."),
        ]))
        for check_name, check in (manipulation.get("checks") or {}).items():
            name = check.get("title") or {"clone_detection": "Copy-move / clone detection", "noise_analysis": "Noise consistency"}.get(check_name, check_name)
            story.append(_kv_table([
                (name, str(check.get("status", "")).replace("_", " ")),
                ("Finding", check.get("message")),
            ]))
        indicator_path = _static_path(manipulation.get("preview_url"))
        if indicator_path:
            story.append(RLImage(str(indicator_path), width=150 * mm, height=95 * mm, kind="proportional"))
        if manipulation.get("disclaimer"):
            story.append(Paragraph(escape(str(manipulation["disclaimer"])), STYLE_SMALL))
    else:
        story.append(Paragraph("Not analyzed in this saved report. Upload again to run editing checks.", STYLE_BODY))

    # ---- ELA --------------------------------------------------------------
    png_residual = ela.get("coverage") == "png_pixel_residual"
    story.append(Paragraph("PNG Pixel Variation" if png_residual else "Error Level Analysis (ELA)", STYLE_H2))
    if ela.get("available") is not False and ela.get("applicable"):
        if ela.get("counts_toward_risk") is False and ela.get("message"):
            story.append(Paragraph(f"<i>{escape(ela['message'])}</i>", STYLE_SMALL))
            story.append(Spacer(1, 4))
        heatmap_path = _static_path(ela.get("heatmap_url"))
        comparison = _image_comparison(file_info, heatmap_path, "Local PNG pixel variation" if png_residual else "Amplified JPEG residual")
        if comparison:
            story.append(comparison)
        if ela.get("heatmap_url") and not heatmap_path:
            story.append(Paragraph("The saved residual image is unavailable.", STYLE_SMALL))
        story.append(Spacer(1, 6))
        ela_score = ela.get("suspicious_score")
        width, height = ela.get("working_width"), ela.get("working_height")
        story.append(_kv_table([
            ("Residual score", "Informational" if png_residual else f"{ela_score} / 100" if ela_score is not None else "Unavailable"),
            ("Working image", f"{width} x {height} pixels" if width and height else None),
            ("Region note", ela.get("suspicious_region_note")),
            ("Candidate regions", " · ".join(
                f"x={region.get('x')}, y={region.get('y')}, "
                f"width={region.get('width')}, height={region.get('height')} "
                "(normalized coordinates)"
                for region in (ela.get("suspicious_regions") or [])
            ) or ("None localized" if ela_score is not None else "Unavailable")),
        ]))
        story.append(Paragraph(f"<i>{escape(str(ela.get('disclaimer', '')))}</i>", STYLE_SMALL))
    else:
        default_message = "ELA was unavailable." if not ela or ela.get("available") is False else "ELA did not apply to this file."
        story.append(Paragraph(
            escape(str(ela.get("message") or default_message)), STYLE_BODY
        ))

    # ---- Hashing / duplicates ----------------------------------------------
    story.append(Paragraph("Image Hashing &amp; Duplicate Detection", STYLE_H2))
    story.append(Paragraph(
        "Cryptographic digests identify exact file bytes. Perceptual hashes summarize visual "
        "structure for similarity comparisons and may help match resized or recompressed images. "
        "Hashes do not detect every edit or prove image authenticity.",
        STYLE_SMALL,
    ))
    story.append(_kv_table([
        ("SHA-256", hashing.get("sha256")), ("SHA-384", hashing.get("sha384")),
        ("SHA-512", hashing.get("sha512")), ("SHA3-256", hashing.get("sha3_256")),
        ("MD5 (legacy compatibility)", hashing.get("md5")),
        ("pHash (perceptual; used for duplicate matching)", hashing.get("phash")),
        ("dHash (difference hash)", hashing.get("dhash")),
        ("aHash (average hash)", hashing.get("ahash")),
        ("Perceptual hash coverage", hashing.get("phash_note")),
        ("Duplicate check", duplicate.get("message")),
    ], col_widths=(45 * mm, 124 * mm), word_wrap_values=True))

    # ---- AI / Deepfake ------------------------------------------------------
    story.append(Paragraph("AI-Generated / Deepfake Analysis", STYLE_H2))
    generation_score = ai.get("probability_percent")
    face_score = ai.get("face_manipulation_percent")
    if ai.get("available") is False or (generation_score is None and face_score is None):
        story.append(Paragraph(
            escape(str(ai.get("disclaimer") or ai.get("message") or "No detector produced a result.")),
            STYLE_BODY,
        ))
    else:
        rows = [
            ("Detector", ai.get("provider") or "Unspecified in saved report"),
            ("AI-generation model score", f"{generation_score}%" if generation_score is not None else "Unavailable"),
            ("Face-manipulation model score", f"{face_score}%" if face_score is not None else "Unavailable"),
        ]
        if ai.get("likely_generator"):
            rows.append(("Provider's highest-ranked generator", ai["likely_generator"]))
        story.append(_kv_table(rows, col_widths=(61 * mm, 108 * mm)))
        if ai.get("disclaimer"):
            story.append(Paragraph(escape(str(ai["disclaimer"])), STYLE_SMALL))

    # ---- Steganography ------------------------------------------------------
    story.append(Paragraph("Steganography Detection", STYLE_H2))
    story.append(Paragraph(escape(str(stego.get("message") or "No steganography result was recorded.")), STYLE_BODY))
    for ind in stego.get("indicators", []):
        story.append(Paragraph(f"• {escape(str(ind))}", STYLE_WARN_ITEM))
    recovery = stego.get("payload_recovery")
    if recovery:
        story.append(Spacer(1, 4))
        if recovery.get("recovered"):
            story.append(Paragraph("<b>Recovered payload</b>", STYLE_BODY))
            story.append(_kv_table([
                ("Extraction method", recovery.get("method")),
                ("Length", f"{recovery.get('length_bytes')} bytes" if recovery.get("length_bytes") else None),
                ("Recovered filename", recovery.get("download_name")),
            ], col_widths=(45 * mm, 124 * mm)))
        elif recovery.get("candidate"):
            story.append(Paragraph("<b>Unconfirmed least-significant-bit text candidate</b>", STYLE_BODY))
            story.append(_kv_table([
                ("Read-back layout", recovery.get("method")),
            ], col_widths=(45 * mm, 124 * mm)))
        elif recovery.get("confirmed"):
            story.append(Paragraph("<b>Recognized payload framing</b>", STYLE_BODY))
        if recovery.get("note"):
            story.append(Paragraph(escape(str(recovery["note"])), STYLE_SMALL))
        if (recovery.get("recovered") or recovery.get("candidate")) and recovery.get("text"):
            story.append(Paragraph("Stored text preview", STYLE_SMALL))
            story.append(Paragraph(escape(str(recovery["text"])).replace("\n", "<br/>"), STYLE_BODY))
    aletheia = stego.get("aletheia") or {}
    if aletheia and not (stego.get("jpeg_dct") and aletheia.get("status") == "not_applicable"):
        maximum = aletheia.get("max_estimated_payload")
        story.append(Spacer(1, 4))
        story.append(_kv_table([
            ("Aletheia mode", aletheia.get("mode")),
            ("Aletheia result", str(aletheia.get("status", "")).replace("_", " ")),
            ("Largest SPA estimate", f"{maximum:.1%}" if maximum is not None else None),
            ("Coverage", aletheia.get("coverage")),
            ("Limit", aletheia.get("limitation")),
        ], col_widths=(45 * mm, 125 * mm)))
    external = stego.get("external_tools") or {}
    for key in ("stegoveritas", "zsteg", "binwalk"):
        tool = external.get(key) or {}
        if not tool:
            continue
        findings = tool.get("findings") or []
        rendered_findings = []
        for finding in findings[:5]:
            if isinstance(finding, dict):
                rendered_findings.append(
                    f"{finding.get('layout', finding.get('offset_hex', finding.get('offset', '—')))}: "
                    f"{finding.get('description', '')}"
                )
            else:
                rendered_findings.append(str(finding))
        story.append(Spacer(1, 4))
        story.append(_kv_table([
            ("External engine", tool.get("engine")),
            ("Operational status", str(tool.get("status", "")).replace("_", " ")),
            ("Forensic outcome", str(tool.get("outcome", "")).replace("_", " ")),
            ("Mode", tool.get("mode")),
            ("Runtime", f"{tool.get('duration_ms') / 1000:.2f}s" if tool.get("duration_ms") is not None else None),
            ("Findings", " | ".join(rendered_findings) if rendered_findings else "None"),
            ("Limit", tool.get("limitation")),
        ], col_widths=(45 * mm, 125 * mm)))
    lsb_path = _static_path(stego.get("lsb_preview_url"))
    if lsb_path:
        story.append(Spacer(1, 4))
        story.append(_image_comparison(file_info, lsb_path, "Least-significant-bit plane"))
    check_rows = [(c.get("name"), f"{c.get('status', '').replace('_', ' ')} - {c.get('detail', '')}")
                  for c in stego.get("checks", [])]
    if check_rows:
        story.append(Spacer(1, 4))
        story.append(_kv_table(check_rows, col_widths=(45 * mm, 125 * mm)))
    if stego.get("disclaimer"):
        story.append(Paragraph(f"<i>{escape(str(stego['disclaimer']))}</i>", STYLE_SMALL))

    deep_scan = stego.get("deep_scan") or {}
    if deep_scan:
        story.append(Paragraph("Follow-up Steganography Scan", STYLE_H2))
        story.append(_kv_table([
            ("Scan coverage", str(deep_scan.get("status") or "Unknown").replace("_", " ")),
            ("Result", deep_scan.get("summary")),
            ("Cross-check", (deep_scan.get("cross_verification") or {}).get("message")),
        ], col_widths=(45 * mm, 124 * mm)))
        for tool in (deep_scan.get("tools") or {}).values():
            engine = tool.get("engine") or "Follow-up tool"
            status = str(tool.get("status") or "Unknown").replace("_", " ")
            rows = [(engine, status), ("Result", tool.get("message"))]
            if tool.get("artifact_sha256"):
                rows.append(("Artifact SHA-256", tool["artifact_sha256"]))
            story.append(_kv_table(rows, col_widths=(45 * mm, 124 * mm)))
    password_recovery = stego.get("password_recovery") or {}
    if password_recovery:
        rows = [("Recovery attempt", str(password_recovery.get("status") or "Unknown").replace("_", " ")),
                ("Result", password_recovery.get("message"))]
        if password_recovery.get("sha256"):
            rows.append(("Recovered payload SHA-256", password_recovery["sha256"]))
        story.append(_kv_table(rows, col_widths=(45 * mm, 124 * mm)))

    # ---- Faces --------------------------------------------------------------
    story.append(Paragraph("Face / Object / Position Detection", STYLE_H2))
    annotated_path = _static_path(faces.get("annotated_image_url"))
    if annotated_path:
        story.append(RLImage(str(annotated_path), width=140 * mm, height=90 * mm, kind="proportional"))
        story.append(Spacer(1, 6))
    counts = faces.get("counts") or {}
    if not faces or faces.get("available") is False:
        story.append(Paragraph(
            escape(str(faces.get("message") or faces.get("note") or "Face detection was unavailable.")),
            STYLE_BODY,
        ))
    elif counts:
        rows = [(k, v) for k, v in counts.items()]
        for i, d in enumerate(faces.get("detections", [])[:10], start=1):
            conf = f" ({d['confidence']:.0%})" if d.get("confidence") is not None else ""
            rows.append((f"Face {i}{conf}",
                         f"x={d.get('x')} y={d.get('y')} w={d.get('width')} h={d.get('height')}"))
        story.append(_kv_table(rows))
    else:
        story.append(Paragraph("No faces detected.", STYLE_BODY))
    if faces.get("detector"):
        story.append(Paragraph(f"Detector · {escape(str(faces['detector']))}", STYLE_BODY))
    if faces.get("available") is not False and faces.get("note"):
        story.append(Paragraph(escape(str(faces["note"])), STYLE_SMALL))

    # ---- Module 12 - OCR & embedded text ------------------------------------
    story.append(Spacer(1, 10))
    story.append(Paragraph("Embedded Text &amp; OCR", STYLE_H2))
    if not ocr.get("available"):
        story.append(Paragraph(
            escape(str(ocr.get("message") or "OCR was not available.")), STYLE_BODY
        ))
    else:
        ocr_path = _static_path(ocr.get("annotated_image_url"))
        if ocr_path:
            story.append(RLImage(str(ocr_path), width=140 * mm, height=90 * mm, kind="proportional"))
            story.append(Spacer(1, 6))
        story.append(Paragraph(escape(str(ocr.get("message", ""))), STYLE_BODY))

        regions = ocr.get("regions") or []
        if regions:
            header = [
                Paragraph("<b>Type</b>", STYLE_SMALL),
                Paragraph("<b>Confidence</b>", STYLE_SMALL),
                Paragraph("<b>Position (x, y, w, h)</b>", STYLE_SMALL),
                Paragraph("<b>Extracted text</b>", STYLE_SMALL),
            ]
            rows = [header]
            for region in regions[:14]:
                rows.append([
                    Paragraph(escape(str(region.get("type", ""))), STYLE_BODY),
                    Paragraph(f"{region.get('confidence', '')}%", STYLE_BODY),
                    Paragraph(
                        f"{region.get('x')}, {region.get('y')}, "
                        f"{region.get('width')}, {region.get('height')}",
                        STYLE_SMALL,
                    ),
                    Paragraph(escape(str(region.get("text") or "")[:90]), STYLE_BODY),
                ])
            table = Table(rows, colWidths=[24 * mm, 20 * mm, 38 * mm, 90 * mm], repeatRows=1)
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), CARD_BG),
                ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, BORDER),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]))
            story.append(Spacer(1, 4))
            story.append(table)
            if len(regions) > 14:
                story.append(Paragraph(
                    f"<i>+ {len(regions) - 14} further region(s) not listed.</i>", STYLE_SMALL
                ))
        if ocr.get("disclaimer"):
            story.append(Paragraph(f"<i>{escape(str(ocr['disclaimer']))}</i>", STYLE_SMALL))

    # ---- Image enhancement --------------------------------------------------
    # Only what the examiner actually rendered. Nothing is generated at export
    # time: an enhanced view belongs in the report because somebody looked at
    # it, and it is printed with the settings that produced it so the same
    # view can be reproduced from the original.
    from app.services.spatial_techniques import rendered_previews

    enhancements = rendered_previews(record_id)
    if enhancements:
        story.append(Paragraph("Image Enhancement", STYLE_H2))
        story.append(Paragraph(
            f"{len(enhancements)} enhanced view(s) were rendered while examining this case. "
            "The views were rendered from the submitted image for visual examination.", STYLE_BODY))
        story.append(Spacer(1, 6))

        original_path = _static_path(file_info.get("preview_url"))
        for item in enhancements:
            path = _static_path(item.get("preview_url"))
            if not path:
                continue

            story.append(Paragraph(
                f"<b>{escape(str(item.get('technique_label') or item.get('technique')))}</b>",
                STYLE_BODY))

            cells = []
            if original_path:
                cells.append(RLImage(str(original_path), width=82 * mm, height=58 * mm,
                                     kind="proportional"))
            cells.append(RLImage(str(path), width=82 * mm, height=58 * mm, kind="proportional"))
            captions = [Paragraph("<i>Submitted image preview</i>", STYLE_SMALL)] if original_path else []
            captions.append(Paragraph("<i>Enhanced</i>", STYLE_SMALL))

            pair = Table([cells, captions], colWidths=[85 * mm] * len(cells))
            pair.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
            story.append(pair)

            settings = item.get("settings") or {}
            if settings:
                story.append(Paragraph(
                    "Settings: " + escape(", ".join(f"{k}={v}" for k, v in settings.items())),
                    STYLE_SMALL))
            for step in item.get("steps_applied") or []:
                story.append(Paragraph(f"• {escape(str(step))}", STYLE_SMALL))
            if item.get("rendered_at"):
                story.append(Paragraph(
                    f"<font size=6>Rendered {escape(str(item['rendered_at']).replace('T', ' '))} UTC"
                    "</font>", STYLE_SMALL))
            story.append(Spacer(1, 10))

        story.append(Paragraph(
            "<i>Enhancement contributes nothing to the risk score. Brightening or sharpening a "
            "picture says nothing about whether it is authentic - these views exist to let a "
            "human see detail that is present but hard to make out.</i>", STYLE_SMALL))

    # ---- Subject / background split + online source search ------------------
    story.append(Paragraph("Reverse Image &amp; Online Source Analysis", STYLE_H2))

    # The two cut-outs, side by side, so the reader can judge for themselves
    # whether the separation was clean before reading anything into the hits.
    cuts = (split.get("regions") or {})
    cut_cells, cut_captions = [], []
    for name in ("subject", "background"):
        path = _static_path((cuts.get(name) or {}).get("url"))
        if path:
            cut_cells.append(RLImage(str(path), width=82 * mm, height=60 * mm, kind="proportional"))
            cut_captions.append(Paragraph(f"<i>{escape(cuts[name]['label'])}</i>", STYLE_SMALL))
    if cut_cells:
        cut_table = Table([cut_cells, cut_captions], colWidths=[85 * mm] * len(cut_cells))
        cut_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story.append(cut_table)
        story.append(Spacer(1, 4))
    if split.get("method"):
        story.append(Paragraph(
            f"Separation: {escape(split['method'])}"
            f"{'' if split.get('reliable') else ' — flagged as not reliable'}.", STYLE_SMALL))
    if split.get("message"):
        story.append(Paragraph(f"<i>{escape(split['message'])}</i>", STYLE_SMALL))
    if split:
        story.append(Spacer(1, 6))

    # Which links this report prints. Once an examiner has confirmed even one
    # source, that is the finding and the raw provider list is noise - printing
    # both would put dozens of unchecked leads next to the handful somebody
    # actually vouched for. With nothing confirmed there is no finding yet, so
    # the full provider list is printed as the record of what was searched.
    regions = search.get("regions") or []
    total_matches = sum(len(r.get("matches") or []) for r in regions)

    if not search.get("configured", bool(regions)):
        story.append(Paragraph(
            escape(str(search.get("message") or "Online source search is not configured.")),
            STYLE_BODY,
        ))
    elif confirmed:
        completed_providers = {
            str(provider["name"])
            for region in regions for provider in (region.get("providers") or [])
            if provider.get("status") == "ok" and provider.get("name")
        }
        if completed_providers or total_matches:
            summary = f"Completed provider searches returned {total_matches} leads. Provider leads are available in the case record."
        else:
            summary = "No completed provider search was recorded."
        story.append(Paragraph(escape(summary), STYLE_BODY))
        if completed_providers:
            story.append(Paragraph(
                "Completed providers · " + escape(", ".join(sorted(completed_providers))), STYLE_SMALL))
        if search.get("status") in {"limited", "unavailable"} and search.get("message"):
            story.append(Paragraph(escape(str(search["message"])), STYLE_SMALL))
    else:
        if not regions:
            story.append(Paragraph("No completed search surface was recorded.", STYLE_BODY))
        for region in regions:
            story.append(Paragraph(
                f"<b>{escape(str(region.get('label') or region.get('region') or 'Search surface'))}</b>"
                + (f" — {escape(str(region['purpose']))}" if region.get("purpose") else ""), STYLE_BODY))

            providers = region.get("providers") or []
            provider_states = [
                f"{prov.get('name')}: "
                + (f"{prov.get('match_count', 0)} match(es)" if prov.get("status") == "ok"
                   else str(prov.get("status") or "Unknown").replace("_", " "))
                for prov in providers
            ]
            if provider_states:
                story.append(Paragraph(" &nbsp;·&nbsp; ".join(escape(s) for s in provider_states),
                                       STYLE_SMALL))

            matches = region.get("matches") or []
            if not matches:
                status = region.get("status")
                completed = any(provider.get("status") == "ok" for provider in providers)
                if status in {"unavailable", "not_applicable"}:
                    finding = region.get("message") or "Search did not complete for this surface."
                elif status == "complete" or completed:
                    finding = region.get("message") or "Completed providers returned no public match for this surface."
                else:
                    finding = region.get("message") or "No completed search was recorded for this surface."
                story.append(Paragraph(escape(str(finding)), STYLE_SMALL))
                story.append(Spacer(1, 6))
                continue

            rows = [[Paragraph("<b>Source</b>", STYLE_SMALL),
                     Paragraph("<b>Found by</b>", STYLE_SMALL),
                     Paragraph("<b>Date</b>", STYLE_SMALL)]]
            for match in matches[:12]:
                date = match.get("date_discovered")
                # The date's provenance travels with it: a crawl date from a
                # provider and a date read off a URL are not the same evidence.
                date_text = (f"{escape(str(date))}<br/><font size=6>{escape(str(match.get('date_source') or ''))}"
                             "</font>") if date else "—"
                similarity = match.get("similarity_percent")
                url = str(match.get("url") or "")
                title = escape(str(match.get("title") or match.get("website") or "Source")[:110])
                rows.append([
                    Paragraph(f"{title}<br/>{_source_url(url)}", STYLE_SMALL),
                    Paragraph(escape(", ".join(match.get("found_by") or []))
                              + (f"<br/>{similarity}% similar" if similarity is not None else ""),
                              STYLE_SMALL),
                    Paragraph(date_text, STYLE_SMALL),
                ])
            table = Table(rows, colWidths=[99 * mm, 40 * mm, 30 * mm], repeatRows=1, splitInRow=1)
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), CARD_BG),
                ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, BORDER),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]))
            story.append(Spacer(1, 3))
            story.append(table)
            if len(matches) > 12:
                story.append(Paragraph(f"{len(matches) - 12} additional leads in the case record.", STYLE_SMALL))
            story.append(Spacer(1, 8))

    if search.get("note"):
        story.append(Paragraph(f"<i>{escape(search['note'])}</i>", STYLE_SMALL))

    # ---- Sources the examiner confirmed by hand -----------------------------
    # These are the only links in this report that a person vouched for, and
    # the only ones carrying a name and a timestamp.
    story.append(Spacer(1, 10))
    story.append(HRFlowable(width="100%", thickness=0.5, color=BORDER, spaceAfter=6))
    story.append(Paragraph("Sources Confirmed by the Examiner", STYLE_H2))

    if not confirmed:
        story.append(Paragraph(
            "No examiner confirmation is recorded for this case.",
            STYLE_SMALL))
    else:
        rows = [[Paragraph("<b>Source</b>", STYLE_SMALL),
                 Paragraph("<b>Examiner's reading</b>", STYLE_SMALL),
                 Paragraph("<b>Added by</b>", STYLE_SMALL)]]
        for item in confirmed:
            url = str(item.get("url") or "")
            title = escape(str(item.get("title") or item.get("website") or "Source")[:110])
            surface = escape(str(item.get("region") or "manual"))
            found_by = ", ".join(item.get("found_by") or []) or "entered by hand"
            date = item.get("date_discovered")
            provenance = (
                f"<br/><font size=6>{escape(str(date))} — "
                f"{escape(str(item.get('date_source') or 'date source not stated'))}</font>"
                if date else ""
            )
            reading = escape(str(item.get("assessment_label") or "Kept for review"))
            if item.get("note"):
                reading += f"<br/><font size=6>{escape(str(item['note'])[:300])}</font>"
            added_at = _report_timestamp(item.get("added_at")) or ""
            rows.append([
                Paragraph(
                    f"{title}<br/>{_source_url(url)}"
                    f"<br/><font size=6>surface: {surface} · found by: {escape(found_by)}</font>"
                    f"{provenance}",
                    STYLE_SMALL),
                Paragraph(reading, STYLE_SMALL),
                Paragraph(f"{escape(str(item.get('added_by') or '—'))}"
                          f"<br/><font size=6>{escape(added_at)}</font>", STYLE_SMALL),
            ])

        table = Table(rows, colWidths=[94 * mm, 45 * mm, 30 * mm], repeatRows=1, splitInRow=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), CARD_BG),
            ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, BORDER),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story.append(table)
        story.append(Spacer(1, 4))
        story.append(Paragraph(
            "The named examiner recorded these findings about where related images appeared.", STYLE_SMALL))

    # ---- Report lifecycle (spec section 5) ----------------------------------
    if lifecycle:
        story.append(Paragraph("Report Lifecycle", STYLE_H2))
        story.append(_kv_table([
            ("Created", analyzed_at),
            ("Expires", "No scheduled expiry" if lifecycle.get("retained") else _report_timestamp(lifecycle.get("expires_at"))),
            ("Retained by admin", "Yes" if lifecycle.get("retained") else "No"),
            ("Retention policy", lifecycle.get("note")),
        ], col_widths=(45 * mm, 125 * mm)))

    def draw_footer(canvas, document):
        left = document.leftMargin
        right = document.pagesize[0] - document.rightMargin
        canvas.setStrokeColor(BORDER)
        canvas.line(left, 13 * mm, right, 13 * mm)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(SUBTLE)
        canvas.drawString(left, 9 * mm, case_label[:72])
        canvas.drawRightString(right, 9 * mm, f"Page {document.page}")

    doc.build(story, onFirstPage=draw_footer, onLaterPages=draw_footer)
    return buf.getvalue()
