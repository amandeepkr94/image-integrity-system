import datetime as dt

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.database import Base


class User(Base):
    """
    Investigator / admin account.

    Spec section 5: accounts are *admin-provisioned only* - there is no public
    self-signup route, so nothing in the API creates a User except an admin
    (or the first-run bootstrap in app.security.ensure_bootstrap_admin).
    """

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, index=True, nullable=False)
    full_name = Column(String, nullable=True)
    password_hash = Column(String, nullable=False)
    role = Column(String, nullable=False, default="investigator")  # investigator | admin
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=dt.datetime.utcnow)
    last_login_at = Column(DateTime, nullable=True)

    # image_records has two FKs back to users (owner_id and retained_by_id), so
    # both sides of this relationship must name the column explicitly.
    records = relationship(
        "ImageRecord",
        back_populates="owner",
        foreign_keys="ImageRecord.owner_id",
    )

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class Session(Base):
    """
    Server-side session record. Redis holds these when REDIS_URL is set (fast
    TTL expiry); this table is the zero-setup fallback and also the audit
    trail of which sessions existed.
    """

    __tablename__ = "sessions"

    id = Column(Integer, primary_key=True)
    token = Column(String, unique=True, index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, default=dt.datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    user_agent = Column(String, nullable=True)
    ip_address = Column(String, nullable=True)


class ImageRecord(Base):
    """
    One analyzed image = one case record.

    Stores the full report snapshot plus the hashes that Module 06 compares
    new uploads against, and the report-lifecycle fields from spec section 5
    (expires_at / retained).
    """

    __tablename__ = "image_records"

    id = Column(Integer, primary_key=True, index=True)
    case_number = Column(String, unique=True, index=True, nullable=True)
    original_filename = Column(String, nullable=False)
    stored_filename = Column(String, nullable=False)
    sha256 = Column(String, index=True, nullable=False)
    md5 = Column(String, index=True, nullable=False)
    phash = Column(String, index=True, nullable=False)
    file_size_bytes = Column(Integer, nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    device_model = Column(String, nullable=True)  # feeds the Section 4 lookup
    risk_level = Column(String, nullable=True)
    risk_score = Column(Integer, nullable=True)
    report_json = Column(Text, nullable=True)  # full report snapshot
    created_at = Column(DateTime, default=dt.datetime.utcnow)

    # Report lifecycle (spec section 5): auto-destruct after REPORT_TTL_HOURS
    # unless an admin retains it inside the review window.
    expires_at = Column(DateTime, nullable=True, index=True)
    retained = Column(Boolean, nullable=False, default=False)
    retained_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    retained_at = Column(DateTime, nullable=True)

    owner_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    owner = relationship("User", back_populates="records", foreign_keys=[owner_id])

    # Links the examiner confirmed by hand. Deleted with the case - both by the
    # on-demand delete and by the TTL reaper, which both go through
    # Session.delete() - so nothing outlives the evidence it refers to.
    sources = relationship(
        "CaseSource",
        back_populates="case",
        cascade="all, delete-orphan",
        order_by="CaseSource.added_at",
    )


class CaseSource(Base):
    """A reverse-image match an examiner opened, checked and put in the report.

    Kept in its own table rather than written back into ImageRecord.report_json
    on purpose. report_json is the snapshot of what the *machine* found; a row
    here is a claim a named person made at a known time after looking at the
    page. Folding the second into the first would let a hand-picked link read
    as a provider result, which is exactly the conflation Modules 07/11 spend
    their whole design avoiding.

    The provider's own facts (similarity, dates, who found it) are copied in at
    the moment of adding, so the confirmed list still reads correctly once the
    case's TTL has taken the report with it.
    """

    __tablename__ = "case_sources"
    __table_args__ = (
        # One row per link per case: clicking Add twice is a no-op, not a
        # duplicate entry in the report.
        UniqueConstraint("case_id", "url", name="uq_case_source_url"),
    )

    id = Column(Integer, primary_key=True, index=True)
    case_id = Column(Integer, ForeignKey("image_records.id"), nullable=False, index=True)

    # Which search surface the link came from: full | subject | background, or
    # manual for a URL the examiner found outside this tool.
    region = Column(String, nullable=False, default="manual")
    url = Column(String, nullable=False)
    title = Column(String, nullable=True)
    website = Column(String, nullable=True)
    thumbnail = Column(String, nullable=True)

    # Copied from the match at the time it was added, never re-derived.
    found_by = Column(String, nullable=True)            # comma-joined provider names
    similarity_percent = Column(Integer, nullable=True)
    date_discovered = Column(String, nullable=True)
    date_source = Column(String, nullable=True)

    # The examiner's own reading of the page. Null means "kept for review" -
    # added because it is worth a second look, with no claim attached yet.
    assessment = Column(String, nullable=True)
    note = Column(Text, nullable=True)

    added_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    added_by_username = Column(String, nullable=True)   # denormalised, as in the audit log
    added_at = Column(DateTime, default=dt.datetime.utcnow)
    updated_at = Column(DateTime, nullable=True)

    case = relationship("ImageRecord", back_populates="sources")


class AuditLog(Base):
    """
    Spec section 5/6: every admin action and case-access event is written here
    (actor, action, timestamp, case ID) and is never silently overwritten.
    """

    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True, index=True)
    actor_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    actor_username = Column(String, nullable=True)  # denormalized so log survives user deletion
    action = Column(String, nullable=False, index=True)
    case_id = Column(Integer, nullable=True, index=True)
    detail = Column(Text, nullable=True)
    ip_address = Column(String, nullable=True)
    created_at = Column(DateTime, default=dt.datetime.utcnow, index=True)


class DeviceAccess(Base):
    """One row per machine this deployment has been used from.

    Rolled up from sign-ins and case creations, so the admin panel does not
    have to scan the whole audit log to answer "which devices used this?".
    """

    __tablename__ = "device_access"

    id = Column(Integer, primary_key=True, index=True)
    ip_address = Column(String, index=True, nullable=False)
    user_agent = Column(Text, nullable=True)
    # Parsed from the user agent for display - best-effort labels, not identity.
    browser = Column(String, nullable=True)
    operating_system = Column(String, nullable=True)
    device_type = Column(String, nullable=True)    # Desktop | Mobile | Tablet | Unknown
    hostname = Column(String, nullable=True)       # reverse DNS, when it resolves
    # Denormalized so the row survives the user being deleted.
    usernames = Column(Text, nullable=True)        # comma-separated, most recent last
    first_seen_at = Column(DateTime, default=dt.datetime.utcnow)
    last_seen_at = Column(DateTime, default=dt.datetime.utcnow, index=True)
    login_count = Column(Integer, nullable=False, default=0)
    case_count = Column(Integer, nullable=False, default=0)


class DeviceSpecCache(Base):
    """
    Section 4 step 3/5: the device-specs lookup cache, so the same model string
    is never looked up against the external API twice.
    """

    __tablename__ = "device_spec_cache"

    id = Column(Integer, primary_key=True, index=True)
    device_model = Column(String, unique=True, index=True, nullable=False)  # normalized key
    raw_model = Column(String, nullable=True)  # exactly what EXIF contained
    model_name = Column(String, nullable=True)
    brand = Column(String, nullable=True)
    release_year = Column(String, nullable=True)
    image_url = Column(String, nullable=True)     # upstream URL (may be remote)
    local_image_path = Column(String, nullable=True)  # downloaded copy we serve
    specs_json = Column(Text, nullable=True)          # summary rows from the search hit
    match_confidence = Column(String, nullable=True)  # exact | closest match | none
    source = Column(String, nullable=True)  # mobileapi | none
    fetched_at = Column(DateTime, default=dt.datetime.utcnow)
    # Enrichment (full configuration + gallery) is fetched after the case
    # response, one provider call at a time, because the provider's free plan
    # allows about one request every 12 seconds.
    provider_id = Column(String, nullable=True)
    spec_groups_json = Column(Text, nullable=True)    # {"Display": {"Type": ...}, ...}
    gallery_json = Column(Text, nullable=True)        # [{"url": "/static/devices/..", "caption": ..}]
    enrichment_state = Column(String, nullable=True)  # pending | done | failed | None
    enriched_at = Column(DateTime, nullable=True)
