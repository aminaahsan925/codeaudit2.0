export { apiClient, apiRequest, DEFAULT_TIMEOUT_MS } from "./client";
export type { RequestOptions } from "./client";
export { ApiError, isApiError } from "./errors";
export type { ApiErrorCode } from "./errors";
export { getHealth } from "./health";
export type { Health } from "./health";
export {
  demoLogin,
  getMe,
  getProviders,
  googleLoginUrl,
  logout,
} from "./auth";
export type {
  MeResponse,
  ProvidersResponse,
  SessionResponse,
  UserResponse,
} from "./auth";
export { checkDomainVerification, requestDomainVerification } from "./domains";
export type { DomainVerificationStatus, DomainVerificationTicket } from "./domains";
export { createRun, getRun, rerunRun, CREATE_RUN_TIMEOUT_MS } from "./runs";
export { listRuns } from "./runs-list";
export type {
  AuditRun,
  AuditRunStatus,
  CreateRunInput,
  RerunRequest,
} from "./runs";
export {
  getReport,
  getSharedReport,
  reportPdfUrl,
  sharedReportPath,
} from "./reports";
export type {
  AIVerdict,
  AIVerdictLabel,
  Confidence,
  Evidence,
  Finding,
  FindingCategory,
  FindingEngine,
  FindingStatus,
  HttpEvidence,
  JourneyStepView,
  Report,
  TraceStep,
} from "./reports";
