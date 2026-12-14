/**
 * Bring-your-own-key storage. The user's OpenAI or OpenRouter key lives only in this browser and
 * is sent to our server per request (X-OpenAI-Key / X-OpenRouter-Key), which uses it once and
 * never stores it.
 *
 * sessionStorage (default): cleared when the tab closes.
 * localStorage ("Remember on this device"): persists, but any XSS bug could read it — opt-in.
 */

export type AIProvider = 'openai' | 'openrouter';

export interface StoredKey {
  provider: AIProvider;
  key: string;
}

export const PROVIDER_LABELS: Record<AIProvider, string> = {
  openai: 'OpenAI',
  openrouter: 'OpenRouter',
};

const STORAGE_KEY = 'hubspot-importer.openai-key';
// Which provider the stored key belongs to. Absent = 'openai' (keys saved before OpenRouter).
const PROVIDER_STORAGE_KEY = 'hubspot-importer.ai-provider';

function readFrom(storage: Storage): StoredKey | null {
  const key = storage.getItem(STORAGE_KEY);
  if (key === null) return null;
  const provider = storage.getItem(PROVIDER_STORAGE_KEY) === 'openrouter' ? 'openrouter' : 'openai';
  return { provider, key };
}

export function getStoredKey(): StoredKey | null {
  return readFrom(sessionStorage) ?? readFrom(localStorage);
}

/** The stored key if it is an OpenAI key (kept for callers that only care about OpenAI). */
export function getOpenAIKey(): string | null {
  const stored = getStoredKey();
  return stored?.provider === 'openai' ? stored.key : null;
}

export function setStoredKey(
  provider: AIProvider,
  key: string,
  { remember }: { remember: boolean },
): void {
  clearOpenAIKey();
  const storage = remember ? localStorage : sessionStorage;
  storage.setItem(STORAGE_KEY, key.trim());
  storage.setItem(PROVIDER_STORAGE_KEY, provider);
}

export function setOpenAIKey(key: string, options: { remember: boolean }): void {
  setStoredKey('openai', key, options);
}

export function clearOpenAIKey(): void {
  for (const storage of [sessionStorage, localStorage]) {
    storage.removeItem(STORAGE_KEY);
    storage.removeItem(PROVIDER_STORAGE_KEY);
  }
}

export function isOpenAIKeyRemembered(): boolean {
  return localStorage.getItem(STORAGE_KEY) !== null;
}

/** "sk-proj-abc…wxyz" -> "sk-…wxyz". Never render the full key. */
export function maskKey(key: string): string {
  return key.length <= 8 ? '••••' : `${key.slice(0, 3)}…${key.slice(-4)}`;
}
