"""Module 04 - Metadata Integrity Analysis.

Reports metadata coverage and software provenance. Cross-field comparisons live
in :mod:`app.services.consistency` so integrity and consistency stay distinct.
"""

def analyze_metadata_integrity(metadata: dict, manipulation: dict | None = None) -> dict:
    if metadata.get("available") is False:
        return {
            "available": False,
            "warnings": [],
            "observations": [],
            "checks": [],
            "has_warnings": False,
            "message": metadata.get("message") or "Metadata extraction did not complete.",
        }

    observations = []
    checks = []
    xmp = metadata.get("xmp_metadata") or {}
    container = metadata.get("container_metadata") or {}
    software = metadata.get("software_tag") or xmp.get("software") or container.get("software") or ""
    software_source = (
        "EXIF Software" if metadata.get("software_tag") else
        "XMP Software" if xmp.get("software") else "container Software"
    )

    # A software tag is provenance, not proof that pixels or metadata were
    # changed. Keep its source visible without treating it as a consistency issue.
    if software:
        observations.append(
            f"The {software_source} field reports '{software}'. This is editable provenance "
            "metadata and does not establish which changes, if any, were made to the image."
        )
        checks.append({"check": "Software metadata", "status": "note", "source": software_source})
    else:
        checks.append({"check": "Software metadata", "status": "not_available"})

    # Missing EXIF limits the available record, but does not by itself show
    # whether image pixels or remaining metadata were altered.
    if metadata.get("has_exif") is False:
        observations.append(
            "No EXIF metadata was found. Screenshots and exported or shared images often omit it; "
            "absence alone is not evidence that the pixels were manipulated. Exact original GPS, "
            "device details, and capture time cannot generally be reconstructed from pixels alone; "
            "this report leaves missing values blank and reports visible OCR text separately."
        )
        checks.append({"check": "Metadata presence", "status": "not_available"})
    elif metadata.get("has_exif") is True:
        checks.append({"check": "Metadata presence", "status": "ok"})
    else:
        checks.append({"check": "Metadata presence", "status": "not_available"})

    if metadata.get("has_xmp"):
        observations.append(
            "An XMP metadata block was found in the uploaded image container. XMP values are "
            "reported separately from EXIF and are not an authenticated record."
        )
        checks.append({"check": "XMP metadata", "status": "note"})
    else:
        checks.append({"check": "XMP metadata", "status": "not_available"})

    manipulation = manipulation or {}
    for part in metadata.get("xmp_history_changes") or []:
        if part in {"metadata", "content"}:
            observations.append(
                f"The embedded XMP history records a change to {part}. "
                "This edit history is self-reported and can be altered or removed."
            )
            checks.append({"check": f"Recorded {part} change", "status": "note", "source": "XMP History"})
    if manipulation.get("suspected_manipulation", manipulation.get("status") == "review"):
        attribution = (manipulation or {}).get("software_attribution") or {"status": "unknown"}
        if attribution.get("status") == "metadata_reported" and attribution.get("name"):
            observations.append(
                f"Image or metadata checks reported review indicators. Software attribution is "
                f"not authenticated; the embedded {attribution.get('source')} field reports "
                f"'{attribution['name']}'. This does not prove that software made the detected change."
            )
        else:
            observations.append(
                "Image or metadata checks reported review indicators, but no embedded software "
                "field identifies an editor. Software attribution: unknown."
            )

    return {
        "available": metadata.get("available", True),
        "warnings": [],
        "observations": observations,
        "checks": checks,
        "has_warnings": False,
    }
