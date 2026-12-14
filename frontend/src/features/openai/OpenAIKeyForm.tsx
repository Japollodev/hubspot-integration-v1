import { useState, type FormEvent } from 'react';
import { ApiError, verifyApiKey } from '../../lib/api';
import {
  PROVIDER_LABELS,
  setStoredKey,
  type AIProvider,
  type StoredKey,
} from '../../lib/openaiKey';

interface Props {
  /** Why the form is shown (e.g. the server's "key missing/invalid" message). */
  message?: string | null;
  /** Provider selected when the form opens (e.g. the one the user had before). */
  initialProvider?: AIProvider;
  onSaved: (key: StoredKey) => void;
  onCancel?: () => void;
}

const PROVIDERS: Record<AIProvider, { placeholder: string; keysUrl: string; blurb: string }> = {
  openai: {
    placeholder: 'sk-...',
    keysUrl: 'https://platform.openai.com/api-keys',
    blurb: 'your own OpenAI account',
  },
  openrouter: {
    placeholder: 'sk-or-v1-...',
    keysUrl: 'https://openrouter.ai/settings/keys',
    blurb: 'your own OpenRouter account (a vision model routed through OpenRouter)',
  },
};

/**
 * Bring-your-own-key entry for OpenAI or OpenRouter. The key is verified with the provider (via
 * our server, no tokens billed), then stored only in this browser.
 */
export function OpenAIKeyForm({ message, initialProvider = 'openai', onSaved, onCancel }: Props) {
  const [provider, setProvider] = useState<AIProvider>(initialProvider);
  const [key, setKey] = useState('');
  const [remember, setRemember] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const label = PROVIDER_LABELS[provider];
  const info = PROVIDERS[provider];

  function chooseProvider(next: AIProvider) {
    setProvider(next);
    setError(null);
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    const trimmed = key.trim();
    if (!trimmed) return;
    setVerifying(true);
    setError(null);
    try {
      const stored: StoredKey = { provider, key: trimmed };
      const result = await verifyApiKey(stored);
      if (!result.valid) {
        setError(result.message ?? `${label} rejected this API key.`);
        return;
      }
      setStoredKey(provider, trimmed, { remember });
      setKey('');
      onSaved(stored);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not check the key. Try again.');
    } finally {
      setVerifying(false);
    }
  }

  return (
    <form
      onSubmit={onSubmit}
      aria-label="AI API key"
      className="space-y-3 rounded-lg border border-amber-200 bg-amber-50 p-6"
    >
      <div>
        <h2 className="text-sm font-semibold">Add your {label} API key</h2>
        {message && (
          <p role="alert" className="mt-1 text-sm text-amber-900">
            {message}
          </p>
        )}
        <p className="mt-1 text-xs text-slate-600">
          Contacts are read from your photo using {info.blurb}, and usage is billed to it. The key
          stays in this browser and is sent only with your uploads — it is never saved on our
          server.{' '}
          <a href={info.keysUrl} target="_blank" rel="noreferrer" className="text-brand underline">
            Get a key
          </a>
        </p>
      </div>
      <fieldset className="flex gap-4 text-sm" disabled={verifying}>
        <legend className="sr-only">AI provider</legend>
        {(Object.keys(PROVIDER_LABELS) as AIProvider[]).map((option) => (
          <label key={option} className="flex items-center gap-1.5">
            <input
              type="radio"
              name="ai-provider"
              value={option}
              checked={provider === option}
              onChange={() => chooseProvider(option)}
            />
            {PROVIDER_LABELS[option]}
          </label>
        ))}
      </fieldset>
      <label htmlFor="ai-key" className="sr-only">
        {label} API key
      </label>
      <input
        id="ai-key"
        type="password"
        autoComplete="off"
        spellCheck={false}
        placeholder={info.placeholder}
        value={key}
        disabled={verifying}
        onChange={(e) => setKey(e.target.value)}
        className="block w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-sm"
      />
      <label className="flex items-center gap-2 text-xs text-slate-700">
        <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
        Remember on this device (otherwise it is forgotten when you close the tab)
      </label>
      {error && <p className="text-sm text-red-700">{error}</p>}
      <div className="flex gap-2">
        <button
          type="submit"
          disabled={!key.trim() || verifying}
          className="rounded-md bg-brand px-4 py-2 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50"
        >
          {verifying ? 'Verifying…' : 'Verify & save'}
        </button>
        {onCancel && (
          <button
            type="button"
            onClick={onCancel}
            className="rounded-md px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-100"
          >
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}
