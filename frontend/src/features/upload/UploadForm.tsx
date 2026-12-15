import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import {
  ApiError,
  getOpenAIStatus,
  OPENAI_KEY_ERRORS,
  uploadPhoto,
  type ContactLookupResult,
  type ContactSaveResult,
  type HubSpotStatus,
  type UploadResponse,
} from '../../lib/api';
import { formatBytes } from '../../lib/format';
import {
  clearOpenAIKey,
  getStoredKey,
  maskKey,
  PROVIDER_LABELS,
  type StoredKey,
} from '../../lib/openaiKey';
import { Toast } from '../../components/Toast';
import { OpenAIKeyForm } from '../openai/OpenAIKeyForm';
import { awaitsReview, canRetryReview, noteText, savedMessage } from '../review/messages';
import { ReviewUpload } from '../review/ReviewUpload';
import { ContactCard } from './ContactCard';

/** Keep in sync with MAX_UPLOAD_MB on the server; the server check is authoritative. */
export const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
const ACCEPT = 'image/jpeg,image/png,image/webp,image/heic,image/heif';

type State =
  | { kind: 'idle' }
  | { kind: 'uploading' }
  | { kind: 'done'; result: UploadResponse }
  | { kind: 'error'; message: string };

const hubspotLabel: Record<HubSpotStatus, { text: string; className: string }> = {
  uploaded: { text: 'Saved to HubSpot', className: 'bg-emerald-100 text-emerald-800' },
  skipped: { text: 'HubSpot skipped (no token)', className: 'bg-slate-100 text-slate-700' },
  failed: { text: 'HubSpot upload failed', className: 'bg-amber-100 text-amber-800' },
  pending: { text: 'HubSpot pending', className: 'bg-slate-100 text-slate-700' },
};

export function UploadForm() {
  const [file, setFile] = useState<File | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [state, setState] = useState<State>({ kind: 'idle' });
  // Step 5c: the review page for an upload that is held for a person to confirm.
  const [reviewing, setReviewing] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const closeToast = useCallback(() => setToast(null), []);
  const abortRef = useRef<AbortController | null>(null);
  const previewRef = useRef<string | null>(null);

  // Bring-your-own-key: the user's OpenAI or OpenRouter key (browser storage) or, in dev, the
  // server's fallback key.
  const [apiKey, setApiKey] = useState<StoredKey | null>(() => getStoredKey());
  // Provider the user last used, so a "please re-enter" prompt opens on the same tab.
  const [lastProvider, setLastProvider] = useState(apiKey?.provider ?? 'openai');
  const [serverKey, setServerKey] = useState(false);
  // Set when the user must (re-)enter a key; holds the reason shown above the form.
  const [keyPrompt, setKeyPrompt] = useState<{ message: string | null } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    getOpenAIStatus(controller.signal)
      .then((status) => setServerKey(Boolean(status.server_key_available)))
      .catch(() => setServerKey(false));
    return () => controller.abort();
  }, []);

  const needsKey = keyPrompt !== null || (!apiKey && !serverKey);

  function onKeySaved(key: StoredKey) {
    setApiKey(key);
    setLastProvider(key.provider);
    setKeyPrompt(null);
  }

  function forgetKey() {
    clearOpenAIKey();
    setApiKey(null);
  }

  // On unmount: cancel any in-flight upload and free the preview object URL.
  useEffect(
    () => () => {
      abortRef.current?.abort();
      if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    },
    [],
  );

  function replacePreview(next: File | null) {
    if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    previewRef.current = next ? URL.createObjectURL(next) : null;
    setPreviewUrl(previewRef.current);
  }

  function onReviewed(result: UploadResponse) {
    setState({ kind: 'done', result });
    setReviewing(false);
    setToast(savedMessage(result));
  }

  function onFileChange(selected: File | null) {
    setState({ kind: 'idle' });
    setReviewing(false);
    if (selected && selected.size > MAX_UPLOAD_BYTES) {
      setFile(null);
      replacePreview(null);
      setState({
        kind: 'error',
        message: `File is larger than the ${MAX_UPLOAD_BYTES / 1024 / 1024} MB limit.`,
      });
      return;
    }
    setFile(selected);
    replacePreview(selected);
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!file) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setState({ kind: 'uploading' });
    setReviewing(false);
    try {
      const result = await uploadPhoto(file, controller.signal, apiKey);
      setState({ kind: 'done', result });
    } catch (err) {
      if (controller.signal.aborted) return;
      if (err instanceof ApiError && OPENAI_KEY_ERRORS.has(err.code)) {
        // Missing or rejected key: drop it and ask again. The selected file is kept,
        // so the user just presses Upload after saving a key.
        forgetKey();
        setKeyPrompt({ message: err.message });
        setState({ kind: 'idle' });
        return;
      }
      const message =
        err instanceof ApiError ? err.message : 'Upload failed. Check your connection.';
      setState({ kind: 'error', message });
    }
  }

  const uploading = state.kind === 'uploading';

  return (
    <section className="space-y-6">
      {needsKey ? (
        <OpenAIKeyForm
          message={keyPrompt?.message}
          initialProvider={lastProvider}
          onSaved={onKeySaved}
          onCancel={keyPrompt && (apiKey || serverKey) ? () => setKeyPrompt(null) : undefined}
        />
      ) : (
        <KeyStatus
          apiKey={apiKey}
          onChange={() => setKeyPrompt({ message: null })}
          onForget={forgetKey}
        />
      )}

      <form
        onSubmit={onSubmit}
        className="space-y-4 rounded-lg border border-slate-200 bg-white p-6 shadow-sm"
      >
        <div>
          <label htmlFor="photo" className="block text-sm font-medium">
            Business card photo
          </label>
          <p className="text-xs text-slate-500">JPEG, PNG, WebP or HEIC, up to 10 MB.</p>
        </div>
        <input
          id="photo"
          name="file"
          type="file"
          accept={ACCEPT}
          disabled={uploading}
          onChange={(e) => onFileChange(e.target.files?.[0] ?? null)}
          className="block w-full text-sm file:mr-4 file:rounded-md file:border-0 file:bg-slate-100 file:px-4 file:py-2 file:text-sm file:font-medium hover:file:bg-slate-200"
        />
        {previewUrl && (
          <img
            src={previewUrl}
            alt="Selected photo preview"
            className="max-h-64 rounded-md border border-slate-200 object-contain"
          />
        )}
        <button
          type="submit"
          disabled={!file || uploading}
          className="rounded-md bg-brand px-4 py-2 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50"
        >
          {uploading ? 'Uploading…' : 'Upload'}
        </button>
      </form>

      {state.kind === 'error' && (
        <p role="alert" className="rounded-md bg-red-50 px-4 py-3 text-sm text-red-800">
          {state.message}
        </p>
      )}

      {state.kind === 'done' &&
        (reviewing ? (
          <ReviewUpload
            upload={state.result}
            onDone={onReviewed}
            onCancel={() => setReviewing(false)}
          />
        ) : (
          <UploadResult result={state.result} onReview={() => setReviewing(true)} />
        ))}

      {toast && <Toast message={toast} onClose={closeToast} />}
    </section>
  );
}

function KeyStatus({
  apiKey,
  onChange,
  onForget,
}: {
  apiKey: StoredKey | null;
  onChange: () => void;
  onForget: () => void;
}) {
  return (
    <div
      aria-label="AI key status"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md bg-slate-100 px-4 py-2 text-xs text-slate-700"
    >
      {apiKey ? (
        <>
          <span>
            Using your {PROVIDER_LABELS[apiKey.provider]} key{' '}
            <code className="font-mono">{maskKey(apiKey.key)}</code>
          </span>
          <button type="button" onClick={onChange} className="text-brand underline">
            Change
          </button>
          <button type="button" onClick={onForget} className="text-slate-600 underline">
            Forget
          </button>
        </>
      ) : (
        <>
          <span>Using the server&apos;s development AI key.</span>
          <button type="button" onClick={onChange} className="text-brand underline">
            Use my own key
          </button>
        </>
      )}
    </div>
  );
}

function UploadResult({ result, onReview }: { result: UploadResponse; onReview: () => void }) {
  const hs = hubspotLabel[result.hubspot.status];
  return (
    <div
      aria-label="Upload result"
      className="space-y-3 rounded-lg border border-slate-200 bg-white p-6 shadow-sm"
    >
      <h2 className="text-sm font-semibold text-emerald-700">Upload complete</h2>
      <dl className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-2 text-sm">
        <dt className="text-slate-500">Filename</dt>
        <dd className="font-medium break-all">{result.filename}</dd>
        <dt className="text-slate-500">Size</dt>
        <dd className="font-medium">
          {formatBytes(result.size_bytes)}{' '}
          <span className="text-slate-500">({result.size_bytes.toLocaleString()} bytes)</span>
        </dd>
        <dt className="text-slate-500">Type</dt>
        <dd>{result.content_type}</dd>
        <dt className="text-slate-500">HubSpot</dt>
        <dd>
          <span
            className={`inline-flex rounded-full px-2.5 py-0.5 text-xs font-medium ${hs.className}`}
          >
            {hs.text}
          </span>
          {result.hubspot.file_id && (
            <span className="ml-2 text-xs text-slate-500">file #{result.hubspot.file_id}</span>
          )}
          {result.hubspot.error && (
            <p className="mt-1 text-xs text-amber-800">{result.hubspot.error}</p>
          )}
        </dd>
        {result.crm && (
          <>
            <dt className="text-slate-500">HubSpot contact</dt>
            <dd>
              <CrmMatch crm={result.crm} />
            </dd>
          </>
        )}
        {result.save && (
          <>
            <dt className="text-slate-500">HubSpot save</dt>
            <dd>
              {awaitsReview(result) ? (
                <ReviewPrompt onReview={onReview} />
              ) : (
                <>
                  <SaveOutcome save={result.save} />
                  {canRetryReview(result) && (
                    <button
                      type="button"
                      onClick={onReview}
                      className="mt-1 rounded-md bg-brand px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      Try again
                    </button>
                  )}
                </>
              )}
            </dd>
          </>
        )}
      </dl>
      {result.contact && <ContactCard contact={result.contact} />}
    </div>
  );
}

function CrmMatch({ crm }: { crm: ContactLookupResult }) {
  switch (crm.status) {
    case 'matched': {
      const label = `Existing contact #${crm.contact_id}`;
      return crm.record_url ? (
        <a className="text-blue-700 underline" href={crm.record_url}>
          {label}
        </a>
      ) : (
        label
      );
    }
    case 'no_match':
      return 'New contact (not in HubSpot yet)';
    case 'not_checked':
      return crm.reason ? `Not checked: ${crm.reason}` : 'Not checked';
    case 'failed':
      return (
        <span className="text-amber-800">
          {crm.reason ? `Lookup failed: ${crm.reason}` : 'Lookup failed'}
        </span>
      );
  }
}

function ContactLink({ save, label }: { save: ContactSaveResult; label: string }) {
  return save.record_url ? (
    <a
      className="text-blue-700 underline"
      href={save.record_url}
      target="_blank"
      rel="noopener noreferrer"
    >
      {label}
    </a>
  ) : (
    <>{label}</>
  );
}

const fieldLabel = (name: string) => name.replace(/_/g, ' ');

function ReviewPrompt({ onReview }: { onReview: () => void }) {
  return (
    <div className="space-y-1">
      <p className="text-amber-800">
        Review before saving: handwritten details are confirmed by a person, nothing was written
        yet.
      </p>
      <button
        type="button"
        onClick={onReview}
        className="rounded-md bg-brand px-3 py-1.5 text-xs font-semibold text-white"
      >
        Review before saving
      </button>
    </div>
  );
}

function SaveOutcome({ save }: { save: ContactSaveResult }) {
  return (
    <>
      <SaveStatus save={save} />
      {noteText(save) && <p className="mt-1 text-xs text-slate-600">{noteText(save)}</p>}
      <SaveConflicts conflicts={save.conflicts} />
    </>
  );
}

function SaveStatus({ save }: { save: ContactSaveResult }) {
  const reason = save.reason ? `: ${save.reason}` : '';
  switch (save.status) {
    case 'pending':
      return (
        <span className="text-amber-800">Save did not finish; check HubSpot before retrying</span>
      );
    case 'created':
      return <ContactLink save={save} label={`Created contact #${save.contact_id}`} />;
    case 'updated':
      return (
        <ContactLink
          save={save}
          label={`Updated contact #${save.contact_id}: filled ${save.filled_fields.map(fieldLabel).join(', ')}`}
        />
      );
    case 'unchanged':
      return (
        <ContactLink
          save={save}
          label={
            Object.keys(save.conflicts).length > 0
              ? `Not changed (#${save.contact_id})`
              : `Already up to date (#${save.contact_id})`
          }
        />
      );
    case 'needs_review':
      return <span className="text-amber-800">{`Needs review${reason}`}</span>;
    case 'blocked':
      return <span className="text-slate-700">{`Not saved${reason}`}</span>;
    case 'failed':
      return <span className="text-amber-800">{`Save failed${reason}`}</span>;
    case 'skipped':
      return <span className="text-slate-700">Discarded: nothing was saved to HubSpot</span>;
  }
}

/** Step 5b: values that differ from HubSpot are never overwritten; list them for review. */
function SaveConflicts({ conflicts }: { conflicts: ContactSaveResult['conflicts'] }) {
  const entries = Object.entries(conflicts);
  if (entries.length === 0) return null;
  return (
    <table className="mt-2 text-xs" aria-label="Conflicts">
      <caption className="text-left text-amber-800">
        {`${entries.length} ${entries.length === 1 ? 'field differs' : 'fields differ'} from HubSpot (not changed)`}
      </caption>
      <thead>
        <tr className="text-slate-500">
          <th className="pr-3 text-left font-normal">Field</th>
          <th className="pr-3 text-left font-normal">Upload</th>
        </tr>
      </thead>
      <tbody>
        {entries.map(([name, c]) => (
          <tr key={name}>
            <td className="pr-3">{fieldLabel(name)}</td>
            <td className="pr-3">{c.extracted}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
