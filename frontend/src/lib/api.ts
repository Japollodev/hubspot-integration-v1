/** Typed fetch wrapper. All backend calls go through here so errors are handled uniformly. */

import type { AIProvider, StoredKey } from './openaiKey';

export const API_BASE = import.meta.env.VITE_API_BASE ?? '/api';

export interface ApiErrorBody {
  code: string;
  message: string;
  details?: unknown;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details?: unknown;

  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.name = 'ApiError';
    this.status = status;
    this.code = body.code;
    this.details = body.details;
  }
}

function isErrorEnvelope(value: unknown): value is { error: ApiErrorBody } {
  return (
    typeof value === 'object' &&
    value !== null &&
    'error' in value &&
    typeof (value as { error: unknown }).error === 'object'
  );
}

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { Accept: 'application/json', ...init?.headers },
  });

  const contentType = res.headers.get('content-type') ?? '';
  const body: unknown = contentType.includes('application/json') ? await res.json() : null;

  if (!res.ok) {
    throw new ApiError(
      res.status,
      isErrorEnvelope(body) ? body.error : { code: 'http_error', message: res.statusText },
    );
  }
  return body as T;
}

export interface HealthResponse {
  status: 'ok';
  version: string;
}

export const getHealth = (signal?: AbortSignal) => apiFetch<HealthResponse>('/health', { signal });

/** Mirrors backend/app/schemas/uploads.py. */
export type HubSpotStatus = 'pending' | 'uploaded' | 'failed' | 'skipped';

export type Legibility = 'clear' | 'partial' | 'unreadable' | 'absent';

/** What the extractor saw for one field, kept for review. */
export interface FieldEvidence {
  legibility: Legibility;
  source_text: string | null;
  note: string | null;
}

export type ContactFieldName =
  'first_name' | 'last_name' | 'email' | 'phone' | 'job_title' | 'website';

/** What was uploaded (Step 5c). Handwritten notes are always reviewed before saving. */
export type SourceKind = 'business_card' | 'handwritten_notes' | 'unknown';

/** Extracted contact. null = absent or unreadable on the card (see `evidence` for why). */
export interface ContactFields {
  extractor: string;
  status: 'succeeded' | 'failed';
  model: string | null;
  error_code: string | null;
  error: string | null;
  evidence: Partial<Record<ContactFieldName | 'notes', FieldEvidence>>;
  /** null on uploads from before Step 5c. */
  source_kind: SourceKind | null;
  /** Handwritten notes transcribed verbatim, one point per line. null for business cards. */
  notes: string | null;
  first_name: string | null;
  last_name: string | null;
  email: string | null;
  phone: string | null;
  job_title: string | null;
  website: string | null;
}

export type ContactLookupStatus = 'matched' | 'no_match' | 'not_checked' | 'failed';

export interface ContactLookupResult {
  status: ContactLookupStatus;
  email: string | null;
  contact_id: string | null;
  record_url: string | null;
  reason: string | null;
}

export type ContactSaveStatus =
  | 'pending'
  | 'created'
  | 'updated'
  | 'unchanged'
  | 'needs_review'
  | 'blocked'
  | 'failed'
  | 'skipped';

export interface ContactSaveResult {
  status: ContactSaveStatus;
  contact_id: string | null;
  record_url: string | null;
  filled_fields: string[];
  /** Only the uploaded value: HubSpot's value isn't sent until the API has authentication. */
  conflicts: Record<string, { extracted: string }>;
  note_id: string | null;
  /** True when note_id is an earlier upload's note (same photo): this save added no note. */
  note_reused: boolean;
  /** Plain text of the note as sent (Step 6 PDF). null on saves from before Step 6. */
  note_text: string | null;
  reason: string | null;
  /** Values the user changed on the review page (Step 5c). */
  corrections: Record<string, { extracted: string | null; confirmed: string | null }>;
}

export interface UploadResponse {
  id: string;
  /** ISO timestamp of when the upload was stored. */
  uploaded_at: string | null;
  filename: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  hubspot: {
    status: HubSpotStatus;
    file_id: string | null;
    url: string | null;
    error: string | null;
  };
  crm: ContactLookupResult | null;
  save: ContactSaveResult | null;
  contact: ContactFields | null;
}

/** GET /api/uploads/:id — the stored upload and contact, read back from Postgres. */
export const getUpload = (id: string, signal?: AbortSignal) =>
  apiFetch<UploadResponse>(`/uploads/${encodeURIComponent(id)}`, { signal });

/** GET /api/uploads/:id/photo — the stored photo, shown next to the fields on the review page. */
export const uploadPhotoUrl = (id: string) => `${API_BASE}/uploads/${encodeURIComponent(id)}/photo`;

/** Step 6: the PDF summary, built on request from the same data as the page. */
export const summaryPdfUrl = (id: string) =>
  `${API_BASE}/uploads/${encodeURIComponent(id)}/summary.pdf`;

/** The values a person confirms on the review page (Step 5c). Empty string = blank. */
export interface ReviewValues {
  first_name: string;
  last_name: string;
  email: string;
  phone: string;
  job_title: string;
  website: string;
  notes: string;
}

export type ReviewFieldName = keyof ReviewValues;

/** POST /api/uploads/:id/save — 422 `invalid_review` names each bad field in details.fields. */
export const saveReviewedUpload = (id: string, values: ReviewValues, signal?: AbortSignal) =>
  apiFetch<UploadResponse>(`/uploads/${encodeURIComponent(id)}/save`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(values),
    signal,
  });

/** POST /api/uploads/:id/discard — marks the upload skipped; nothing is written to HubSpot. */
export const discardUpload = (id: string, signal?: AbortSignal) =>
  apiFetch<UploadResponse>(`/uploads/${encodeURIComponent(id)}/discard`, {
    method: 'POST',
    signal,
  });

/** Per-field messages from a 422 `invalid_review` response, or null for any other error. */
export function reviewFieldErrors(err: unknown): Partial<Record<ReviewFieldName, string>> | null {
  if (!(err instanceof ApiError) || err.code !== 'invalid_review') return null;
  const details = err.details as { fields?: Partial<Record<ReviewFieldName, string>> } | undefined;
  return details?.fields ?? null;
}

/** Headers carrying the user's own key (bring-your-own-key), one per provider. */
export const OPENAI_KEY_HEADER = 'X-OpenAI-Key';
export const OPENROUTER_KEY_HEADER = 'X-OpenRouter-Key';
const KEY_HEADERS: Record<AIProvider, string> = {
  openai: OPENAI_KEY_HEADER,
  openrouter: OPENROUTER_KEY_HEADER,
};

/** Error codes meaning "the user must (re-)enter their key" (OpenAI or OpenRouter). */
export const OPENAI_KEY_ERRORS = new Set(['openai_key_missing', 'openai_key_invalid']);

function keyHeaders(apiKey?: StoredKey | null): Record<string, string> {
  return apiKey ? { [KEY_HEADERS[apiKey.provider]]: apiKey.key } : {};
}

/**
 * POST /api/uploads. No Content-Type header: the browser adds the multipart boundary.
 * `apiKey` is the user's OpenAI or OpenRouter key; omit it only when the server has a dev key.
 */
export function uploadPhoto(file: File, signal?: AbortSignal, apiKey?: StoredKey | null) {
  const body = new FormData();
  body.append('file', file);
  return apiFetch<UploadResponse>('/uploads', {
    method: 'POST',
    body,
    signal,
    headers: keyHeaders(apiKey),
  });
}

export interface OpenAIStatus {
  /** True when the server has a dev-only key it will use if the browser sends none. */
  server_key_available: boolean;
  /** Model used with an OpenAI key. */
  model: string;
  /** Model used with an OpenRouter key ("author/slug"). */
  openrouter_model: string;
}

export const getOpenAIStatus = (signal?: AbortSignal) =>
  apiFetch<OpenAIStatus>('/openai/status', { signal });

export interface VerifyResult {
  valid: boolean;
  message: string | null;
}

/**
 * POST /api/openai/verify or /api/openrouter/verify — checks the key works and can use the
 * configured model. No tokens are billed.
 */
export const verifyApiKey = (apiKey: StoredKey, signal?: AbortSignal) =>
  apiFetch<VerifyResult>(`/${apiKey.provider}/verify`, {
    method: 'POST',
    headers: keyHeaders(apiKey),
    signal,
  });

export const verifyOpenAIKey = (key: string, signal?: AbortSignal) =>
  verifyApiKey({ provider: 'openai', key }, signal);
