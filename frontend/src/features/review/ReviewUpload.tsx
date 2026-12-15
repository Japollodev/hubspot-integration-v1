import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  ApiError,
  discardUpload,
  reviewFieldErrors,
  saveReviewedUpload,
  uploadPhotoUrl,
  type ContactFieldName,
  type ReviewFieldName,
  type ReviewValues,
  type UploadResponse,
} from '../../lib/api';
import { evidenceText, isUnclear, sourceKindLabel } from '../upload/evidence';

/**
 * Step 5c review page: the photo on the left, editable fields and notes on the right.
 * Handwritten uploads are never saved automatically; a person confirms them here first.
 * Step 7 reuses this page for other uploads that need review.
 */

const FIELDS: { name: ContactFieldName; label: string; type?: string; required?: boolean }[] = [
  { name: 'first_name', label: 'First name' },
  { name: 'last_name', label: 'Last name' },
  { name: 'email', label: 'Email', type: 'email', required: true },
  { name: 'phone', label: 'Phone', type: 'tel', required: true },
  { name: 'job_title', label: 'Job title' },
  { name: 'website', label: 'Website' },
];

/**
 * The extracted values, with any corrections from an earlier attempt on top, so trying again
 * after a failed save doesn't mean retyping (the server keeps them in `save.corrections`).
 */
function initialValues(upload: UploadResponse): ReviewValues {
  const c = upload.contact;
  const corrected = upload.save?.corrections ?? {};
  const pick = (name: ReviewFieldName, extracted: string | null | undefined) => {
    const fix = corrected[name];
    return (fix ? fix.confirmed : extracted) ?? '';
  };
  return {
    first_name: pick('first_name', c?.first_name),
    last_name: pick('last_name', c?.last_name),
    email: pick('email', c?.email),
    phone: pick('phone', c?.phone),
    job_title: pick('job_title', c?.job_title),
    website: pick('website', c?.website),
    notes: pick('notes', c?.notes),
  };
}

type Errors = Partial<Record<ReviewFieldName, string>>;

export function ReviewUpload({
  upload,
  onDone,
  onCancel,
}: {
  upload: UploadResponse;
  /** Called with the stored result after Save or Discard. */
  onDone: (result: UploadResponse) => void;
  onCancel: () => void;
}) {
  const [values, setValues] = useState<ReviewValues>(() => initialValues(upload));
  const [errors, setErrors] = useState<Errors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  useEffect(() => () => abortRef.current?.abort(), []);

  const evidence = upload.contact?.evidence ?? {};
  const missingRequired = !values.email.trim() || !values.phone.trim();
  const kind = upload.contact?.source_kind;
  // Back here after a failed save: Discard is hidden, because the failed attempt may have
  // reached HubSpot and Step 8 finds those by their `failed` status.
  const retry = upload.save?.status === 'failed';

  function set(name: ReviewFieldName, value: string) {
    setValues((v) => ({ ...v, [name]: value }));
    setErrors((prev) => {
      const next = { ...prev };
      delete next[name];
      return next;
    });
  }

  async function run(action: (signal: AbortSignal) => Promise<UploadResponse>) {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setBusy(true);
    setFormError(null);
    try {
      onDone(await action(controller.signal));
    } catch (err) {
      if (controller.signal.aborted) return;
      const fieldErrors = reviewFieldErrors(err);
      if (fieldErrors) setErrors(fieldErrors);
      setFormError(err instanceof ApiError ? err.message : 'Save failed. Check your connection.');
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (missingRequired) return;
    void run((signal) => saveReviewedUpload(upload.id, values, signal));
  }

  return (
    <section
      aria-label="Review upload"
      className="space-y-4 rounded-lg border border-slate-200 bg-white p-6 shadow-sm"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold">Review before saving</h2>
        <p className="text-xs text-slate-500">
          {kind ? sourceKindLabel[kind] : 'Upload'} · {upload.filename}
        </p>
      </div>
      <p className="text-xs text-slate-600">
        Check each field against the photo. Nothing is written to HubSpot until you save.
      </p>
      {retry && (
        <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800">
          The last save failed{upload.save?.reason ? `: ${upload.save.reason}` : ''}. The email is
          locked because HubSpot may have received the previous save.
        </p>
      )}

      <div className="grid gap-6 md:grid-cols-2">
        <img
          src={uploadPhotoUrl(upload.id)}
          alt="Uploaded photo"
          className="max-h-128 w-full rounded-md border border-slate-200 object-contain"
        />

        <form onSubmit={onSubmit} noValidate className="space-y-3">
          {FIELDS.map(({ name, label, type, required }) => {
            const ev = evidence[name];
            const unclear = isUnclear(ev);
            const error = errors[name];
            const hintId = `${name}-hint`;
            const errorId = `${name}-error`;
            return (
              <div key={name}>
                <label htmlFor={`review-${name}`} className="block text-xs font-medium">
                  {label}
                  {required && <span className="text-red-700"> *</span>}
                </label>
                <input
                  id={`review-${name}`}
                  name={name}
                  type={type ?? 'text'}
                  value={values[name]}
                  onChange={(e) => set(name, e.target.value)}
                  readOnly={retry && name === 'email'}
                  disabled={busy}
                  aria-invalid={error ? true : undefined}
                  aria-describedby={
                    [unclear ? hintId : null, error ? errorId : null].filter(Boolean).join(' ') ||
                    undefined
                  }
                  data-unclear={unclear || undefined}
                  className={`mt-1 block w-full rounded-md border px-3 py-1.5 text-sm ${
                    error
                      ? 'border-red-500'
                      : unclear
                        ? 'border-amber-500 bg-amber-50'
                        : 'border-slate-300'
                  }`}
                />
                {unclear && ev && (
                  <p id={hintId} className="mt-0.5 text-xs text-amber-800">
                    {evidenceText(ev)}
                  </p>
                )}
                {error && (
                  <p id={errorId} className="mt-0.5 text-xs text-red-700">
                    {error}
                  </p>
                )}
              </div>
            );
          })}

          <div>
            <label htmlFor="review-notes" className="block text-xs font-medium">
              Notes
            </label>
            <textarea
              id="review-notes"
              name="notes"
              rows={6}
              value={values.notes}
              onChange={(e) => set('notes', e.target.value)}
              disabled={busy}
              aria-describedby={isUnclear(evidence.notes) ? 'notes-hint' : undefined}
              className={`mt-1 block w-full rounded-md border px-3 py-1.5 text-sm ${
                isUnclear(evidence.notes) ? 'border-amber-500 bg-amber-50' : 'border-slate-300'
              }`}
            />
            {isUnclear(evidence.notes) && (
              <p id="notes-hint" className="mt-0.5 text-xs text-amber-800">
                Some words were unreadable and are marked [illegible]. One point per line.
              </p>
            )}
            {errors.notes && <p className="mt-0.5 text-xs text-red-700">{errors.notes}</p>}
          </div>

          {formError && (
            <p role="alert" className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">
              {formError}
            </p>
          )}
          {missingRequired && (
            <p className="text-xs text-slate-600">Enter an email and a phone number to save.</p>
          )}

          <div className="flex flex-wrap gap-2 pt-1">
            <button
              type="submit"
              disabled={busy || missingRequired}
              className="rounded-md bg-brand px-4 py-2 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy ? 'Saving…' : 'Save to HubSpot'}
            </button>
            {!retry && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void run((signal) => discardUpload(upload.id, signal))}
                className="rounded-md border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 disabled:opacity-50"
              >
                Discard
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={onCancel}
              className="px-2 py-2 text-sm text-slate-600 underline disabled:opacity-50"
            >
              Back
            </button>
          </div>
        </form>
      </div>
    </section>
  );
}
