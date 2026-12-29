import re
from datetime import date, datetime, timezone
from typing import Annotated, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

HazardType = Literal["FLOOD", "FIRE", "STRUCTURAL_FAILURE", "THEFT", "ELECTRICAL", "OTHER"]
SeverityLevel = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
OperationalImpact = Literal["FULL_OPERATION", "PARTIAL_SHUTDOWN", "FULL_SHUTDOWN"]
IncidentStatus = Literal["NEW", "UNDER_INVESTIGATION", "CLAIM_FILED", "CLOSED"]
ClaimStatus = Literal["DRAFT", "SUBMITTED", "IN_ADJUSTMENT", "APPROVED", "REJECTED", "SETTLED"]
AssetType = Literal["LOGISTICS_CENTER", "OFFICE_BUILDING", "RETAIL", "INFRASTRUCTURE"]
MitigationStatus = Literal["OPEN", "IN_PROGRESS", "COMPLETED", "OVERDUE"]
PolicyStatus = Literal["ACTIVE", "EXPIRED", "PENDING_RENEWAL"]
PaymentType = Literal["ADVANCE", "FINAL_SETTLEMENT"]
UserRole = Literal["RISK_MANAGER", "CFO", "PROPERTY_MANAGER", "FIELD_WORKER", "ADMIN", "RISK_OFFICER", "ADJUSTER"]

# Text inputs below carry max_length matching their NVARCHAR(n) column, so an
# over-long value is a clean 422 instead of a SQL Server truncation error (500).
# The EncryptedString(255) columns (services/encryption.py) are tighter: the Fernet
# token for n UTF-8 bytes of plaintext only fits in 255 chars up to n = 127 bytes —
# about 60 Hebrew characters — so those are capped by encoded size, not char count.
ENCRYPTED_COLUMN_MAX_BYTES = 127


def _fits_encrypted_column(value: str | None) -> str | None:
    if value is not None and len(value.encode("utf-8")) > ENCRYPTED_COLUMN_MAX_BYTES:
        raise ValueError("הטקסט ארוך מדי (עד כ-60 תווים בעברית)")
    return value


EncryptedColumnText = Annotated[str | None, AfterValidator(_fits_encrypted_column)]


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("שדה חובה — לא ניתן להשאיר ריק")
    return value


# For the text that names or describes a record (a title, a name, an incident's
# description): "" or "   " passes a plain `str` and gets stored as a blank row.
# The forms already require .trim(); this is the same rule for direct API calls.
# The value is stored as sent, not stripped.
NonBlankStr = Annotated[str, AfterValidator(_not_blank)]

# Contact details that something is later sent to (a login, a notification). Only
# the shape is checked: one "@", a dot in the domain, no spaces.
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
# Digits with the usual separators and an optional leading "+", 7-15 digits (E.164).
_PHONE_RE = re.compile(r"\+?[\d\s()-]+")


def _valid_email(value: str) -> str:
    if not _EMAIL_RE.fullmatch(value):
        raise ValueError("כתובת אימייל לא תקינה")
    return value


def _valid_email_or_empty(value: str) -> str:
    return value if value == "" else _valid_email(value)


def _valid_phone_or_empty(value: str) -> str:
    if value == "":
        return value
    digits = sum(c.isdigit() for c in value)
    if not _PHONE_RE.fullmatch(value) or not 7 <= digits <= 15:
        raise ValueError("מספר טלפון לא תקין")
    return value


def _valid_new_password(value: str) -> str:
    """"" means "no password" on create (SSO-only) and "keep it" on update, like None."""
    if value != "" and (len(value) < 8 or not value.strip()):
        raise ValueError("הסיסמה חייבת להכיל לפחות 8 תווים")
    return value


EmailAddress = Annotated[str, AfterValidator(_valid_email)]
NewPassword = Annotated[str, AfterValidator(_valid_new_password)]

# Same idea for numbers. Money columns are DECIMAL(18,2), so 16 digits before the
# point: from 1e16 up SQL Server raises an arithmetic overflow (a 500). The bound
# also rejects inf/NaN, which Python's JSON parser accepts. SignedMoney is for the
# financial-statement lines that can legitimately be negative (a net loss).
MONEY_MAX = 1e16
Money = Annotated[float, Field(ge=0, lt=MONEY_MAX)]
SignedMoney = Annotated[float, Field(gt=-MONEY_MAX, lt=MONEY_MAX)]
Latitude = Annotated[float, Field(ge=-90, le=90)]
Longitude = Annotated[float, Field(ge=-180, le=180)]


class PartialUpdate(BaseModel):
    """Base for the partial-update bodies (PATCH, and the PUTs used the same way):
    leave a field out to keep its value. Every field is typed `X | None` so it can be
    left out, which also let an explicit null through to the router's setattr loop,
    and from there into a NOT NULL column: an IntegrityError, i.e. a 500 (or, for
    users, a misleading "Email already exists"). So null is a 422 except for the
    fields a subclass lists in NULLABLE: nullable columns, where null means "clear".
    Validators don't run on left-out fields, so only an explicit null is checked."""
    NULLABLE: ClassVar[frozenset[str]] = frozenset()

    @field_validator("*")
    @classmethod
    def _null_only_where_the_column_allows_it(cls, value, info: ValidationInfo):
        if value is None and info.field_name not in cls.NULLABLE:
            raise ValueError("שדה זה אינו יכול להיות ריק (null) — כדי להשאיר את הערך הקיים יש להשמיט אותו")
        return value


# --- Users ---
# UserOut: read-only lookup (name + role) for UI pickers such as mitigation-task
# executor assignment. Deliberately excludes email/created_at/is_active — GET
# /api/users is open to any caller, so it stays minimal. Full user administration
# (create/edit/disable, see UserAdminOut + UserCreate/UserUpdate below) is ADMIN-only,
# TODO_SPEC.md §2 "ניהול משתמשים (users.py)".
class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    user_id: int
    full_name: str
    role: str


class UserAdminOut(BaseModel):
    """Fuller shape returned by the ADMIN-only write endpoints — includes the fields
    UserOut deliberately omits from the open GET /api/users lookup."""
    model_config = ConfigDict(from_attributes=True)
    user_id: int
    full_name: str
    email: str
    role: UserRole
    is_active: bool
    created_at: datetime


class UserMeOut(UserOut):
    """TODO_SPEC.md "משימה 14" — UserOut plus `signature`, used only for endpoints that
    return the *caller's own* record (`GET /api/auth/me`, `POST /api/auth/login`'s
    `TokenPair.user`, and `PATCH /api/users/{id}/signature`'s response) — never for the
    open `GET /api/users` picker or anywhere a user's data is rendered to *other* users
    (e.g. EmailOut's sender/recipient fields, which stay UserOut). Signature text is
    self-authored and destined for outgoing mail, but it's still per-user free text with
    no reason to be broadcast to every unauthenticated caller of the open list, so it's
    kept off the shared UserOut base rather than added there.

    TODO_SPEC.md "משימה 18" step 2 also piggybacks the out-of-office fields onto this
    same "caller's own record" shape (also returned by `PUT /api/users/auto-responder`)
    for the same reason `signature` lives here rather than on `UserOut`: self-authored,
    self-only settings with no reason to be broadcast to every caller of the open
    `GET /api/users` picker."""
    signature: str | None = None
    auto_reply_enabled: bool = False
    auto_reply_start: date | None = None
    auto_reply_end: date | None = None
    auto_reply_body: str | None = None


class UserSignatureUpdate(BaseModel):
    signature: str | None = None


class UserAutoResponderUpdate(BaseModel):
    """Body for `PUT /api/users/auto-responder` (TODO_SPEC.md "משימה 18" step 2) —
    always acts on the current authenticated user (no `user_id` in the path/body at
    all, see routers/users.py's endpoint docstring), so there is nothing here to
    validate as "yours" vs. "someone else's". All four fields are required (not a
    partial update like `UserUpdate`) — this is a small, single-purpose settings form
    saved as one unit by the frontend, not a field-by-field PATCH."""
    auto_reply_enabled: bool
    auto_reply_start: date | None = None
    auto_reply_end: date | None = None
    auto_reply_body: str | None = None


class UserCreate(BaseModel):
    full_name: NonBlankStr = Field(max_length=100)  # Users.full_name NVARCHAR(100)
    email: EmailAddress = Field(max_length=200)  # Users.email NVARCHAR(200)
    role: UserRole
    # None/"" = no local password (SSO-only), same as seed.py's convention
    password: NewPassword | None = Field(default=None, max_length=128)


class RolePermissionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    role_permission_id: int
    role: UserRole
    permission_key: str
    description: str | None = None


class RolePermissionCreate(BaseModel):
    role: UserRole
    permission_key: NonBlankStr = Field(max_length=100)  # Role_Permissions.permission_key NVARCHAR(100)
    description: str | None = Field(default=None, max_length=200)


class RolePermissionUpdate(BaseModel):
    """description only — role and permission_key together identify the row
    (UQ_RolePermissions_RoleKey); changing either is really "delete this row, create a
    different one", not an edit, so they're left out of the update shape."""
    description: str | None = Field(default=None, max_length=200)


class UserUpdate(PartialUpdate):
    """Partial update — also how role changes and disabling happen (is_active=False),
    rather than separate dedicated endpoints, same convention as ClaimUpdate covering
    claim_status changes. A null password means "keep the current one"."""
    NULLABLE = frozenset({"password"})
    full_name: NonBlankStr | None = Field(default=None, max_length=100)
    email: EmailAddress | None = Field(default=None, max_length=200)
    role: UserRole | None = None
    password: NewPassword | None = Field(default=None, max_length=128)
    is_active: bool | None = None


# --- Auth ---
class LoginRequest(BaseModel):
    # Users.email is NVARCHAR(200); a much longer value was bound as ntext and the
    # lookup failed in SQL Server (a 500) instead of a plain "wrong credentials".
    email: str = Field(max_length=200)
    password: str


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    # UserMeOut (not the plain UserOut every other schema in this file uses for a user
    # reference): this `user` is always the caller's own record, so including
    # `signature` here means the frontend's AuthContext already has it after login
    # without a follow-up /auth/me round-trip (see UserMeOut's docstring).
    user: UserMeOut


class RefreshRequest(BaseModel):
    refresh_token: str


class AccessToken(BaseModel):
    access_token: str
    token_type: str = "bearer"


# --- Properties ---
class RiskProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    profile_id: int
    survey_date: date
    flood_risk_score: int
    fire_risk_score: int
    earthquake_risk_score: int
    mfl_amount: float
    has_sprinklers: bool
    notes: str | None = None
    near_hazmat_site: bool = False


class RiskProfileCreate(BaseModel):
    """Payload for POST /api/properties/{property_id}/risk-profile — creating the
    first (and only, see AssetRiskProfile's 1:1 relationship to Property) survey for
    a property. Score bounds (1-5) mirror schema.sql's CHECK constraints, surfaced
    here as a 422 instead of a raw DB error."""
    survey_date: date
    flood_risk_score: int = Field(ge=1, le=5)
    fire_risk_score: int = Field(ge=1, le=5)
    earthquake_risk_score: int = Field(ge=1, le=5)
    mfl_amount: Money
    has_sprinklers: bool
    notes: str | None = None
    near_hazmat_site: bool = False


class RiskProfileUpdate(PartialUpdate):
    """Payload for PUT /api/properties/{property_id}/risk-profile — partial update
    (re-survey) of the existing profile."""
    NULLABLE = frozenset({"notes"})
    survey_date: date | None = None
    flood_risk_score: int | None = Field(default=None, ge=1, le=5)
    fire_risk_score: int | None = Field(default=None, ge=1, le=5)
    earthquake_risk_score: int | None = Field(default=None, ge=1, le=5)
    mfl_amount: Money | None = None
    has_sprinklers: bool | None = None
    notes: str | None = None
    near_hazmat_site: bool | None = None


class PropertyActivePolicyOut(BaseModel):
    policy_id: int
    policy_number: str
    insurer_name: str
    total_limit: float
    per_event_limit: float | None = None
    specific_deductible: float | None = None


class PropertyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    property_id: int
    property_code: str
    name: str
    address: str
    region: str
    latitude: float
    longitude: float
    asset_type: AssetType
    replacement_value: float
    book_value: float
    is_active: bool
    risk_profile: RiskProfileOut | None = None
    manager_name: str | None = None
    active_policy: PropertyActivePolicyOut | None = None


class PropertyCreate(BaseModel):
    """Payload for POST /api/properties. Mirrors Property's non-generated columns —
    property_id/created_at/updated_at are server-assigned, is_active defaults to True
    (a property is created active; use DELETE to deactivate)."""
    property_code: NonBlankStr = Field(max_length=30)  # matches Properties.property_code NVARCHAR(30)
    name: NonBlankStr = Field(max_length=200)  # Properties.name NVARCHAR(200)
    address: NonBlankStr = Field(max_length=300)  # Properties.address NVARCHAR(300)
    region: NonBlankStr = Field(max_length=50)  # Properties.region NVARCHAR(50)
    region_id: int | None = None
    latitude: Latitude
    longitude: Longitude
    asset_type: AssetType
    replacement_value: Money
    book_value: Money
    primary_manager_id: int | None = None


class PropertyUpdate(PartialUpdate):
    """Payload for PUT /api/properties/{id}. All fields optional (partial update,
    same convention as MitigationTaskUpdate/PolicyUpdate) despite PUT's usual
    full-replace connotation — chosen to match how the other write routers in this
    codebase already use PUT/PATCH interchangeably for partial updates."""
    NULLABLE = frozenset({"region_id", "primary_manager_id"})
    property_code: NonBlankStr | None = Field(default=None, max_length=30)
    name: NonBlankStr | None = Field(default=None, max_length=200)
    address: NonBlankStr | None = Field(default=None, max_length=300)
    region: NonBlankStr | None = Field(default=None, max_length=50)
    region_id: int | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    asset_type: AssetType | None = None
    replacement_value: Money | None = None
    book_value: Money | None = None
    primary_manager_id: int | None = None
    is_active: bool | None = None


class PropertyMapPoint(BaseModel):
    property_id: int
    name: str
    latitude: float
    longitude: float
    asset_type: AssetType
    replacement_value: float
    status_color: Literal["green", "yellow", "red"]
    open_incidents: int


# --- Incidents ---
def _reject_future_timestamp(v: datetime | None) -> datetime | None:
    """Shared by IncidentCreate/IncidentUpdate — an incident cannot be reported as
    happening in the future (relative to server time in UTC).

    Also normalizes to the naive-UTC storage convention (models.py `_utcnow`): the
    frontend sends `toISOString()` ("...Z"), and an aware value would otherwise be
    stored by its wall-clock digits alone on SQL Server's offset-less DATETIME2."""
    if v is None:
        return v
    now_utc = datetime.now(timezone.utc)
    compare_v = v if v.tzinfo is not None else v.replace(tzinfo=timezone.utc)
    if compare_v > now_utc:
        raise ValueError("מועד האירוע לא יכול להיות בעתיד")
    return compare_v.astimezone(timezone.utc).replace(tzinfo=None)


class IncidentCreate(BaseModel):
    # No reported_by_user_id: the reporter is always the authenticated caller (an
    # unknown key in the body is ignored, like any extra field).
    property_id: int
    incident_timestamp: datetime
    hazard_type: HazardType
    severity_level: SeverityLevel
    operational_impact: OperationalImpact
    initial_estimated_loss: Money
    description: NonBlankStr
    ai_classified: bool = False
    ai_confidence: float | None = Field(default=None, ge=0, le=1)  # DECIMAL(4,3), a 0..1 share
    is_draft: bool = False
    business_interruption_requested: bool = False
    area_or_building: str | None = Field(default=None, max_length=150)  # Incidents NVARCHAR(150)
    reported_coordinates: str | None = Field(default=None, max_length=50)  # "lat,lng", NVARCHAR(50)

    @field_validator("incident_timestamp")
    @classmethod
    def _validate_incident_timestamp(cls, v: datetime) -> datetime:
        return _reject_future_timestamp(v)


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    incident_id: int
    incident_code: str
    property_id: int
    incident_timestamp: datetime
    hazard_type: HazardType
    severity_level: SeverityLevel
    operational_impact: OperationalImpact
    initial_estimated_loss: float
    description: str
    status: IncidentStatus
    ai_classified: bool
    ai_confidence: float | None = None
    is_draft: bool
    business_interruption_requested: bool
    area_or_building: str | None = None
    reported_coordinates: str | None = None
    resolved_address: str | None = None


class IncidentUpdate(PartialUpdate):
    """Edits a draft's content before submission — see PATCH /{incident_id}.
    Only usable while the incident is still a draft (is_draft=True)."""
    NULLABLE = frozenset({"area_or_building", "reported_coordinates"})
    property_id: int | None = None
    incident_timestamp: datetime | None = None
    hazard_type: HazardType | None = None
    severity_level: SeverityLevel | None = None
    operational_impact: OperationalImpact | None = None
    initial_estimated_loss: Money | None = None
    description: NonBlankStr | None = None
    business_interruption_requested: bool | None = None
    area_or_building: str | None = Field(default=None, max_length=150)
    reported_coordinates: str | None = Field(default=None, max_length=50)

    @field_validator("incident_timestamp")
    @classmethod
    def _validate_incident_timestamp(cls, v: datetime | None) -> datetime | None:
        return _reject_future_timestamp(v)


class IncidentStatusUpdate(BaseModel):
    status: IncidentStatus


# --- Claims ---
class ClaimOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    claim_id: int
    claim_number: str
    incident_id: int
    policy_id: int
    claimed_amount: float
    deductible_applied: float
    approved_amount: float
    claim_status: ClaimStatus
    adjuster_name: str | None = None
    expected_payment_date: date | None = None


class ClaimCreate(BaseModel):
    incident_id: int
    policy_id: int
    claimed_amount: Annotated[float, Field(gt=0, lt=MONEY_MAX)]  # a zero claim claims nothing
    deductible_applied: Money = 0
    adjuster_name: EncryptedColumnText = None
    expected_payment_date: date | None = None

    @model_validator(mode="after")
    def _deductible_within_claim(self):
        if self.deductible_applied > self.claimed_amount:
            raise ValueError("ההשתתפות העצמית לא יכולה לעלות על הסכום הנתבע")
        return self


class ClaimUpdate(PartialUpdate):
    NULLABLE = frozenset({"adjuster_name", "expected_payment_date"})
    claim_status: ClaimStatus | None = None
    approved_amount: Money | None = None
    adjuster_name: EncryptedColumnText = None
    expected_payment_date: date | None = None


class ClaimPaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    payment_id: int
    claim_id: int
    payment_date: date
    amount: float
    reference_number: str | None = None
    payment_type: PaymentType


class ClaimPaymentCreate(BaseModel):
    payment_date: date
    amount: float = Field(lt=MONEY_MAX)  # zero/negative gets the router's own 400
    reference_number: EncryptedColumnText = None
    payment_type: PaymentType


class ClaimReserveOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    reserve_id: int
    claim_id: int
    reserve_amount: float
    expected_payment_date: date | None = None
    updated_at: datetime


class ClaimReserveCreate(BaseModel):
    reserve_amount: Money
    expected_payment_date: date | None = None


class ClaimReserveUpdate(PartialUpdate):
    NULLABLE = frozenset({"expected_payment_date"})
    reserve_amount: Money | None = None
    expected_payment_date: date | None = None


class ClaimTrackingRow(BaseModel):
    claim_id: int
    claim_number: str
    property_name: str
    incident_date: datetime
    hazard_type: HazardType
    claimed_amount: float
    deductible_applied: float
    approved_amount: float
    claim_status: ClaimStatus
    expected_payment_date: date | None = None
    paid_amount: float = 0


# --- Policies ---
class PolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    policy_id: int
    policy_number: str
    insurer_name: str
    start_date: date
    end_date: date
    total_limit: float
    deductible_default: float
    annual_premium: float
    status: PolicyStatus
    per_event_limit: float | None = None
    bi_waiting_period_hours: int | None = None
    exclusions: str | None = None


class PolicyCreate(BaseModel):
    policy_number: NonBlankStr = Field(max_length=50)  # Insurance_Policies.policy_number NVARCHAR(50)
    insurer_name: NonBlankStr = Field(max_length=150)  # Insurance_Policies.insurer_name NVARCHAR(150)
    start_date: date
    end_date: date
    total_limit: Money
    deductible_default: Money
    annual_premium: Money
    status: PolicyStatus = "ACTIVE"
    per_event_limit: Money | None = None
    bi_waiting_period_hours: int | None = Field(default=None, ge=0, le=32767)  # SMALLINT
    exclusions: str | None = None


class PolicyUpdate(PartialUpdate):
    NULLABLE = frozenset({"per_event_limit", "bi_waiting_period_hours", "exclusions"})
    insurer_name: NonBlankStr | None = Field(default=None, max_length=150)
    start_date: date | None = None
    end_date: date | None = None
    total_limit: Money | None = None
    deductible_default: Money | None = None
    annual_premium: Money | None = None
    status: PolicyStatus | None = None
    per_event_limit: Money | None = None
    bi_waiting_period_hours: int | None = Field(default=None, ge=0, le=32767)  # SMALLINT
    exclusions: str | None = None


class PolicyAssetOut(BaseModel):
    policy_id: int
    property_id: int
    property_name: str
    specific_deductible: float | None = None


class PolicyAssetCreate(BaseModel):
    property_id: int
    specific_deductible: Money | None = None


# --- Incident Media ---
class IncidentMediaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    media_id: int
    incident_id: int
    file_path: str  # storage_key within media_storage — see services/storage.py
    file_type: str
    captured_at: datetime
    gps_latitude: float | None = None
    gps_longitude: float | None = None


DocumentEntityType = Literal["INCIDENT", "CLAIM", "PROPERTY", "POLICY"]
# The types the upload screens offer (frontend format.ts DOCUMENT_TYPE_LABELS); any
# other value had no label to show.
DocumentType = Literal["POLICY_DOCUMENT", "ADJUSTER_REPORT", "CORRESPONDENCE", "PHOTO", "SURVEY_REPORT"]


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    document_id: int
    entity_type: DocumentEntityType
    entity_id: int
    s3_url: str  # storage_key within media_storage — see services/storage.py (mirrors IncidentMediaOut.file_path)
    doc_type: str
    uploaded_by: int | None = None
    uploaded_at: datetime


class ClaimWithPaymentsOut(ClaimOut):
    payments: list[ClaimPaymentOut] = []


class IncidentDrillDown(BaseModel):
    """Unified incident file: everything linked to one incident in a single call —
    the incident itself, its media, its claim(s) each with their payments, and any
    documents attached directly to it (Documents.entity_type == "INCIDENT")."""
    incident: IncidentOut
    media: list[IncidentMediaOut]
    claims: list[ClaimWithPaymentsOut]
    documents: list[DocumentOut]


class SignedUrlOut(BaseModel):
    url: str  # illustrative S3-style reference (see services/storage.py) — not fetchable
    download_url: str  # actually fetchable: GET /api/media/download?key=...&expires=...&token=...
    storage_key: str
    expires_at: int


# --- Mitigation ---
class MitigationTaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    task_id: int
    property_id: int
    title: str
    cost_estimate: float
    expected_annual_savings: float
    due_date: date
    status: MitigationStatus
    assigned_to_user_id: int | None = None
    roi_percent: float | None = None


class MitigationTaskCreate(BaseModel):
    property_id: int
    title: NonBlankStr = Field(max_length=200)  # Mitigation_Tasks.title NVARCHAR(200)
    cost_estimate: Money
    expected_annual_savings: Money = 0
    due_date: date
    assigned_to_user_id: int | None = None


class MitigationTaskUpdate(PartialUpdate):
    NULLABLE = frozenset({"assigned_to_user_id"})
    title: NonBlankStr | None = Field(default=None, max_length=200)
    cost_estimate: Money | None = None
    expected_annual_savings: Money | None = None
    due_date: date | None = None
    status: MitigationStatus | None = None
    assigned_to_user_id: int | None = None


class MitigationRoiBreakdown(BaseModel):
    task_id: int
    property_id: int
    title: str
    status: MitigationStatus
    cost_estimate: float
    expected_annual_savings_total: float
    expected_premium_savings: float
    expected_loss_savings: float
    has_active_policy: bool
    roi_percent: float | None = None
    payback_years: float | None = None


# --- Analytics ---
class KpiSummary(BaseModel):
    tiv: float                  # Total Insured Value
    mfl: float                  # Maximum Foreseeable Loss (max geographic cluster exposure)
    open_claims_count: int
    open_claims_amount: float
    approved_pending_amount: float
    loss_ratio: float           # claims YTD / premiums YTD
    total_annual_premium: float


class RiskMatrixCell(BaseModel):
    probability_band: Literal["low", "medium", "high"]
    severity_band: Literal["low", "medium", "high"]
    count: int
    property_ids: list[int]


class HazardDistributionItem(BaseModel):
    hazard_type: HazardType
    count: int
    percent: float


class LossRatioTrendPoint(BaseModel):
    year: int
    loss_ratio: float
    total_claimed: float
    total_annual_premium: float


class CashflowMonthPoint(BaseModel):
    month: str  # "YYYY-MM"
    expected_receipts: float
    open_reserves: float


class CashflowSummary(BaseModel):
    total_open_reserves: float
    total_expected_receipts: float
    unscheduled_reserves: float
    monthly: list[CashflowMonthPoint]


class RegionExposure(BaseModel):
    region_id: int | None = None
    region_name: str
    tiv: float
    mfl: float
    total_claimed: float


class GeographicExposureCluster(BaseModel):
    property_ids: list[int]
    property_names: list[str]
    property_count: int
    center_lat: float
    center_lon: float
    radius_km: float
    cluster_mfl_total: float
    cluster_tiv_total: float


class HistogramBucket(BaseModel):
    bucket_min: float
    bucket_max: float
    count: int


class PortfolioSimulationResult(BaseModel):
    iterations: int
    horizon_years: int
    properties_simulated: int
    expected_annual_loss: float
    worst_case_simulated_loss: float
    var_95: float
    var_99: float
    distribution: list[HistogramBucket]


class PropertySimulationResult(BaseModel):
    property_id: int
    iterations: int
    horizon_years: int
    annual_event_probability: float
    mfl_amount: float
    expected_annual_loss: float
    worst_case_simulated_loss: float
    var_95: float
    var_99: float
    distribution: list[HistogramBucket]


class RetentionRecommendation(BaseModel):
    policy_id: int
    property_id: int
    estimated_loss: float
    deductible: float
    claim_recoverable_amount: float
    claim_out_of_pocket: float
    expected_premium_surcharge: float
    claim_total_cost: float
    absorb_total_cost: float
    recommendation: str
    estimated_savings: float
    incident_id: int | None = None


class AlertOut(BaseModel):
    alert_type: Literal["geographic_exposure", "incident_concentration", "critical_incident"]
    severity: Literal["warning", "critical"]
    title: str
    message: str
    property_ids: list[int]
    value: float
    threshold: float


class NotificationOut(BaseModel):
    recipient_role: str
    recipient_name: str
    channel: Literal["EMAIL", "SMS", "PUSH"]
    contact: str
    alert_type: Literal["geographic_exposure", "incident_concentration", "critical_incident"]
    severity: Literal["warning", "critical"]
    title: str
    message: str
    property_ids: list[int]
    value: float
    threshold: float
    # Where it can go: a real internal mailbox, a simulated SMS/PUSH, or nobody.
    delivery: Literal["inbox", "simulated", "unreachable"]
    # When this alert last went to this target (naive UTC); None if not in the last 24h.
    last_sent_at: datetime | None = None
    # None in a preview; after dispatch: delivered / simulated / undeliverable / failed.
    status: str | None = None


NotificationChannel = Literal["EMAIL", "SMS", "PUSH"]
NotificationSeverity = Literal["warning", "critical"]


class NotificationRecipientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    recipient_id: int
    role: str
    display_name: str
    email: str
    phone: str
    channels: list[NotificationChannel]
    min_severity: NotificationSeverity
    is_active: bool


class NotificationRecipientCreate(BaseModel):
    # Notification_Recipients: role(30), display_name(100), email(200), phone(30).
    # email/phone may each be "" (the dialog asks for at least one of them).
    role: UserRole
    display_name: NonBlankStr = Field(max_length=100)
    email: Annotated[str, AfterValidator(_valid_email_or_empty)] = Field(max_length=200)
    phone: Annotated[str, AfterValidator(_valid_phone_or_empty)] = Field(max_length=30)
    channels: list[NotificationChannel] = Field(max_length=3)  # stored comma-joined in NVARCHAR(30)
    min_severity: NotificationSeverity = "warning"
    is_active: bool = True


class NotificationRecipientUpdate(PartialUpdate):
    role: UserRole | None = None
    display_name: NonBlankStr | None = Field(default=None, max_length=100)
    email: Annotated[str, AfterValidator(_valid_email_or_empty)] | None = Field(default=None, max_length=200)
    phone: Annotated[str, AfterValidator(_valid_phone_or_empty)] | None = Field(default=None, max_length=30)
    channels: list[NotificationChannel] | None = Field(default=None, max_length=3)
    min_severity: NotificationSeverity | None = None
    is_active: bool | None = None


class NotificationLogOut(BaseModel):
    """One row of the Notification_Log audit trail — a notification that was
    actually dispatched (`status` as in NotificationOut), as opposed to NotificationOut which
    also covers not-yet-sent preview routing. See TODO_SPEC.md §1."""
    log_id: int
    alert_type: Literal["geographic_exposure", "incident_concentration", "critical_incident"]
    severity: NotificationSeverity
    recipient_role: str
    recipient_name: str
    channel: NotificationChannel
    contact: str
    title: str
    message: str
    property_ids: list[int]
    value: float
    threshold: float
    status: str
    sent_at: datetime


class ErpBookValueOut(BaseModel):
    property_id: int
    property_code: str
    name: str
    book_value: float
    replacement_value: float
    as_of: str
    source_system: str
    status: str


class ErpClaimReceiptPostingOut(BaseModel):
    payment_id: int
    claim_id: int
    claim_number: str
    property_code: str
    payment_date: str
    amount: float
    payment_type: str
    debit_account: str
    credit_account: str
    memo: str
    status: str
    posted_at: str | None = None


class GisRiskLayerOut(BaseModel):
    property_id: int
    property_code: str
    name: str
    latitude: float
    longitude: float
    flood_zone: str
    flood_zone_description: str
    climate_risk_index: int
    internal_flood_risk_score: int | None = None
    mismatch_with_internal_survey: bool
    source_system: str
    as_of: str
    status: str


class WeatherAlertOut(BaseModel):
    property_id: int
    property_code: str
    name: str
    latitude: float
    longitude: float
    alert_type: str
    severity: str
    as_of: str
    issued_at: str
    source_system: str
    status: str


class EconomicIndexSeriesOut(BaseModel):
    as_of: str
    base_date: str
    construction_cost_index: float
    cpi_index: float
    source_system: str


class ReplacementValueUpdateOut(BaseModel):
    property_id: int
    property_code: str
    name: str
    current_replacement_value: float
    suggested_replacement_value: float
    drift_percent: float
    baseline_date: str
    as_of: str
    recommended_for_revaluation: bool
    source_system: str


# --- Real external connectors (TODO_SPEC.md §12) ---
class BoiSeriesOut(BaseModel):
    series: str
    value: float | None = None
    unit: str
    status: str
    source_system: str


class BoiMarketDataOut(BaseModel):
    as_of: str
    series: list[BoiSeriesOut]
    source_system: str


class HomeFrontAlertOut(BaseModel):
    category: str
    title: str
    areas: list[str]


class HomeFrontAffectedPropertyOut(BaseModel):
    property_id: int
    property_code: str
    name: str
    region: str
    matched_area: str


class HomeFrontAlertsOut(BaseModel):
    status: str
    alerts: list[HomeFrontAlertOut]
    source_system: str
    affected_properties: list[HomeFrontAffectedPropertyOut] = []


class SeismologyEventOut(BaseModel):
    event_time: str
    latitude: float
    longitude: float
    depth_km: float
    magnitude: float
    region: str


class SeismologyBulletinOut(BaseModel):
    status: str
    events: list[SeismologyEventOut]
    source_system: str


class NearestPropertyToEpicenterOut(BaseModel):
    property_id: int
    property_code: str
    name: str
    distance_km: float
    felt_locally: bool


class HazmatSiteOut(BaseModel):
    name: str
    latitude: float
    longitude: float
    address: str | None = None


class HazmatSitesOut(BaseModel):
    status: str
    sites: list[HazmatSiteOut]
    source_system: str


class PropertyHazmatProximityOut(BaseModel):
    property_id: int
    property_code: str
    name: str
    within_hazard_radius: bool
    distance_km: float | None = None
    nearest_site: HazmatSiteOut | None = None


class ReverseGeocodeOut(BaseModel):
    status: str
    address: str | None = None
    source_system: str


class ComplianceControlOut(BaseModel):
    task_id: int
    title: str
    status: str
    due_date: str
    owner_name: str | None = None
    cost_estimate: float
    roi_percent: float | None = None


class ComplianceRiskEntryOut(BaseModel):
    property_id: int
    property_code: str
    name: str
    region: str
    risk_owner_name: str | None = None
    has_risk_assessment: bool
    last_reviewed: str | None = None
    flood_risk_score: int | None = None
    fire_risk_score: int | None = None
    earthquake_risk_score: int | None = None
    risk_score: float | None = None
    risk_level: Literal["לא הוערך", "נמוך", "בינוני", "גבוה", "קריטי"]
    mfl_amount: float | None = None
    controls: list[ComplianceControlOut]
    open_controls_count: int
    overdue_controls_count: int
    completed_controls_count: int


class ComplianceFrameworkSectionOut(BaseModel):
    standard: str
    clause: str
    title: str
    description: str
    status: Literal["מיושם", "מיושם חלקית", "לא מיושם"]
    metric_label: str
    metric_value: str


class ComplianceReportSummaryOut(BaseModel):
    total_properties: int
    properties_with_risk_assessment: int
    risk_assessment_coverage_percent: float
    avg_risk_score: float | None = None
    high_or_critical_risk_count: int
    properties_without_owner_count: int
    total_controls: int
    open_controls_count: int
    overdue_controls_count: int
    completed_controls_count: int
    control_completion_percent: float


class ComplianceReportOut(BaseModel):
    generated_at: str
    standard: str
    summary: ComplianceReportSummaryOut
    framework_sections: list[ComplianceFrameworkSectionOut]
    entries: list[ComplianceRiskEntryOut]


class FinancialStatementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    statement_id: int
    year: int
    total_assets: float
    revenue: float
    net_income: float
    insurance_expense: float
    total_liabilities: float | None = None
    total_equity: float | None = None
    gross_profit: float | None = None
    operating_profit: float | None = None


class FinancialStatementCreate(BaseModel):
    """Payload for POST /api/financials/statements — entering a multi-year financial
    statement. total_liabilities/total_equity/gross_profit/operating_profit are
    optional (nullable on the model, see models.FinancialStatement) so a statement can
    be entered from a simpler income-statement-only source and completed later."""
    year: int = Field(ge=1900, le=2100)
    total_assets: Money
    revenue: Money
    net_income: SignedMoney
    insurance_expense: Money
    total_liabilities: Money | None = None
    total_equity: SignedMoney | None = None
    gross_profit: SignedMoney | None = None
    operating_profit: SignedMoney | None = None


class MultiYearTrendOut(BaseModel):
    year: int
    revenue: float
    net_income: float
    total_assets: float
    insurance_expense: float
    total_liabilities: float | None = None
    total_equity: float | None = None
    gross_profit: float | None = None
    operating_profit: float | None = None
    claim_losses_paid: float
    premium_paid: float
    insurance_expense_to_revenue: float | None = None
    net_income_margin: float | None = None
    gross_margin: float | None = None
    operating_margin: float | None = None
    equity_ratio: float | None = None
    losses_to_asset_value: float | None = None
    loss_ratio: float | None = None
    revenue_growth_pct: float | None = None
    losses_growth_pct: float | None = None


class TrendSummaryOut(BaseModel):
    years_covered: list[int]
    revenue_cagr_pct: float | None = None
    claim_losses_cagr_pct: float | None = None
    avg_insurance_expense_to_revenue: float | None = None
    avg_loss_ratio: float | None = None
    cost_of_risk_outpacing_revenue: bool


class CapitalAdequacyOut(BaseModel):
    eligible_own_funds: float | None = None
    solvency_capital_requirement: float
    solvency_ratio_percent: float | None = None
    status: str
    scr_confidence_level: str
    scr_simulation_iterations: int


class ConcentrationDisclosureOut(BaseModel):
    total_insured_value: float
    maximum_foreseeable_loss: float
    concentration_percent: float | None = None


class RegulatoryReportOut(BaseModel):
    generated_at: str
    reporting_year: int | None = None
    capital_adequacy: CapitalAdequacyOut
    concentration_disclosure: ConcentrationDisclosureOut
    multi_year_trends: list[MultiYearTrendOut]
    trend_summary: TrendSummaryOut | None = None


class AuditLogEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    log_id: int
    user_id: int | None = None
    user_name: str | None = None
    entity_type: str
    entity_id: int
    action: str
    old_value: str | None = None
    new_value: str | None = None
    timestamp: datetime
    ip_address: str | None = None


class AuditLogPageOut(BaseModel):
    total: int
    limit: int
    offset: int
    entries: list[AuditLogEntryOut]


# ---------------------------------------------------------------------------
# AI Agents — Sessions & Action Log (TODO_SPEC.md §1)
# ---------------------------------------------------------------------------

class AgentSessionCreate(BaseModel):
    """Body for opening (or resuming) an agent session. `session_id` is a
    client-minted UUID string — omit it to let the server mint one."""
    session_id: str | None = Field(default=None, max_length=64)
    user_id: int | None = None
    context_data: dict | list | str | None = None


class AgentSessionUpdate(BaseModel):
    context_data: dict | list | str | None = None


class AgentSessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    session_id: str
    user_id: int | None = None
    context_data: dict | list | str | None = None
    created_at: datetime
    updated_at: datetime


AgentActionStatus = Literal["proposed", "confirmed", "rejected", "executed"]


class AgentActionLogCreate(BaseModel):
    session_id: str = Field(max_length=64)
    action_type: str = Field(max_length=50)
    payload: dict | list | str | None = None
    status: AgentActionStatus = "proposed"


class AgentActionLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    action_id: int
    session_id: str
    action_type: str
    payload: dict | list | str | None = None
    status: AgentActionStatus


# ---------------------------------------------------------------------------
# Internal Email System (TODO_SPEC.md "משימה 2" — schemas for the Email /
# EmailRecipient / EmailAttachment models added in "משימה 1")
# ---------------------------------------------------------------------------

# Mirrors EmailRecipient.recipient_type (models.py: Unicode(10), free-text but only
# ever TO/CC/BCC per Task 1's checklist).
EmailRecipientType = Literal["TO", "CC", "BCC"]

# Mirrors EmailRecipient.folder (models.py: Unicode(20)). Includes "SENT" alongside
# Task 1's literal INBOX/ARCHIVE/TRASH/SPAM list — models.py's own EmailRecipient
# docstring notes SENT is needed so a sender sees their own outgoing mail, and
# MoveToFolder below reuses this same Literal so the constraint stays in one place.
EmailFolder = Literal["INBOX", "ARCHIVE", "TRASH", "SPAM", "SENT"]

# Email.status (models.py: Unicode(20), default "SENT") is deliberately left as a
# plain str rather than a Literal here — SENT, SCHEDULED (task 13), and AUTO_REPLY
# (task 18, see models.Email's docstring) are the only values any code path in this
# repo actually writes today, but keeping this a plain str (rather than a closed
# Literal) avoids yet another schema change if a future task adds e.g. a real DRAFT
# status.


# ---------------------------------------------------------------------------
# Custom Folders / Labels (TODO_SPEC.md "משימה 16" — schemas for the Label /
# EmailLabel models in models.py). Defined here, ahead of EmailOut /
# EmailListItemOut below, so those can embed `labels: list[LabelOut]`
# directly without a forward reference.
# ---------------------------------------------------------------------------


class LabelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    color: str


class LabelCreate(BaseModel):
    """Body for POST /api/folders (Task 16 steps 1/3) — the spec's own literal
    path for what this codebase treats as a per-user label, not another
    EmailRecipient.folder value; see models.Label's docstring."""
    name: NonBlankStr = Field(max_length=100)  # Labels.name NVARCHAR(100)
    color: str = Field(max_length=20)  # Labels.color NVARCHAR(20)


class EmailLabelCreate(BaseModel):
    """Body for POST /api/emails/{id}/tags (Task 16 step 4)."""
    label_id: int


class EmailLabelOut(BaseModel):
    """Response for POST /api/emails/{id}/tags: the created (or, if already
    attached — see services.email.add_label_to_email's idempotency —
    existing) tag link, plus the label's own name/color so the frontend can
    render the chip without a second round-trip."""
    model_config = ConfigDict(from_attributes=True)
    id: int
    email_id: int  # always the thread's root email_id — see models.EmailLabel's docstring
    label: LabelOut


# ---------------------------------------------------------------------------
# Email Rules / Filters (TODO_SPEC.md "משימה 17" — schemas for the EmailRule
# model in models.py; see that model's docstring for why conditions/actions
# are stored as JSON text rather than modeled as real columns/tables, and
# services/email_rules.py's module docstring for how these are matched/applied).
# ---------------------------------------------------------------------------

EmailRuleConditionField = Literal["subject", "sender", "body"]
EmailRuleConditionOperator = Literal["contains", "equals"]


class EmailRuleCondition(BaseModel):
    """One ANDed condition in an EmailRule.conditions list, e.g.
    {"field": "subject", "operator": "contains", "value": "דחוף"} — the
    spec's own worked example ("if the subject contains the word 'urgent'").
    `sender` matches against the sending user's `email` address (see
    services/email_rules.py's `_condition_matches`); `subject`/`body` match
    against the message's own subject / sanitized body_html text."""
    field: EmailRuleConditionField
    operator: EmailRuleConditionOperator
    value: NonBlankStr  # "" would match every message ("" in any text), as the rule form already forbids


EmailRuleActionType = Literal["add_label", "move_to_folder", "mark_as_read"]


class EmailRuleAction(BaseModel):
    """One action in an EmailRule.actions list, applied (all of them) when
    every condition matches. `value` is action-specific: for `add_label` it's
    the acting user's own Label.id (as a string — see services/email_rules.py
    for why label ownership is re-checked at apply time, not just at rule-save
    time); for `move_to_folder` it's one of EmailFolder's values (TRASH
    doubles as the spec step 4's "move straight to trash" shortcut — no
    separate action type needed for it); `mark_as_read` ignores `value`
    entirely."""
    type: EmailRuleActionType
    value: str | None = None


class EmailRuleCreate(BaseModel):
    """Body for POST /api/rules (Task 17 step 1, the spec's own literal path).
    At least one condition and one action — a rule with none of either could
    never usefully fire/do anything."""
    name: NonBlankStr = Field(max_length=200)  # Email_Rules.name NVARCHAR(200)
    conditions: list[EmailRuleCondition] = Field(min_length=1)
    actions: list[EmailRuleAction] = Field(min_length=1)
    is_active: bool = True


class EmailRuleOut(BaseModel):
    """GET /api/rules row shape. Not `from_attributes=True` off the ORM row
    directly — EmailRule.conditions/actions are stored as raw JSON text (see
    that model's docstring), so services/email_rules.to_email_rule_out
    deserializes them into the structured lists below before building this."""
    id: int
    user_id: int
    name: str
    conditions: list[EmailRuleCondition]
    actions: list[EmailRuleAction]
    is_active: bool
    created_at: datetime


class EmailCreate(BaseModel):
    """Payload for POST /api/emails (Task 5). `to`/`cc`/`bcc` are recipient user_id
    lists; the Task 3 service turns each into an Email_Recipients row with
    folder=INBOX (plus a folder=SENT copy for the sender — see EmailFolder above).

    Reply linkage: `in_reply_to` takes the email_id of the message being replied to,
    not a thread_id directly. This matches the Email model's flat self-referencing
    thread scheme (thread_id always points at the thread's root, never at an
    intermediate reply — see the Email model's docstring in models.py), so the Task 3
    service must resolve `in_reply_to` to *that* email's thread root (its own
    thread_id if set, else its own email_id) before writing the new Email row's
    thread_id. Leaving `in_reply_to` unset starts a new thread.

    `read_receipt_requested` (TODO_SPEC.md "משימה 19" step 2) is the compose-time
    "בקש אישור קריאה" checkbox. Defaults False (opt-in); see models.Email's
    docstring for why this only gates the Sent-folder receipt *UI* and not
    whether `EmailRecipient.read_at` itself gets tracked (it always does)."""
    to: list[int]
    cc: list[int] = []
    bcc: list[int] = []
    subject: str = Field(max_length=500)  # Emails.subject NVARCHAR(500)
    body_html: str
    in_reply_to: int | None = None
    read_receipt_requested: bool = False


class EmailAttachmentOut(BaseModel):
    """Enough to render an attachment chip and build a download link — Task 6 adds a
    GET /api/emails/attachments/{id}/signed-url endpoint keyed on `id` alone, same
    pattern as SignedUrlOut/DocumentOut above."""
    model_config = ConfigDict(from_attributes=True)
    id: int
    file_name: str
    file_size: int
    content_type: str


class EmailRecipientOut(BaseModel):
    """One delivery record for display alongside an email: who it went to (with
    name/role via UserOut), as which kind of recipient, and that copy's read/folder
    state.

    `read_at` (TODO_SPEC.md "משימה 19") is the first-read timestamp — see
    models.EmailRecipient's docstring. Present on this shared schema so a
    recipient's own row can echo back their own read state, but
    routers/emails.py's `_to_email_out` redacts it to None on every *other*
    recipient's row unless the viewer is the email's sender — same
    non-disclosure posture as the BCC filtering right next to it
    (`_visible_recipients`): a TO/CC participant must not be able to see
    when their fellow recipients opened the message, only the sender can
    (via this field or the dedicated GET /{id}/tracking endpoint)."""
    model_config = ConfigDict(from_attributes=True)
    user: UserOut
    recipient_type: EmailRecipientType
    is_read: bool
    folder: EmailFolder
    read_at: datetime | None = None


class EmailOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    email_id: int
    subject: str
    body_html: str
    created_at: datetime
    status: str
    thread_id: int | None = None
    sender: UserOut
    recipients: list[EmailRecipientOut] = []
    attachments: list[EmailAttachmentOut] = []
    # TODO_SPEC.md "משימה 16" — every Label tagged on this message's thread (see
    # models.EmailLabel's docstring: always resolved off the thread root,
    # regardless of which specific message in the thread `email_id` above is).
    labels: list[LabelOut] = []
    # TODO_SPEC.md "משימה 19" step 2 — echoes whether the sender requested a
    # read receipt on this message; the frontend only renders the
    # double-checkmark receipt icon (steps 3-5) when this is True.
    read_receipt_requested: bool = False
    # TODO_SPEC.md "משימה 20" step 3 — True only for a message created by
    # services/notifications.py's dispatch->internal-email bridge (see
    # models.Email.is_system_email's docstring). The frontend renders a small
    # "התראת מערכת" chip on a message where this is True.
    is_system_email: bool = False


class EmailThreadOut(BaseModel):
    """Full-thread view for GET /api/emails/{id} (Task 5 step 2). `root` is the
    thread's first Email (thread_id IS NULL); `messages` is every Email belonging to
    the thread — the root plus all its replies — in chronological order. This mirrors
    the flat `WHERE email_id = :root_id OR thread_id = :root_id` query documented on
    the Email model: no parent-chain walk is needed since every reply's thread_id
    already points straight at the root."""
    root: EmailOut
    messages: list[EmailOut]


class MarkAsRead(BaseModel):
    """Body for PATCH /api/emails/{id}/read (Task 5 step 4). Required (not
    defaulted) since this schema exists specifically to set the flag one way or the
    other — unread-again included, not just "mark read"."""
    is_read: bool


class EmailTrackingRecipientOut(BaseModel):
    """One row of GET /api/emails/{id}/tracking (TODO_SPEC.md "משימה 19" step
    3/5): a single recipient's read status. `read_at` NULL means "hasn't
    opened it yet" — the frontend's recipient-breakdown popover (step 5)
    splits on exactly that to build its "read" vs. "not yet" lists."""
    model_config = ConfigDict(from_attributes=True)
    user: UserOut
    recipient_type: EmailRecipientType
    read_at: datetime | None = None


class EmailTrackingOut(BaseModel):
    """Response body for GET /api/emails/{id}/tracking — sender-only (see
    routers/emails.py's `_require_sender`/module docstring: 404, not 403, for
    "not yours or doesn't exist", same non-disclosure convention as every
    other per-email endpoint in that router). `read_receipt_requested` echoes
    the sending choice (TODO_SPEC.md step 2) so the frontend can decide
    whether to surface this data at all — `EmailRecipient.read_at` itself is
    tracked unconditionally (see models.EmailRecipient's docstring), so this
    endpoint always returns real per-recipient data even for a message that
    didn't request a receipt; the *UI* is what treats
    `read_receipt_requested=False` as "don't show the receipt icon"."""
    email_id: int
    read_receipt_requested: bool
    recipients: list[EmailTrackingRecipientOut]


class MoveToFolder(BaseModel):
    """Body for PATCH /api/emails/{id}/folder (Task 5 step 5) — e.g. move to
    ARCHIVE/TRASH. Reuses the EmailFolder Literal so the set of valid folders is
    defined once."""
    folder: EmailFolder


class EmailListItemOut(BaseModel):
    """One row of GET /api/emails (Task 5 step 1) — lighter than EmailOut. The
    list endpoint is folder-scoped per *current user*, and
    services.email.list_emails_for_user accordingly returns Email_Recipients
    rows (the current user's own mailbox copy), not Email rows directly — so
    unlike EmailOut this carries the viewer's own is_read/folder state for this
    message instead of the full recipients/attachments fan-out (unnecessary,
    N+1-shaped payload if repeated across every row of a list)."""
    model_config = ConfigDict(from_attributes=True)
    email_id: int
    subject: str
    created_at: datetime
    sender: UserOut
    thread_id: int | None = None
    is_read: bool
    folder: EmailFolder
    # TODO_SPEC.md "משימה 16" — same thread-root-resolved label list as EmailOut.labels.
    labels: list[LabelOut] = []
    # TODO_SPEC.md "משימה 20" step 3 — same system-email marker as EmailOut.is_system_email.
    is_system_email: bool = False


# ---------------------------------------------------------------------------
# Scheduled send (TODO_SPEC.md "משימה 13": "השהיית שליחה וביטול שליחה" — the
# server-side half; client-side undo-send is pure frontend, no schema needed)
# ---------------------------------------------------------------------------


class EmailScheduleCreate(BaseModel):
    """Payload for POST /api/emails/schedule (Task 13 step 3) — same shape as
    EmailCreate plus `scheduled_for`, a required future send time. Recipients
    are *not* delivered to anyone's Email_Recipients row at creation time —
    see models.Email's docstring for why `scheduled_for`/`scheduled_recipients`
    exist and services.email.schedule_email for how they're used."""
    to: list[int]
    cc: list[int] = []
    bcc: list[int] = []
    subject: str = Field(max_length=500)
    body_html: str
    in_reply_to: int | None = None
    scheduled_for: datetime

    @field_validator("scheduled_for")
    @classmethod
    def _validate_scheduled_for(cls, v: datetime) -> datetime:
        """Must be strictly in the future (relative to server time in UTC) —
        FastAPI turns this ValueError into a 422, same convention as
        _reject_future_timestamp above for Incidents (that one rejects a
        *future* incident_timestamp; this one rejects a *past*/now
        scheduled_for — opposite direction, same shape)."""
        now_utc = datetime.now(timezone.utc)
        compare_v = v if v.tzinfo is not None else v.replace(tzinfo=timezone.utc)
        if compare_v <= now_utc:
            raise ValueError("scheduled_for must be in the future")
        return v


class EmailScheduleOut(BaseModel):
    """Response shape for POST /api/emails/schedule, GET /api/emails/scheduled
    (Task 13 step 3/6). Not `from_attributes`-driven off the ORM object alone
    like EmailOut — `to`/`cc`/`bcc` here come from resolving the Email row's
    `scheduled_recipients` JSON against the Users table (there are no
    Email_Recipients rows yet to read them from, by design; see
    models.Email's docstring), so routers/emails.py's `_to_schedule_out`
    builds this by hand rather than via `model_validate(email)`."""
    email_id: int
    subject: str
    body_html: str
    created_at: datetime
    scheduled_for: datetime
    status: str
    to: list[UserOut]
    cc: list[UserOut]
    bcc: list[UserOut]


# ---------------------------------------------------------------------------
# Contextual entity linking (TODO_SPEC.md "משימה 11" — schemas for the
# EntityEmail model added above)
# ---------------------------------------------------------------------------

# Mirrors models.EntityEmail.entity_type — deliberately narrower than
# DocumentEntityType above (no "POLICY"; see that model's docstring for why).
EntityEmailEntityType = Literal["INCIDENT", "CLAIM", "PROPERTY"]


class EntityEmailLinkCreate(BaseModel):
    """Body for POST /api/emails/{id}/link (Task 11 step 2)."""
    entity_type: EntityEmailEntityType
    entity_id: int


class EntityEmailOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    email_id: int  # always the thread's root email_id — see models.EntityEmail's docstring
    entity_type: EntityEmailEntityType
    entity_id: int
    linked_by: int
    linked_at: datetime
    auto_linked: bool


class EntityLinkedEmailOut(BaseModel):
    """One row of GET /api/{incidents|claims|properties}/{id}/emails (Task 11
    step 3) — a light summary of a linked thread (its root message's
    subject/sender/created_at) plus the link's own metadata, not the full
    thread body (mirrors EmailListItemOut's own "a list needs less than a
    full read" rationale above) — the frontend opens /emails and selects
    `email_id` to read the actual thread rather than rendering it inline
    here."""
    model_config = ConfigDict(from_attributes=True)
    email_id: int
    subject: str
    created_at: datetime
    sender: UserOut
    linked_by: UserOut
    linked_at: datetime
    auto_linked: bool


# ---------------------------------------------------------------------------
# Email Templates (TODO_SPEC.md "משימה 12", "תמיכה בתבניות מייל מוגדרות
# מראש" — schemas for the EmailTemplate model added above)
# ---------------------------------------------------------------------------


class EmailTemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    subject_template: str
    body_template: str
    created_by: int | None = None
    created_at: datetime


class EmailTemplateCreate(BaseModel):
    name: NonBlankStr = Field(max_length=200)  # Email_Templates.name NVARCHAR(200)
    subject_template: str = Field(max_length=500)  # NVARCHAR(500)
    body_template: str


class EmailTemplateUpdate(PartialUpdate):
    """All fields optional — a PATCH may touch just the name, just the body, etc.
    Same `exclude_unset` convention as RolePermissionUpdate/MitigationTaskUpdate
    elsewhere in this file."""
    name: NonBlankStr | None = Field(default=None, max_length=200)
    subject_template: str | None = Field(default=None, max_length=500)
    body_template: str | None = None
