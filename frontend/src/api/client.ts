import axios from "axios";

export const api = axios.create({ baseURL: "/api" });

// --- Auth: token storage + attach/refresh interceptors ---
// Tokens live in localStorage (not just memory) so a page refresh doesn't force
// re-login; see AuthContext for the React-facing session state built on top of this.
const ACCESS_TOKEN_KEY = "rmis_access_token";
const REFRESH_TOKEN_KEY = "rmis_refresh_token";

export const getAccessToken = () => localStorage.getItem(ACCESS_TOKEN_KEY);
export const getRefreshToken = () => localStorage.getItem(REFRESH_TOKEN_KEY);
export const setTokens = (accessToken: string, refreshToken: string) => {
  localStorage.setItem(ACCESS_TOKEN_KEY, accessToken);
  localStorage.setItem(REFRESH_TOKEN_KEY, refreshToken);
};
const setAccessToken = (accessToken: string) => localStorage.setItem(ACCESS_TOKEN_KEY, accessToken);
export const clearTokens = () => {
  localStorage.removeItem(ACCESS_TOKEN_KEY);
  localStorage.removeItem(REFRESH_TOKEN_KEY);
};

// Fired when the session ends (explicit logout, or a failed silent refresh) so
// AuthContext can reset its user state without every call site checking for 401s.
export const AUTH_LOGOUT_EVENT = "rmis:auth:logout";
const emitLogout = () => window.dispatchEvent(new Event(AUTH_LOGOUT_EVENT));

api.interceptors.request.use((config) => {
  const token = getAccessToken();
  if (token) {
    config.headers = config.headers ?? {};
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

// On a 401 from an expired access token, try one silent refresh + retry before
// giving up and logging the user out — avoids bouncing to /login on every access-token expiry.
let refreshInFlight: Promise<string> | null = null;

// The auth endpoints' own 401s never trigger a refresh: from /auth/login it just means
// wrong credentials, and from /auth/refresh (expired refresh token, or a user disabled
// since login) it used to re-enter this interceptor and await the very refresh promise
// it belonged to — a deadlock that left every request hanging instead of logging out.
// Rejecting here lets the original request's refresh attempt fail and log out below.
const isAuthEndpoint = (url: string | undefined) => !!url && /\/auth\/(login|refresh)$/.test(url);

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const original = error.config;
    if (isAuthEndpoint(original?.url)) {
      return Promise.reject(error);
    }
    if (error.response?.status !== 401 || original?._retried || !getRefreshToken()) {
      if (error.response?.status === 401) emitLogout();
      return Promise.reject(error);
    }
    original._retried = true;
    try {
      refreshInFlight ??= api
        .post<AccessToken>("/auth/refresh", { refresh_token: getRefreshToken() })
        .then((r) => {
          setAccessToken(r.data.access_token);
          return r.data.access_token;
        })
        .finally(() => {
          refreshInFlight = null;
        });
      const newAccessToken = await refreshInFlight;
      original.headers = original.headers ?? {};
      original.headers.Authorization = `Bearer ${newAccessToken}`;
      return api(original);
    } catch {
      clearTokens();
      emitLogout();
      return Promise.reject(error);
    }
  },
);

// --- Types (mirror backend/app/schemas.py) ---

export interface LoginRequest {
  email: string;
  password: string;
}

/** TODO_SPEC.md "משימה 14" — signature is only ever present here (the caller's own
 * record, returned by /auth/me and login's TokenPair.user) and never on the plain
 * `User` shape below (GET /api/users, EmailOut sender/recipients, ...) — see
 * backend/app/schemas.py's UserMeOut docstring for why it's kept off the shared shape.
 *
 * TODO_SPEC.md "משימה 18" step 2 adds the four out-of-office fields here for the same
 * reason: self-only settings, returned by GET /auth/me and PUT /users/auto-responder,
 * never broadcast on the open `User` picker shape. `auto_reply_start`/`auto_reply_end`
 * are plain "YYYY-MM-DD" date strings (backend schemas.py's `date` fields serialize
 * that way), matching a native `<input type="date">`'s own value format. */
export interface CurrentUser {
  user_id: number;
  full_name: string;
  role: string;
  signature: string | null;
  auto_reply_enabled: boolean;
  auto_reply_start: string | null;
  auto_reply_end: string | null;
  auto_reply_body: string | null;
}

export interface UserAutoResponderUpdate {
  auto_reply_enabled: boolean;
  auto_reply_start: string | null;
  auto_reply_end: string | null;
  auto_reply_body: string | null;
}

export interface TokenPair {
  access_token: string;
  refresh_token: string;
  token_type: string;
  user: CurrentUser;
}

export interface AccessToken {
  access_token: string;
  token_type: string;
}

export type HazardType = "FLOOD" | "FIRE" | "STRUCTURAL_FAILURE" | "THEFT" | "ELECTRICAL" | "OTHER";
export type SeverityLevel = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
export type OperationalImpact = "FULL_OPERATION" | "PARTIAL_SHUTDOWN" | "FULL_SHUTDOWN";
export type IncidentStatus = "NEW" | "UNDER_INVESTIGATION" | "CLAIM_FILED" | "CLOSED";
export type ClaimStatus = "DRAFT" | "SUBMITTED" | "IN_ADJUSTMENT" | "APPROVED" | "REJECTED" | "SETTLED";
export type AssetType = "LOGISTICS_CENTER" | "OFFICE_BUILDING" | "RETAIL" | "INFRASTRUCTURE";
export type MitigationStatus = "OPEN" | "IN_PROGRESS" | "COMPLETED" | "OVERDUE";
export type PolicyStatus = "ACTIVE" | "EXPIRED" | "PENDING_RENEWAL";

export interface RiskProfile {
  profile_id: number;
  survey_date: string;
  flood_risk_score: number;
  fire_risk_score: number;
  earthquake_risk_score: number;
  mfl_amount: number;
  has_sprinklers: boolean;
  notes: string | null;
}

export interface RiskProfileCreate {
  survey_date: string;
  flood_risk_score: number;
  fire_risk_score: number;
  earthquake_risk_score: number;
  mfl_amount: number;
  has_sprinklers: boolean;
  notes?: string | null;
}

export interface RiskProfileUpdate {
  survey_date?: string;
  flood_risk_score?: number;
  fire_risk_score?: number;
  earthquake_risk_score?: number;
  mfl_amount?: number;
  has_sprinklers?: boolean;
  notes?: string | null;
}

export interface PropertyActivePolicy {
  policy_id: number;
  policy_number: string;
  insurer_name: string;
  total_limit: number;
  per_event_limit: number | null;
  specific_deductible: number | null;
}

export interface Property {
  property_id: number;
  property_code: string;
  name: string;
  address: string;
  region: string;
  latitude: number;
  longitude: number;
  asset_type: AssetType;
  replacement_value: number;
  book_value: number;
  is_active: boolean;
  risk_profile: RiskProfile | null;
  manager_name: string | null;
  active_policy: PropertyActivePolicy | null;
}

export interface PropertyCreate {
  property_code: string;
  name: string;
  address: string;
  region: string;
  region_id?: number | null;
  latitude: number;
  longitude: number;
  asset_type: AssetType;
  replacement_value: number;
  book_value: number;
  primary_manager_id?: number | null;
}

export interface PropertyUpdate {
  property_code?: string;
  name?: string;
  address?: string;
  region?: string;
  region_id?: number | null;
  latitude?: number;
  longitude?: number;
  asset_type?: AssetType;
  replacement_value?: number;
  book_value?: number;
  primary_manager_id?: number | null;
  is_active?: boolean;
}

export interface PropertyMapPoint {
  property_id: number;
  name: string;
  latitude: number;
  longitude: number;
  asset_type: AssetType;
  replacement_value: number;
  status_color: "green" | "yellow" | "red";
  open_incidents: number;
}

export interface Incident {
  incident_id: number;
  incident_code: string;
  property_id: number;
  incident_timestamp: string;
  hazard_type: HazardType;
  severity_level: SeverityLevel;
  operational_impact: OperationalImpact;
  initial_estimated_loss: number;
  description: string;
  status: IncidentStatus;
  ai_classified: boolean;
  ai_confidence: number | null;
  is_draft: boolean;
  business_interruption_requested: boolean;
  area_or_building: string | null;
  reported_coordinates: string | null;
}

export interface IncidentCreate {
  property_id: number;
  incident_timestamp: string;
  hazard_type: HazardType;
  severity_level: SeverityLevel;
  operational_impact: OperationalImpact;
  initial_estimated_loss: number;
  description: string;
  ai_classified?: boolean;
  ai_confidence?: number | null;
  is_draft?: boolean;
  business_interruption_requested?: boolean;
  area_or_building?: string | null;
  reported_coordinates?: string | null;
}

export interface IncidentUpdate {
  property_id?: number;
  incident_timestamp?: string;
  hazard_type?: HazardType;
  severity_level?: SeverityLevel;
  operational_impact?: OperationalImpact;
  initial_estimated_loss?: number;
  description?: string;
  business_interruption_requested?: boolean;
  area_or_building?: string | null;
  reported_coordinates?: string | null;
}

export interface ClaimTrackingRow {
  claim_id: number;
  claim_number: string;
  property_name: string;
  incident_date: string;
  hazard_type: HazardType;
  claimed_amount: number;
  deductible_applied: number;
  approved_amount: number;
  claim_status: ClaimStatus;
  expected_payment_date: string | null;
  paid_amount: number;
}

export type PaymentType = "ADVANCE" | "FINAL_SETTLEMENT";

export interface ClaimPayment {
  payment_id: number;
  claim_id: number;
  payment_date: string;
  amount: number;
  reference_number: string | null;
  payment_type: PaymentType;
}

export interface ClaimPaymentCreate {
  payment_date: string;
  amount: number;
  reference_number?: string | null;
  payment_type: PaymentType;
}

export interface Claim {
  claim_id: number;
  claim_number: string;
  incident_id: number;
  policy_id: number;
  claimed_amount: number;
  deductible_applied: number;
  approved_amount: number;
  claim_status: ClaimStatus;
  adjuster_name: string | null;
  expected_payment_date: string | null;
}

export interface ClaimCreate {
  incident_id: number;
  policy_id: number;
  claimed_amount: number;
  deductible_applied?: number;
  adjuster_name?: string | null;
  expected_payment_date?: string | null;
}

export interface ClaimUpdate {
  claim_status?: ClaimStatus;
  approved_amount?: number;
  adjuster_name?: string | null;
  expected_payment_date?: string | null;
}

export interface MitigationTask {
  task_id: number;
  property_id: number;
  title: string;
  cost_estimate: number;
  expected_annual_savings: number;
  due_date: string;
  status: MitigationStatus;
  assigned_to_user_id: number | null;
  roi_percent: number | null;
}

export interface MitigationTaskCreate {
  property_id: number;
  title: string;
  cost_estimate: number;
  expected_annual_savings: number;
  due_date: string;
  assigned_to_user_id?: number | null;
}

export interface MitigationTaskUpdate {
  title?: string;
  cost_estimate?: number;
  expected_annual_savings?: number;
  due_date?: string;
  status?: MitigationStatus;
  assigned_to_user_id?: number | null;
}

export interface MitigationRoiBreakdown {
  task_id: number;
  property_id: number;
  title: string;
  status: MitigationStatus;
  cost_estimate: number;
  expected_annual_savings_total: number;
  expected_premium_savings: number;
  expected_loss_savings: number;
  has_active_policy: boolean;
  roi_percent: number | null;
  payback_years: number | null;
}

export interface User {
  user_id: number;
  full_name: string;
  role: string;
}

/** Fuller shape returned only by the ADMIN-only endpoints (GET /users/admin, POST/PATCH
 * /users) — the open GET /users lookup above stays minimal (see backend module docstring). */
export interface UserAdmin {
  user_id: number;
  full_name: string;
  email: string;
  role: string;
  is_active: boolean;
  created_at: string;
}

export interface UserCreate {
  full_name: string;
  email: string;
  role: string;
  password?: string | null;
}

export interface UserUpdate {
  full_name?: string;
  email?: string;
  role?: string;
  password?: string | null;
  is_active?: boolean;
}

export interface RolePermission {
  role_permission_id: number;
  role: string;
  permission_key: string;
  description: string | null;
}

export interface RolePermissionCreate {
  role: string;
  permission_key: string;
  description?: string | null;
}

export interface RolePermissionUpdate {
  description?: string | null;
}

export interface Policy {
  policy_id: number;
  policy_number: string;
  insurer_name: string;
  start_date: string;
  end_date: string;
  total_limit: number;
  deductible_default: number;
  annual_premium: number;
  status: PolicyStatus;
  per_event_limit: number | null;
  bi_waiting_period_hours: number | null;
  exclusions: string | null;
}

export interface PolicyCreate {
  policy_number: string;
  insurer_name: string;
  start_date: string;
  end_date: string;
  total_limit: number;
  deductible_default: number;
  annual_premium: number;
  status?: PolicyStatus;
  per_event_limit?: number | null;
  bi_waiting_period_hours?: number | null;
  exclusions?: string | null;
}

export type PolicyUpdate = Partial<PolicyCreate>;

export interface PolicyAsset {
  policy_id: number;
  property_id: number;
  property_name: string;
  specific_deductible: number | null;
}

export interface PolicyAssetCreate {
  property_id: number;
  specific_deductible?: number | null;
}

export interface KpiSummary {
  tiv: number;
  mfl: number;
  open_claims_count: number;
  open_claims_amount: number;
  approved_pending_amount: number;
  loss_ratio: number;
  total_annual_premium: number;
}

export interface RiskMatrixCell {
  probability_band: "low" | "medium" | "high";
  severity_band: "low" | "medium" | "high";
  count: number;
  property_ids: number[];
}

export interface HazardDistributionItem {
  hazard_type: HazardType;
  count: number;
  percent: number;
}

export interface LossRatioTrendPoint {
  year: number;
  loss_ratio: number;
  total_claimed: number;
  total_annual_premium: number;
}

export interface CashflowMonthPoint {
  month: string; // "YYYY-MM"
  expected_receipts: number;
  open_reserves: number;
}

export interface CashflowSummary {
  total_open_reserves: number;
  total_expected_receipts: number;
  unscheduled_reserves: number;
  monthly: CashflowMonthPoint[];
}

export interface RegionExposure {
  region_id: number | null;
  region_name: string;
  tiv: number;
  mfl: number;
  total_claimed: number;
}

export interface HistogramBucket {
  bucket_min: number;
  bucket_max: number;
  count: number;
}

export interface PortfolioSimulationResult {
  iterations: number;
  horizon_years: number;
  properties_simulated: number;
  expected_annual_loss: number;
  worst_case_simulated_loss: number;
  var_95: number;
  var_99: number;
  distribution: HistogramBucket[];
}

export interface PropertySimulationResult {
  property_id: number;
  iterations: number;
  horizon_years: number;
  annual_event_probability: number;
  mfl_amount: number;
  expected_annual_loss: number;
  worst_case_simulated_loss: number;
  var_95: number;
  var_99: number;
  distribution: HistogramBucket[];
}

export interface RetentionRecommendation {
  policy_id: number;
  property_id: number;
  estimated_loss: number;
  deductible: number;
  claim_recoverable_amount: number;
  claim_out_of_pocket: number;
  expected_premium_surcharge: number;
  claim_total_cost: number;
  absorb_total_cost: number;
  recommendation: "ABSORB" | "CLAIM";
  estimated_savings: number;
  incident_id: number | null;
}

export interface Alert {
  alert_type: "geographic_exposure" | "incident_concentration";
  severity: "warning" | "critical";
  title: string;
  message: string;
  property_ids: number[];
  value: number;
  threshold: number;
}

export interface GeographicExposureCluster {
  property_ids: number[];
  property_names: string[];
  property_count: number;
  center_lat: number;
  center_lon: number;
  radius_km: number;
  cluster_mfl_total: number;
  cluster_tiv_total: number;
}

export type ComplianceRiskLevel = "לא הוערך" | "נמוך" | "בינוני" | "גבוה" | "קריטי";

export interface ComplianceControl {
  task_id: number;
  title: string;
  status: string;
  due_date: string;
  owner_name: string | null;
  cost_estimate: number;
  roi_percent: number | null;
}

export interface ComplianceRiskEntry {
  property_id: number;
  property_code: string;
  name: string;
  region: string;
  risk_owner_name: string | null;
  has_risk_assessment: boolean;
  last_reviewed: string | null;
  flood_risk_score: number | null;
  fire_risk_score: number | null;
  earthquake_risk_score: number | null;
  risk_score: number | null;
  risk_level: ComplianceRiskLevel;
  mfl_amount: number | null;
  controls: ComplianceControl[];
  open_controls_count: number;
  overdue_controls_count: number;
  completed_controls_count: number;
}

export interface ComplianceFrameworkSection {
  standard: string;
  clause: string;
  title: string;
  description: string;
  status: "מיושם" | "מיושם חלקית" | "לא מיושם";
  metric_label: string;
  metric_value: string;
}

export interface ComplianceReportSummary {
  total_properties: number;
  properties_with_risk_assessment: number;
  risk_assessment_coverage_percent: number;
  avg_risk_score: number | null;
  high_or_critical_risk_count: number;
  properties_without_owner_count: number;
  total_controls: number;
  open_controls_count: number;
  overdue_controls_count: number;
  completed_controls_count: number;
  control_completion_percent: number;
}

export interface ComplianceReport {
  generated_at: string;
  standard: string;
  summary: ComplianceReportSummary;
  framework_sections: ComplianceFrameworkSection[];
  entries: ComplianceRiskEntry[];
}

export interface MultiYearTrend {
  year: number;
  revenue: number;
  net_income: number;
  total_assets: number;
  insurance_expense: number;
  total_liabilities: number | null;
  total_equity: number | null;
  gross_profit: number | null;
  operating_profit: number | null;
  claim_losses_paid: number;
  premium_paid: number;
  insurance_expense_to_revenue: number | null;
  net_income_margin: number | null;
  gross_margin: number | null;
  operating_margin: number | null;
  equity_ratio: number | null;
  losses_to_asset_value: number | null;
  loss_ratio: number | null;
  revenue_growth_pct: number | null;
  losses_growth_pct: number | null;
}

export interface TrendSummary {
  years_covered: [number, number];
  revenue_cagr_pct: number | null;
  claim_losses_cagr_pct: number | null;
  avg_insurance_expense_to_revenue: number | null;
  avg_loss_ratio: number | null;
  cost_of_risk_outpacing_revenue: boolean;
}

export interface CapitalAdequacy {
  eligible_own_funds: number | null;
  solvency_capital_requirement: number;
  solvency_ratio_percent: number | null;
  status: string;
  scr_confidence_level: string;
  scr_simulation_iterations: number;
}

export interface ConcentrationDisclosure {
  total_insured_value: number;
  maximum_foreseeable_loss: number;
  concentration_percent: number | null;
}

export interface RegulatoryReport {
  generated_at: string;
  reporting_year: number | null;
  capital_adequacy: CapitalAdequacy;
  concentration_disclosure: ConcentrationDisclosure;
  multi_year_trends: MultiYearTrend[];
  trend_summary: TrendSummary | null;
}

export interface IncidentMedia {
  media_id: number;
  incident_id: number;
  file_path: string;
  file_type: string;
  captured_at: string;
  gps_latitude: number | null;
  gps_longitude: number | null;
}

export type DocumentEntityType = "INCIDENT" | "CLAIM" | "PROPERTY" | "POLICY";

export interface DocumentFile {
  document_id: number;
  entity_type: DocumentEntityType;
  entity_id: number;
  s3_url: string;
  doc_type: string;
  uploaded_by: number | null;
  uploaded_at: string;
}

export interface SignedUrl {
  url: string;
  download_url: string;
  storage_key: string;
  expires_at: number;
}

export interface ClaimWithPayments extends Claim {
  payments: ClaimPayment[];
}

export interface IncidentDrillDown {
  incident: Incident;
  media: IncidentMedia[];
  claims: ClaimWithPayments[];
  documents: DocumentFile[];
}

export interface IncidentClassification {
  hazard_type: HazardType;
  severity_level: SeverityLevel;
  operational_impact: OperationalImpact;
  estimated_loss_ils: number;
  business_interruption_likely: boolean;
  reasoning: string;
  confidence: number;
}

// --- API calls ---

export const fetchProperties = () => api.get<Property[]>("/properties").then((r) => r.data);
export const fetchProperty = (id: number) => api.get<Property>(`/properties/${id}`).then((r) => r.data);
export const createProperty = (payload: PropertyCreate) =>
  api.post<Property>("/properties", payload).then((r) => r.data);
export const updateProperty = (id: number, payload: PropertyUpdate) =>
  api.put<Property>(`/properties/${id}`, payload).then((r) => r.data);
export const deactivateProperty = (id: number) => api.delete(`/properties/${id}`).then(() => undefined);

export const createRiskProfile = (propertyId: number, payload: RiskProfileCreate) =>
  api.post<RiskProfile>(`/properties/${propertyId}/risk-profile`, payload).then((r) => r.data);
export const updateRiskProfile = (propertyId: number, payload: RiskProfileUpdate) =>
  api.put<RiskProfile>(`/properties/${propertyId}/risk-profile`, payload).then((r) => r.data);

export const fetchIncidents = (params?: { status?: string; property_id?: number }) =>
  api.get<Incident[]>("/incidents", { params }).then((r) => r.data);
export const checkSeismicActivity = () =>
  api.post<Incident[]>("/incidents/check-seismic-activity").then((r) => r.data);
export const createIncident = (payload: IncidentCreate) =>
  api.post<Incident>("/incidents", payload).then((r) => r.data);
export const fetchIncident = (id: number) => api.get<Incident>(`/incidents/${id}`).then((r) => r.data);
export const updateDraftIncident = (id: number, payload: IncidentUpdate) =>
  api.patch<Incident>(`/incidents/${id}`, payload).then((r) => r.data);
export const submitDraftIncident = (id: number) =>
  api.patch<Incident>(`/incidents/${id}/submit`).then((r) => r.data);
export const updateIncidentStatus = (id: number, status: IncidentStatus) =>
  api.patch<Incident>(`/incidents/${id}/status`, { status }).then((r) => r.data);
export const fetchEligiblePolicies = (incidentId: number) =>
  api.get<Policy[]>(`/incidents/${incidentId}/eligible-policies`).then((r) => r.data);
export const fetchIncidentDrilldown = (incidentId: number) =>
  api.get<IncidentDrillDown>(`/incidents/${incidentId}/full`).then((r) => r.data);

export const uploadIncidentMedia = (incidentId: number, file: File) => {
  const form = new FormData();
  form.append("file", file);
  return api
    .post<IncidentMedia>(`/incidents/${incidentId}/media`, form, {
      headers: { "Content-Type": "multipart/form-data" },
    })
    .then((r) => r.data);
};
export const fetchIncidentMedia = (incidentId: number) =>
  api.get<IncidentMedia[]>(`/incidents/${incidentId}/media`).then((r) => r.data);
export const deleteIncidentMedia = (mediaId: number) =>
  api.delete(`/media/${mediaId}`).then(() => undefined);
export const fetchMediaSignedUrl = (mediaId: number) =>
  api.get<SignedUrl>(`/media/${mediaId}/signed-url`).then((r) => r.data);

export const fetchDocumentsForEntity = (entityType: DocumentEntityType, entityId: number) =>
  api.get<DocumentFile[]>(`/documents/entity/${entityType}/${entityId}`).then((r) => r.data);
export const fetchDocumentSignedUrl = (documentId: number) =>
  api.get<SignedUrl>(`/documents/${documentId}/signed-url`).then((r) => r.data);
export const uploadDocument = (
  entityType: DocumentEntityType,
  entityId: number,
  file: File,
  docType: string,
) => {
  const form = new FormData();
  form.append("file", file);
  // The uploader is recorded server-side as the signed-in user.
  return api
    .post<DocumentFile>(`/documents/entity/${entityType}/${entityId}`, form, {
      headers: { "Content-Type": "multipart/form-data" },
      params: { doc_type: docType },
    })
    .then((r) => r.data);
};
export const deleteDocument = (documentId: number) =>
  api.delete(`/documents/${documentId}`).then(() => undefined);

export const fetchClaims = (status?: string) =>
  api.get<ClaimTrackingRow[]>("/claims", { params: status ? { status } : undefined }).then((r) => r.data);
export const fetchClaim = (id: number) => api.get<Claim>(`/claims/${id}`).then((r) => r.data);
export const createClaim = (payload: ClaimCreate) =>
  api.post<Claim>("/claims", payload).then((r) => r.data);
export const updateClaim = (id: number, payload: ClaimUpdate) =>
  api.patch<Claim>(`/claims/${id}`, payload).then((r) => r.data);
export const fetchClaimPayments = (claimId: number) =>
  api.get<ClaimPayment[]>(`/claims/${claimId}/payments`).then((r) => r.data);
export const createClaimPayment = (claimId: number, payload: ClaimPaymentCreate) =>
  api.post<ClaimPayment>(`/claims/${claimId}/payments`, payload).then((r) => r.data);

export const fetchMitigationTasks = () =>
  api.get<MitigationTask[]>("/mitigation-tasks").then((r) => r.data);
export const fetchMitigationTask = (id: number) =>
  api.get<MitigationTask>(`/mitigation-tasks/${id}`).then((r) => r.data);
export const createMitigationTask = (payload: MitigationTaskCreate) =>
  api.post<MitigationTask>("/mitigation-tasks", payload).then((r) => r.data);
export const updateMitigationTask = (id: number, payload: MitigationTaskUpdate) =>
  api.patch<MitigationTask>(`/mitigation-tasks/${id}`, payload).then((r) => r.data);
export const fetchMitigationTaskRoi = (id: number) =>
  api.get<MitigationRoiBreakdown>(`/mitigation-tasks/${id}/roi`).then((r) => r.data);
export const fetchMitigationRoiSummary = () =>
  api.get<MitigationRoiBreakdown[]>("/mitigation-tasks/roi-summary").then((r) => r.data);

export const fetchUsers = () => api.get<User[]>("/users").then((r) => r.data);
export const fetchUsersAdmin = () => api.get<UserAdmin[]>("/users/admin").then((r) => r.data);
export const createUser = (payload: UserCreate) =>
  api.post<UserAdmin>("/users", payload).then((r) => r.data);
export const updateUser = (id: number, payload: UserUpdate) =>
  api.patch<UserAdmin>(`/users/${id}`, payload).then((r) => r.data);
// TODO_SPEC.md "משימה 14" step 2 — self-only (403 for anyone else's user_id, see
// backend/app/routers/users.py's module docstring for the 403-vs-404 rationale).
export const updateMySignature = (userId: number, signature: string | null) =>
  api.patch<CurrentUser>(`/users/${userId}/signature`, { signature }).then((r) => r.data);
// TODO_SPEC.md "משימה 18" step 2 — always the *current* user (no id in the path, see
// backend/app/routers/users.py's module docstring), unlike updateMySignature above.
export const updateMyAutoResponder = (payload: UserAutoResponderUpdate) =>
  api.put<CurrentUser>("/users/auto-responder", payload).then((r) => r.data);

export const fetchRolePermissions = (role?: string) =>
  api.get<RolePermission[]>("/role-permissions", { params: role ? { role } : undefined }).then((r) => r.data);
export const createRolePermission = (payload: RolePermissionCreate) =>
  api.post<RolePermission>("/role-permissions", payload).then((r) => r.data);
export const updateRolePermission = (id: number, payload: RolePermissionUpdate) =>
  api.patch<RolePermission>(`/role-permissions/${id}`, payload).then((r) => r.data);
export const deleteRolePermission = (id: number) =>
  api.delete(`/role-permissions/${id}`).then(() => undefined);

export const login = (payload: LoginRequest) => api.post<TokenPair>("/auth/login", payload).then((r) => r.data);
export const logout = () => api.post("/auth/logout").then(() => undefined);
export const fetchCurrentUser = () => api.get<CurrentUser>("/auth/me").then((r) => r.data);

export const fetchPolicies = (status?: string) =>
  api.get<Policy[]>("/policies", { params: status ? { status } : undefined }).then((r) => r.data);
export const fetchPolicy = (id: number) => api.get<Policy>(`/policies/${id}`).then((r) => r.data);
export const createPolicy = (payload: PolicyCreate) =>
  api.post<Policy>("/policies", payload).then((r) => r.data);
export const updatePolicy = (id: number, payload: PolicyUpdate) =>
  api.put<Policy>(`/policies/${id}`, payload).then((r) => r.data);

export const fetchPolicyAssets = (policyId: number) =>
  api.get<PolicyAsset[]>(`/policies/${policyId}/assets`).then((r) => r.data);
export const assignPolicyAsset = (policyId: number, payload: PolicyAssetCreate) =>
  api.post<PolicyAsset>(`/policies/${policyId}/assets`, payload).then((r) => r.data);
export const unassignPolicyAsset = (policyId: number, propertyId: number) =>
  api.delete(`/policies/${policyId}/assets/${propertyId}`);

export const fetchKpis = () => api.get<KpiSummary>("/analytics/kpis").then((r) => r.data);
export const fetchMapPoints = () => api.get<PropertyMapPoint[]>("/analytics/map").then((r) => r.data);
export const fetchRiskMatrix = () => api.get<RiskMatrixCell[]>("/analytics/risk-matrix").then((r) => r.data);
export const fetchHazardDistribution = () =>
  api.get<HazardDistributionItem[]>("/analytics/hazard-distribution").then((r) => r.data);
export const fetchLossRatioTrend = () =>
  api.get<LossRatioTrendPoint[]>("/analytics/loss-ratio-trend").then((r) => r.data);
export const fetchCashflowSummary = (monthsAhead = 12) =>
  api.get<CashflowSummary>("/analytics/cashflow", { params: { months_ahead: monthsAhead } }).then((r) => r.data);
export const fetchExposureByRegion = () =>
  api.get<RegionExposure[]>("/analytics/exposure-by-region").then((r) => r.data);
export const fetchPortfolioSimulation = (params: { iterations?: number; horizon_years?: number; seed?: number }) =>
  api.get<PortfolioSimulationResult>("/simulation/portfolio", { params }).then((r) => r.data);
export const fetchPropertySimulation = (
  propertyId: number,
  params: { iterations?: number; horizon_years?: number; seed?: number },
) => api.get<PropertySimulationResult>(`/simulation/properties/${propertyId}`, { params }).then((r) => r.data);
export const fetchRetentionRecommendation = (params: { policy_id: number; property_id: number; estimated_loss: number }) =>
  api.get<RetentionRecommendation>("/retention/recommendation", { params }).then((r) => r.data);
export const fetchRetentionRecommendationForIncident = (incidentId: number) =>
  api.get<RetentionRecommendation>(`/retention/incidents/${incidentId}`).then((r) => r.data);
export const fetchAlerts = () => api.get<Alert[]>("/analytics/alerts").then((r) => r.data);
export const fetchGeographicExposureClusters = () =>
  api.get<GeographicExposureCluster[]>("/analytics/geographic-exposure-clusters").then((r) => r.data);

export const fetchIso31000Report = () =>
  api.get<ComplianceReport>("/compliance/iso31000-report").then((r) => r.data);

export const fetchMultiYearTrends = () =>
  api.get<MultiYearTrend[]>("/financials/trends").then((r) => r.data);
export const fetchRegulatoryReport = () =>
  api.get<RegulatoryReport>("/financials/regulatory-report").then((r) => r.data);

export interface AuditLogEntry {
  log_id: number;
  user_id: number | null;
  user_name: string | null;
  entity_type: string;
  entity_id: number;
  action: string;
  old_value: string | null;
  new_value: string | null;
  timestamp: string;
  ip_address: string | null;
}

export interface AuditLogPage {
  total: number;
  limit: number;
  offset: number;
  entries: AuditLogEntry[];
}

export interface AuditLogFilters {
  entity_type?: string;
  entity_id?: number;
  user_id?: number;
  action?: string;
  date_from?: string;
  date_to?: string;
  limit?: number;
  offset?: number;
}

export const fetchAuditLog = (params: AuditLogFilters = {}) =>
  api.get<AuditLogPage>("/audit-log", { params }).then((r) => r.data);
export const fetchAuditLogEntityTypes = () =>
  api.get<string[]>("/audit-log/entity-types").then((r) => r.data);

export const classifyIncident = (description: string) =>
  api.post<IncidentClassification>("/ai/classify-incident", { description }).then((r) => r.data);

export const askQuestion = (question: string) =>
  api.post<{ answer: string }>("/ai/ask", { question }).then((r) => r.data);

// --- Agent Orchestrator chat (TODO_SPEC.md §2/§6) ---

export type AgentType = "DATA_AGENT" | "COMPLIANCE_AGENT" | "EXTERNAL_DATA_AGENT";

/** A chart the assistant drew with its show_chart tool (backend services/chat_charts.py,
 * already sanitized there): every point carries one value per series (null = no value). */
export interface ChatChart {
  chart_type: "bar" | "line" | "pie";
  title: string;
  x_label: string;
  y_label: string;
  unit: string;
  series: string[];
  points: { label: string; values: (number | null)[] }[];
}

export interface AgentChatResponse {
  session_id: string;
  agent: AgentType;
  reasoning: string;
  answer: string;
  charts?: ChatChart[];
}

export const sendAgentChatMessage = (message: string, sessionId?: string | null) =>
  api
    .post<AgentChatResponse>("/ai/agent-chat", { message, session_id: sessionId ?? null })
    .then((r) => r.data);

/** Error from the streaming chat endpoint, carrying the HTTP status (0 when the
 * stream itself reported a failure after the response had started). */
export class AgentChatStreamError extends Error {
  constructor(message: string, public status: number) {
    super(message);
  }
}

/** Same turn as sendAgentChatMessage, but over POST /api/ai/agent-chat/stream (NDJSON),
 * so the answer can be shown while it's being written: `onUpdate` gets the answer text so
 * far and the charts so far on every chunk (a "reset" clears the text, never the charts).
 * Uses fetch() (axios can't read a streaming body in the browser), so a 401 is not
 * silently refreshed here — callers fall back to sendAgentChatMessage. */
export const streamAgentChatMessage = async (
  message: string,
  sessionId: string | null | undefined,
  onUpdate: (textSoFar: string, chartsSoFar: ChatChart[]) => void,
): Promise<AgentChatResponse> => {
  const token = getAccessToken();
  const res = await fetch("/api/ai/agent-chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify({ message, session_id: sessionId ?? null }),
  });
  if (!res.ok || !res.body) {
    const body = await res.json().catch(() => ({}));
    throw new AgentChatStreamError(typeof body.detail === "string" ? body.detail : `שגיאה (${res.status})`, res.status);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffered = "";
  let text = "";
  let charts: ChatChart[] = [];
  for (;;) {
    const { done, value } = await reader.read();
    if (value) buffered += decoder.decode(value, { stream: !done });
    const lines = buffered.split("\n");
    buffered = done ? "" : (lines.pop() ?? "");
    for (const line of lines) {
      if (!line.trim()) continue;
      const event = JSON.parse(line);
      if (event.type === "text") {
        text += event.delta;
        onUpdate(text, charts);
      } else if (event.type === "chart") {
        charts = [...charts, event.chart as ChatChart];
        onUpdate(text, charts);
      } else if (event.type === "reset") {
        text = "";
        onUpdate(text, charts);
      } else if (event.type === "done") {
        return event as AgentChatResponse;
      } else if (event.type === "error") {
        throw new AgentChatStreamError(event.detail, 0);
      }
    }
    if (done) throw new AgentChatStreamError("התשובה נקטעה באמצע.", 0);
  }
};

// --- Human-in-the-loop action proposals (TODO_SPEC.md §5/§7) ---

export interface ProposedMitigationTask {
  property_id: number;
  title: string;
  cost_estimate: number;
  expected_annual_savings: number;
  due_date: string;
  assigned_to_user_id: number | null;
}

export interface ActionProposal {
  action_type: "CREATE_MITIGATION_TASK_PROPOSAL";
  property_id: number;
  property_name: string;
  risk_level: string;
  reasoning: string;
  proposed_task: ProposedMitigationTask;
}

export interface ActionProposalResponse {
  action_id: number;
  status: string;
  proposal: ActionProposal;
}

export const proposeMitigationTask = (propertyId: number, sessionId?: string | null) =>
  api
    .post<ActionProposalResponse | null>("/ai/actions/propose-mitigation-task", {
      property_id: propertyId,
      session_id: sessionId ?? null,
    })
    .then((r) => r.data);

export const confirmAgentAction = (actionId: number) =>
  api.post<{ action_id: number; status: string }>(`/ai/actions/${actionId}/confirm`).then((r) => r.data);

export const rejectAgentAction = (actionId: number) =>
  api.post<{ action_id: number; status: string }>(`/ai/actions/${actionId}/reject`).then((r) => r.data);

// Plain-text streaming response (SSE-style chunks) — axios doesn't expose a readable-stream
// body in the browser, so this uses fetch() directly, but still attaches the same bearer
// token as every other call so the endpoint isn't left as the one unauthenticated caller.
export const streamExecutiveSummary = async () => {
  const token = getAccessToken();
  const res = await fetch("/api/ai/executive-summary", {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });
  if (!res.ok || !res.body) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail ?? `שגיאה (${res.status})`);
  }
  return res.body;
};

/** Error from an NDJSON AI stream, carrying the HTTP status (0 when the stream itself
 * reported a failure after the response had started). */
export class AiStreamError extends Error {
  constructor(message: string, public status: number) {
    super(message);
  }
}

/** Yields each JSON event of an NDJSON response body as soon as its line is complete. */
async function* ndjsonEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<Record<string, unknown>> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffered = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (value) buffered += decoder.decode(value, { stream: !done });
    const lines = buffered.split("\n");
    buffered = done ? "" : (lines.pop() ?? "");
    for (const line of lines) {
      if (line.trim()) yield JSON.parse(line);
    }
    if (done) return;
  }
}

/** "הסבר לי את הנכס" — POST /api/ai/properties/{id}/explain streams a short Hebrew
 * analysis as NDJSON ({type: "text", delta} … {type: "done"}). `onText` gets the text so
 * far on every chunk; resolves with the full text. fetch() can't use the axios refresh
 * interceptor, so on a 401 this lets an axios call refresh the token, then retries once. */
export const streamPropertyExplanation = async (
  propertyId: number,
  onText: (textSoFar: string) => void,
  signal?: AbortSignal,
): Promise<string> => {
  const post = () => {
    const token = getAccessToken();
    return fetch(`/api/ai/properties/${propertyId}/explain`, {
      method: "POST",
      headers: token ? { Authorization: `Bearer ${token}` } : undefined,
      signal,
    });
  };
  let res = await post();
  if (res.status === 401 && getRefreshToken()) {
    await fetchCurrentUser().catch(() => undefined);
    res = await post();
  }
  if (!res.ok || !res.body) {
    const body = await res.json().catch(() => ({}));
    throw new AiStreamError(typeof body.detail === "string" ? body.detail : `שגיאה (${res.status})`, res.status);
  }
  let text = "";
  for await (const event of ndjsonEvents(res.body)) {
    if (event.type === "text") {
      text += String(event.delta ?? "");
      onText(text);
    } else if (event.type === "done") {
      return text;
    } else if (event.type === "error") {
      throw new AiStreamError(String(event.detail ?? ""), 0);
    }
  }
  throw new AiStreamError("התשובה נקטעה באמצע.", 0);
};

// --- Notifications (TODO_SPEC.md §5, "מסכי אינטגרציה והתראות") ---

export type NotificationChannel = "EMAIL" | "SMS" | "PUSH";
export type NotificationSeverity = "warning" | "critical";

/** How a routed alert reaches its target: "inbox" = a real user's mailbox in this app
 * (Emails.tsx), "simulated" = logged only (SMS/Push), "unreachable" = no matching user. */
export type NotificationDelivery = "inbox" | "simulated" | "unreachable";
/** Outcome of a send. Log rows from before the inbox delivery existed are all "simulated". */
export type NotificationStatus = "delivered" | "simulated" | "undeliverable" | "failed";

export interface NotificationPreview {
  recipient_role: string;
  recipient_name: string;
  channel: NotificationChannel;
  contact: string;
  alert_type: "geographic_exposure" | "incident_concentration" | "critical_incident";
  severity: NotificationSeverity;
  title: string;
  message: string;
  property_ids: number[];
  value: number;
  threshold: number;
  status: NotificationStatus | null;
  delivery: NotificationDelivery;
  /** When the same alert already went to this target in the last 24h; null = not sent yet. */
  last_sent_at: string | null;
}

export interface NotificationLogEntry {
  log_id: number;
  alert_type: "geographic_exposure" | "incident_concentration" | "critical_incident";
  severity: NotificationSeverity;
  recipient_role: string;
  recipient_name: string;
  channel: NotificationChannel;
  contact: string;
  title: string;
  message: string;
  property_ids: number[];
  value: number;
  threshold: number;
  status: NotificationStatus;
  sent_at: string;
}

export interface NotificationRecipient {
  recipient_id: number;
  role: string;  // a UserRole value (schemas.NotificationRecipientCreate.role)
  display_name: string;
  email: string;
  phone: string;
  channels: NotificationChannel[];
  min_severity: NotificationSeverity;
  is_active: boolean;
}

export interface NotificationRecipientCreate {
  role: string;
  display_name: string;
  email: string;
  phone: string;
  channels: NotificationChannel[];
  min_severity?: NotificationSeverity;
  is_active?: boolean;
}

export interface NotificationRecipientUpdate {
  role?: string;
  display_name?: string;
  email?: string;
  phone?: string;
  channels?: NotificationChannel[];
  min_severity?: NotificationSeverity;
  is_active?: boolean;
}

export const previewNotifications = () =>
  api.get<NotificationPreview[]>("/notifications/preview").then((r) => r.data);
/** Sends only what wasn't sent yet (`force` re-sends everything) and returns the records
 * actually sent, each with its resulting `status`. */
export const dispatchNotifications = (force = false) =>
  api.post<NotificationPreview[]>("/notifications/dispatch", null, { params: { force } }).then((r) => r.data);
export const fetchNotificationLog = (limit = 200) =>
  api.get<NotificationLogEntry[]>("/notifications/log", { params: { limit } }).then((r) => r.data);
export const fetchNotificationRecipients = () =>
  api.get<NotificationRecipient[]>("/notifications/recipients").then((r) => r.data);
export const createNotificationRecipient = (payload: NotificationRecipientCreate) =>
  api.post<NotificationRecipient>("/notifications/recipients", payload).then((r) => r.data);
export const updateNotificationRecipient = (id: number, payload: NotificationRecipientUpdate) =>
  api.patch<NotificationRecipient>(`/notifications/recipients/${id}`, payload).then((r) => r.data);
export const deleteNotificationRecipient = (id: number) =>
  api.delete(`/notifications/recipients/${id}`).then(() => undefined);

// --- Integrations (simulated ERP/GIS/weather/economics feeds — see app/integrations/*.py) ---

export interface ErpBookValue {
  property_id: number;
  property_code: string;
  name: string;
  book_value: number;
  replacement_value: number;
  as_of: string;
  source_system: string;
  status: string;
}

export interface ErpClaimReceiptPosting {
  payment_id: number;
  claim_id: number;
  claim_number: string;
  property_code: string;
  payment_date: string;
  amount: number;
  payment_type: string;
  debit_account: string;
  credit_account: string;
  memo: string;
  status: string;
  posted_at: string | null;
}

export interface GisRiskLayer {
  property_id: number;
  property_code: string;
  name: string;
  latitude: number;
  longitude: number;
  flood_zone: string;
  flood_zone_description: string;
  climate_risk_index: number;
  internal_flood_risk_score: number | null;
  mismatch_with_internal_survey: boolean;
  source_system: string;
  as_of: string;
  status: string;
}

export interface WeatherAlert {
  property_id: number;
  property_code: string;
  name: string;
  latitude: number;
  longitude: number;
  alert_type: string;
  severity: string;
  as_of: string;
  issued_at: string;
  source_system: string;
  status: string;
}

export interface EconomicIndexSeries {
  as_of: string;
  base_date: string;
  construction_cost_index: number;
  cpi_index: number;
  source_system: string;
}

export interface ReplacementValueUpdate {
  property_id: number;
  property_code: string;
  name: string;
  current_replacement_value: number;
  suggested_replacement_value: number;
  drift_percent: number;
  baseline_date: string;
  as_of: string;
  recommended_for_revaluation: boolean;
  source_system: string;
}

export const fetchErpBookValues = () =>
  api.get<ErpBookValue[]>("/integrations/erp/book-values").then((r) => r.data);
export const postErpClaimReceipts = () =>
  api.post<ErpClaimReceiptPosting[]>("/integrations/erp/post-claim-receipts").then((r) => r.data);
export const fetchGisRiskLayers = () =>
  api.get<GisRiskLayer[]>("/integrations/gis/risk-layers").then((r) => r.data);
export const fetchWeatherAlerts = () =>
  api.get<WeatherAlert[]>("/integrations/weather/alerts").then((r) => r.data);
export const fetchEconomicIndexSeries = () =>
  api.get<EconomicIndexSeries>("/integrations/economics/index-series").then((r) => r.data);
export const fetchReplacementValueUpdates = (propertyId?: number) =>
  api
    .get<ReplacementValueUpdate[]>("/integrations/economics/replacement-value-updates", {
      params: propertyId != null ? { property_id: propertyId } : undefined,
    })
    .then((r) => r.data);

// --- Real external connectors (TODO_SPEC.md §12) ---

export interface BoiSeries {
  series: string;
  value: number | null;
  unit: string;
  status: string;
  source_system: string;
}

export interface BoiMarketData {
  as_of: string;
  series: BoiSeries[];
  source_system: string;
}

export const fetchBoiMarketData = () =>
  api.get<BoiMarketData>("/integrations/economics/boi-market-data").then((r) => r.data);

export interface HomeFrontAlert {
  category: string;
  title: string;
  areas: string[];
}

export interface HomeFrontAffectedProperty {
  property_id: number;
  property_code: string;
  name: string;
  region: string;
  matched_area: string;
}

export interface HomeFrontAlerts {
  status: string;
  alerts: HomeFrontAlert[];
  source_system: string;
  affected_properties: HomeFrontAffectedProperty[];
}

export const fetchHomeFrontAlerts = () =>
  api.get<HomeFrontAlerts>("/integrations/home-front/alerts").then((r) => r.data);

export interface ReverseGeocodeResult {
  status: string;
  address: string | null;
  source_system: string;
}

export const reverseGeocode = (latitude: number, longitude: number) =>
  api
    .get<ReverseGeocodeResult>("/integrations/gis/reverse-geocode", { params: { latitude, longitude } })
    .then((r) => r.data);

export interface HazmatSite {
  name: string;
  latitude: number;
  longitude: number;
  address: string | null;
}

export interface PropertyHazmatProximity {
  property_id: number;
  property_code: string;
  name: string;
  within_hazard_radius: boolean;
  distance_km: number | null;
  nearest_site: HazmatSite | null;
}

export const fetchPropertyHazmatProximity = (propertyId?: number) =>
  api
    .get<PropertyHazmatProximity[]>("/integrations/environmental/property-hazmat-proximity", {
      params: propertyId != null ? { property_id: propertyId } : undefined,
    })
    .then((r) => r.data);

// --- Internal Email System (TODO_SPEC.md "משימה 7", mirrors backend/app/schemas.py's
// Email* models — see routers/emails.py's module docstring for the endpoint contracts) ---

export type EmailFolder = "INBOX" | "ARCHIVE" | "TRASH" | "SPAM" | "SENT";
export type EmailRecipientType = "TO" | "CC" | "BCC";

export interface EmailAttachment {
  id: number;
  file_name: string;
  file_size: number;
  content_type: string;
}

export interface EmailRecipient {
  user: User;
  recipient_type: EmailRecipientType;
  is_read: boolean;
  folder: EmailFolder;
  /** TODO_SPEC.md "משימה 19" — first-read timestamp, or null if not read yet.
   * The backend redacts this to null on every recipient row except the
   * viewer's own unless the viewer is the email's sender (see
   * routers/emails.py's `_to_email_out` docstring) — so on a thread you sent,
   * every recipient's real `read_at` is visible here; on a thread you merely
   * received, only your own row's `read_at` is. */
  read_at: string | null;
}

/** TODO_SPEC.md "משימה 16" — a user-owned tag/custom folder. Mirrors
 * backend/app/schemas.py's LabelOut. */
export interface Label {
  id: number;
  name: string;
  color: string;
}

export interface Email {
  email_id: number;
  subject: string;
  body_html: string;
  created_at: string;
  status: string;
  thread_id: number | null;
  sender: User;
  recipients: EmailRecipient[];
  attachments: EmailAttachment[];
  /** Every Label tagged on this message's *thread* (always resolved off the
   * thread root regardless of which message this is — see
   * models.EmailLabel's docstring on the backend). */
  labels: Label[];
  /** TODO_SPEC.md "משימה 19" step 2 — whether the sender checked "בקש אישור
   * קריאה" when sending this message. Gates the receipt UI only (the
   * double-checkmark icon / tooltip / recipient-breakdown popover) — the
   * backend tracks `read_at` on every recipient regardless of this flag. */
  read_receipt_requested: boolean;
  /** TODO_SPEC.md "משימה 20" step 3 — true only for a message created by the
   * backend's notifications->internal-email bridge (services/notifications.py),
   * e.g. a home-front alert or a critical-incident ticket. Optional (rather than
   * required) purely so older test fixtures/mocks built before this field existed
   * keep compiling — a real API response always includes it (backend default
   * False). Emails.tsx renders a small "התראת מערכת" chip when this is true. */
  is_system_email?: boolean;
}

export interface EmailThread {
  root: Email;
  messages: Email[];
}

/** One row of GET /api/emails — deliberately lighter than `Email` (mirrors
 * EmailListItemOut on the backend): no `body_html`, `recipients`, or
 * `attachments`, so the inbox table can show sender/subject/date/read-state
 * but not a body excerpt without an extra per-row fetch. */
export interface EmailListItem {
  email_id: number;
  subject: string;
  created_at: string;
  sender: User;
  thread_id: number | null;
  is_read: boolean;
  folder: EmailFolder;
  /** TODO_SPEC.md "משימה 16" — same thread-resolved label list as `Email.labels`. */
  labels: Label[];
  /** TODO_SPEC.md "משימה 20" step 3 — same system-email marker as `Email.is_system_email`. */
  is_system_email?: boolean;
}

export interface EmailCreate {
  to: number[];
  cc?: number[];
  bcc?: number[];
  subject: string;
  body_html: string;
  in_reply_to?: number | null;
  /** TODO_SPEC.md "משימה 19" step 2 — the compose-time "בקש אישור קריאה"
   * checkbox. Omitted (backend defaults to false) when unchecked. */
  read_receipt_requested?: boolean;
}

/** `q` (TODO_SPEC.md "משימה 10" step 4) is an optional free-text search over
 * subject/body/sender-name, mirrored from GET /api/emails' own `q` query param
 * (routers/emails.py) — omitted entirely (not sent as an empty string) when blank,
 * same convention `params` already gets from axios dropping `undefined` values.
 * `labelId` (TODO_SPEC.md "משימה 16" step 5) narrows the same folder/search-scoped
 * list further — it composes with `folder`/`q`, never replaces them (see
 * services/email.list_emails_for_user's docstring on the backend). */
export const fetchEmails = (folder: EmailFolder = "INBOX", skip = 0, limit = 50, q?: string, labelId?: number | null) =>
  api
    .get<EmailListItem[]>("/emails", { params: { folder, skip, limit, q: q || undefined, label_id: labelId ?? undefined } })
    .then((r) => r.data);
export const fetchEmailThread = (emailId: number) =>
  api.get<EmailThread>(`/emails/${emailId}`).then((r) => r.data);
export const sendEmail = (payload: EmailCreate) =>
  api.post<Email>("/emails", payload).then((r) => r.data);
export const markEmailRead = (emailId: number, isRead: boolean) =>
  api.patch<EmailRecipient>(`/emails/${emailId}/read`, { is_read: isRead }).then((r) => r.data);
export const moveEmailToFolder = (emailId: number, folder: EmailFolder) =>
  api.patch<EmailRecipient>(`/emails/${emailId}/folder`, { folder }).then((r) => r.data);
export const uploadEmailAttachments = (emailId: number, files: File[]) => {
  const form = new FormData();
  files.forEach((file) => form.append("files", file));
  return api
    .post<EmailAttachment[]>(`/emails/${emailId}/attachments`, form, {
      headers: { "Content-Type": "multipart/form-data" },
    })
    .then((r) => r.data);
};
// Reuses the existing `SignedUrl` interface above — SignedUrlOut's shape (url/
// download_url/storage_key/expires_at) is identical for every entity type.
export const fetchEmailAttachmentSignedUrl = (attachmentId: number) =>
  api.get<SignedUrl>(`/emails/attachments/${attachmentId}/signed-url`).then((r) => r.data);

// --- Read receipts (TODO_SPEC.md "משימה 19", mirrors backend/app/schemas.py's
// EmailTrackingOut/EmailTrackingRecipientOut). GET /{id}/tracking is
// sender-only — routers/emails.py 404s (not 403) for any other caller, same
// non-disclosure convention as every other per-email endpoint. ---

export interface EmailTrackingRecipient {
  user: User;
  recipient_type: EmailRecipientType;
  read_at: string | null;
}

export interface EmailTracking {
  email_id: number;
  read_receipt_requested: boolean;
  recipients: EmailTrackingRecipient[];
}

export const fetchEmailTracking = (emailId: number) =>
  api.get<EmailTracking>(`/emails/${emailId}/tracking`).then((r) => r.data);

// --- AI thread summarize/suggest-reply (TODO_SPEC.md "משימה 15", mirrors
// backend/app/routers/emails.py's EmailSummaryOut/EmailReplySuggestionOut).
// `emailId` may be any message id in the thread — the backend resolves it to
// the thread root itself, same as GET /emails/{id}. Like every /api/ai/*
// call, a 503 response means the backend has no ANTHROPIC_API_KEY configured
// (CLAUDE.md's documented graceful-degradation pattern) — callers should
// show a friendly message rather than a raw error for that status, same
// convention as CopilotWidget.tsx's askQuestion error handling. ---

export interface EmailSummary {
  summary: string;
}

export interface EmailReplySuggestion {
  draft: string;
}

export const summarizeEmailThread = (emailId: number) =>
  api.post<EmailSummary>(`/emails/${emailId}/summarize`).then((r) => r.data);
export const suggestEmailReply = (emailId: number) =>
  api.post<EmailReplySuggestion>(`/emails/${emailId}/suggest-reply`).then((r) => r.data);

// --- Scheduled send (TODO_SPEC.md "משימה 13", server-side half — mirrors
// backend/app/schemas.py's EmailScheduleCreate/EmailScheduleOut; see
// routers/emails.py's module docstring for the endpoint contracts. Client-side
// undo-send, the other half of this task, has no API surface at all — see
// EmailComposeModal.tsx.) ---

export interface EmailScheduleCreate {
  to: number[];
  cc?: number[];
  bcc?: number[];
  subject: string;
  body_html: string;
  in_reply_to?: number | null;
  /** ISO 8601 with an explicit UTC offset — build via `new Date(...).toISOString()`,
   * never a bare `datetime-local` input value (which carries no timezone and would
   * be misinterpreted by the backend). Must be strictly in the future or the
   * backend 422s (schemas.EmailScheduleCreate's own validator). */
  scheduled_for: string;
}

/** A still-pending scheduled email (status is always "SCHEDULED" for anything
 * this shape represents — GET /api/emails/scheduled never returns an
 * already-sent one). `to`/`cc`/`bcc` are resolved User objects, not just ids —
 * see schemas.EmailScheduleOut's docstring for why (no Email_Recipients rows
 * exist yet to read them from). */
export interface EmailScheduleOut {
  email_id: number;
  subject: string;
  body_html: string;
  created_at: string;
  scheduled_for: string;
  status: string;
  to: User[];
  cc: User[];
  bcc: User[];
}

export const scheduleEmail = (payload: EmailScheduleCreate) =>
  api.post<EmailScheduleOut>("/emails/schedule", payload).then((r) => r.data);
export const fetchScheduledEmails = () => api.get<EmailScheduleOut[]>("/emails/scheduled").then((r) => r.data);
export const cancelScheduledEmail = (emailId: number) =>
  api.delete(`/emails/cancel-schedule/${emailId}`).then(() => undefined);

// --- Contextual entity linking (TODO_SPEC.md "משימה 11", mirrors backend/app/schemas.py's
// EntityEmail* schemas — see routers/emails.py's link_email_to_entity / routers/incidents.py
// (claims.py/properties.py)'s list_*_emails module docstrings for the endpoint contracts) ---

// Deliberately narrower than DocumentEntityType above (no "POLICY") — mirrors
// schemas.EntityEmailEntityType / models.EntityEmail's docstring.
export type EntityEmailEntityType = "INCIDENT" | "CLAIM" | "PROPERTY";

export interface EntityEmailLink {
  id: number;
  email_id: number; // always the thread's root email_id
  entity_type: EntityEmailEntityType;
  entity_id: number;
  linked_by: number;
  linked_at: string;
  auto_linked: boolean;
}

/** One row of GET /api/{incidents|claims|properties}/{id}/emails — a linked
 * thread's summary plus the link's own metadata. Click through to /emails
 * (with `email_id`) to read the actual thread. */
export interface EntityLinkedEmail {
  email_id: number;
  subject: string;
  created_at: string;
  sender: User;
  linked_by: User;
  linked_at: string;
  auto_linked: boolean;
}

export const linkEmailToEntity = (emailId: number, entityType: EntityEmailEntityType, entityId: number) =>
  api
    .post<EntityEmailLink>(`/emails/${emailId}/link`, { entity_type: entityType, entity_id: entityId })
    .then((r) => r.data);

const ENTITY_EMAILS_PATH: Record<EntityEmailEntityType, string> = {
  INCIDENT: "incidents",
  CLAIM: "claims",
  PROPERTY: "properties",
};

export const fetchEntityEmails = (entityType: EntityEmailEntityType, entityId: number) =>
  api.get<EntityLinkedEmail[]>(`/${ENTITY_EMAILS_PATH[entityType]}/${entityId}/emails`).then((r) => r.data);

// --- Email Templates (TODO_SPEC.md "משימה 12", mirrors backend/app/schemas.py's
// EmailTemplate* schemas — see routers/email_templates.py's module docstring for
// the endpoint contracts and the client-side variable-substitution rationale) ---

export interface EmailTemplate {
  id: number;
  name: string;
  subject_template: string;
  body_template: string;
  created_by: number | null;
  created_at: string;
}

export interface EmailTemplateCreate {
  name: string;
  subject_template: string;
  body_template: string;
}

export interface EmailTemplateUpdate {
  name?: string;
  subject_template?: string;
  body_template?: string;
}

// GET is open to any authenticated role (everyone composes email); create/
// update/delete are ADMIN-only server-side (routers/email_templates.py).
export const fetchEmailTemplates = () => api.get<EmailTemplate[]>("/email-templates").then((r) => r.data);
export const createEmailTemplate = (payload: EmailTemplateCreate) =>
  api.post<EmailTemplate>("/email-templates", payload).then((r) => r.data);
export const updateEmailTemplate = (id: number, payload: EmailTemplateUpdate) =>
  api.patch<EmailTemplate>(`/email-templates/${id}`, payload).then((r) => r.data);
export const deleteEmailTemplate = (id: number) => api.delete(`/email-templates/${id}`).then(() => undefined);

// --- Custom Folders / Labels (TODO_SPEC.md "משימה 16", mirrors backend/app/schemas.py's
// Label*/EmailLabel* schemas — see routers/labels.py's and routers/emails.py's module
// docstrings for the endpoint contracts. `Label` itself is declared above, alongside
// `Email`/`EmailListItem`, since both embed `labels: Label[]`.) ---

export interface LabelCreate {
  name: string;
  color: string;
}

// GET/POST/DELETE /api/folders — the spec's own literal path (routers/labels.py),
// scoped server-side to the signed-in user's own labels.
export const fetchLabels = () => api.get<Label[]>("/folders").then((r) => r.data);
export const createLabel = (payload: LabelCreate) => api.post<Label>("/folders", payload).then((r) => r.data);
export const deleteLabel = (id: number) => api.delete(`/folders/${id}`).then(() => undefined);

/** Response for POST /emails/{id}/tags — mirrors schemas.EmailLabelOut. */
export interface EmailLabelLink {
  id: number;
  email_id: number; // always the thread's root email_id
  label: Label;
}

export const addLabelToEmail = (emailId: number, labelId: number) =>
  api.post<EmailLabelLink>(`/emails/${emailId}/tags`, { label_id: labelId }).then((r) => r.data);
export const removeLabelFromEmail = (emailId: number, labelId: number) =>
  api.delete(`/emails/${emailId}/tags/${labelId}`).then(() => undefined);

// --- Email Rules / Filters (TODO_SPEC.md "משימה 17", mirrors backend/app/schemas.py's
// EmailRule* schemas — see routers/email_rules.py's module docstring for the endpoint
// contracts and services/email_rules.py for how conditions/actions are matched/applied
// server-side once a rule is saved. ---

export type EmailRuleConditionField = "subject" | "sender" | "body";
export type EmailRuleConditionOperator = "contains" | "equals";

export interface EmailRuleCondition {
  field: EmailRuleConditionField;
  operator: EmailRuleConditionOperator;
  value: string;
}

export type EmailRuleActionType = "add_label" | "move_to_folder" | "mark_as_read";

/** `value` is action-specific: a Label.id (as a string) for `add_label`, one of
 * `EmailFolder`'s values for `move_to_folder` ("TRASH" doubles as "move straight
 * to trash", no separate action type), and unused/omitted for `mark_as_read`. */
export interface EmailRuleAction {
  type: EmailRuleActionType;
  value?: string | null;
}

export interface EmailRuleCreate {
  name: string;
  conditions: EmailRuleCondition[];
  actions: EmailRuleAction[];
  is_active?: boolean;
}

export interface EmailRule {
  id: number;
  user_id: number;
  name: string;
  conditions: EmailRuleCondition[];
  actions: EmailRuleAction[];
  is_active: boolean;
  created_at: string;
}

// GET/POST/DELETE /api/rules — the spec's own literal path (routers/email_rules.py),
// scoped server-side to the signed-in user's own rules.
export const fetchEmailRules = () => api.get<EmailRule[]>("/rules").then((r) => r.data);
export const createEmailRule = (payload: EmailRuleCreate) => api.post<EmailRule>("/rules", payload).then((r) => r.data);
export const deleteEmailRule = (id: number) => api.delete(`/rules/${id}`).then(() => undefined);
