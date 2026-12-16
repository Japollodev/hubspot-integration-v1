import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { vi } from 'vitest';
import type { UploadResponse } from '../../lib/api';
import { formatBytes } from '../../lib/format';
import { getOpenAIKey, getStoredKey, setOpenAIKey, setStoredKey } from '../../lib/openaiKey';
import { MAX_UPLOAD_BYTES, UploadForm } from './UploadForm';

const USER_KEY = 'sk-test-user-key-abcd';
const OPENROUTER_KEY = 'sk-or-v1-test-key-wxyz';

const recordUrl = 'https://app.hubspot.com/contacts/123/record/0-1/42';

const result: UploadResponse = {
  id: '6f1c',
  filename: 'card.jpg',
  content_type: 'image/jpeg',
  size_bytes: 12345,
  sha256: 'abc',
  uploaded_at: '2026-12-16T10:00:00Z',
  hubspot: { status: 'uploaded', file_id: '987', url: null, error: null },
  crm: {
    status: 'matched',
    email: 'ada.lovelace@example.com',
    contact_id: '42',
    record_url: recordUrl,
    reason: null,
  },
  save: {
    status: 'unchanged',
    contact_id: '42',
    record_url: recordUrl,
    filled_fields: [],
    conflicts: {},
    note_id: null,
    note_reused: false,
    note_text: null,
    reason: null,
    corrections: {},
  },
  contact: {
    extractor: 'sample',
    status: 'succeeded',
    model: null,
    error_code: null,
    error: null,
    evidence: {},
    first_name: 'Ada',
    last_name: 'Lovelace',
    email: 'ada.lovelace@example.com',
    phone: '+1 555 0100',
    job_title: 'Head of Engineering',
    website: 'www.example.com',
    source_kind: 'business_card',
    notes: null,
  },
};

type Route = { status: number; body: unknown };

/** Route fetches by URL; each call gets a fresh Response. Unlisted URLs 404. */
function mockApi(routes: Record<string, Route>) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const route = routes[String(input)] ?? {
      status: 404,
      body: { error: { code: 'http_error', message: 'Not Found' } },
    };
    return new Response(JSON.stringify(route.body), {
      status: route.status,
      headers: { 'content-type': 'application/json' },
    });
  });
}

const noServerKey: Route = {
  status: 200,
  body: { server_key_available: false, model: 'gpt-4o-mini' },
};

function uploadCalls(fetchSpy: ReturnType<typeof mockApi>) {
  return fetchSpy.mock.calls.filter(([url]) => url === '/api/uploads');
}

function selectFile(file: File) {
  fireEvent.change(screen.getByLabelText(/business card photo/i), { target: { files: [file] } });
}

function selectAndUpload() {
  selectFile(new File(['x'], 'card.jpg', { type: 'image/jpeg' }));
  fireEvent.click(screen.getByRole('button', { name: 'Upload' }));
}

beforeAll(() => {
  // jsdom has no object URLs.
  URL.createObjectURL = vi.fn(() => 'blob:preview');
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
});

describe('UploadForm (with a saved OpenAI key)', () => {
  beforeEach(() => setOpenAIKey(USER_KEY, { remember: false }));

  it('uploads the photo with the key and shows filename, size and HubSpot status', async () => {
    const fetchSpy = mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': { status: 200, body: result },
    });
    render(<UploadForm />);

    expect(screen.getByLabelText('AI key status')).toHaveTextContent('sk-…abcd');
    const upload = screen.getByRole('button', { name: 'Upload' });
    expect(upload).toBeDisabled();

    selectFile(new File(['x'.repeat(10)], 'card.jpg', { type: 'image/jpeg' }));
    expect(screen.getByAltText(/preview/i)).toHaveAttribute('src', 'blob:preview');
    fireEvent.click(upload);

    expect(await screen.findByText('Upload complete')).toBeInTheDocument();
    expect(screen.getByText('card.jpg')).toBeInTheDocument();
    expect(screen.getByText(/12\.1 KB/)).toBeInTheDocument();
    expect(screen.getByText('Saved to HubSpot')).toBeInTheDocument();
    expect(screen.getByText('file #987')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Existing contact #42' })).toHaveAttribute(
      'href',
      recordUrl,
    );

    const [url, init] = uploadCalls(fetchSpy)[0]!;
    expect(url).toBe('/api/uploads');
    expect(init?.method).toBe('POST');
    expect((init?.body as FormData).get('file')).toBeInstanceOf(File);
    expect((init?.headers as Record<string, string>)['X-OpenAI-Key']).toBe(USER_KEY);
  });

  it.each([
    ['no_match', null, 'New contact (not in HubSpot yet)'],
    ['not_checked', 'email missing or invalid', 'Not checked: email missing or invalid'],
    ['failed', 'HubSpot returned 500', 'Lookup failed: HubSpot returned 500'],
  ] as const)('shows the CRM outcome for %s', async (status, reason, label) => {
    const crm = { status, reason, email: null, contact_id: null, record_url: null };
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': { status: 200, body: { ...result, crm } },
    });
    render(<UploadForm />);
    selectAndUpload();

    expect(await screen.findByText(label)).toBeInTheDocument();
  });

  it.each([
    ['created', '77', null, 'Created contact #77'],
    ['unchanged', '42', null, 'Already up to date (#42)'],
    ['needs_review', null, 'email missing or invalid', 'Needs review: email missing or invalid'],
    ['blocked', null, 'no HubSpot token', 'Not saved: no HubSpot token'],
    ['failed', null, 'HubSpot returned 500', 'Save failed: HubSpot returned 500'],
  ] as const)('shows the save outcome for %s', async (status, contactId, reason, label) => {
    const save = {
      status,
      reason,
      contact_id: contactId,
      record_url: null,
      filled_fields: [],
      conflicts: {},
      note_id: null,
    };
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': { status: 200, body: { ...result, save } },
    });
    render(<UploadForm />);
    selectAndUpload();

    expect(await screen.findByText(label)).toBeInTheDocument();
  });

  it('names the filled fields for an updated contact', async () => {
    const save = {
      ...result.save!,
      status: 'updated' as const,
      contact_id: '42',
      filled_fields: ['phone', 'job_title'],
    };
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': { status: 200, body: { ...result, save } },
    });
    render(<UploadForm />);
    selectAndUpload();

    expect(
      await screen.findByText('Updated contact #42: filled phone, job title'),
    ).toBeInTheDocument();
  });

  it('warns when a save did not finish', async () => {
    const save = { ...result.save!, status: 'pending' as const, contact_id: null };
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': { status: 200, body: { ...result, save } },
    });
    render(<UploadForm />);
    selectAndUpload();

    expect(
      await screen.findByText('Save did not finish; check HubSpot before retrying'),
    ).toBeInTheDocument();
  });

  it('lists conflicts as not changed', async () => {
    const save = {
      ...result.save!,
      status: 'unchanged' as const,
      contact_id: '42',
      reason: 'differs from HubSpot, not changed: job title',
      conflicts: { job_title: { extracted: 'Head of Engineering' } },
    };
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': { status: 200, body: { ...result, save } },
    });
    render(<UploadForm />);
    selectAndUpload();

    expect(await screen.findByText('Not changed (#42)')).toBeInTheDocument();
    const table = screen.getByRole('table', { name: 'Conflicts' });
    expect(table).toHaveTextContent('1 field differs from HubSpot (not changed)');
    expect(table).toHaveTextContent('job title');
    expect(table).toHaveTextContent('Head of Engineering');
    expect(screen.queryByRole('columnheader', { name: 'HubSpot' })).not.toBeInTheDocument();
  });

  it('opens the created contact in a new tab', async () => {
    const save = { ...result.save!, status: 'created' as const, contact_id: '77' };
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': { status: 200, body: { ...result, save } },
    });
    render(<UploadForm />);
    selectAndUpload();

    const link = await screen.findByRole('link', { name: 'Created contact #77' });
    expect(link).toHaveAttribute('href', recordUrl);
    expect(link).toHaveAttribute('target', '_blank');
  });

  it('links the PDF summary for the upload (Step 6)', async () => {
    mockApi({ '/api/openai/status': noServerKey, '/api/uploads': { status: 200, body: result } });
    render(<UploadForm />);
    selectAndUpload();

    const link = await screen.findByRole('link', { name: 'Download PDF summary' });
    expect(link).toHaveAttribute('href', '/api/uploads/6f1c/summary.pdf');
    expect(link).toHaveAttribute('download');
  });

  it.each([
    ['save', 'created' as const],
    ['discard', 'skipped' as const],
  ])('links the PDF summary after a review %s (Step 6, review #3)', async (action, finalStatus) => {
    const handwritten = {
      ...result,
      id: 'u1',
      save: {
        ...result.save!,
        status: 'needs_review' as const,
        contact_id: null,
        record_url: null,
        reason: 'handwritten notes are reviewed before saving',
      },
      contact: {
        ...result.contact!,
        source_kind: 'handwritten_notes' as const,
        notes: 'Met at the meetup',
      },
    };
    const after = {
      ...handwritten,
      save: { ...handwritten.save, status: finalStatus, contact_id: '77', reason: null },
    };
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': { status: 200, body: handwritten },
      [`/api/uploads/u1/${action}`]: { status: 200, body: after },
    });
    render(<UploadForm />);
    selectAndUpload();

    fireEvent.click(await screen.findByRole('button', { name: 'Review before saving' }));
    fireEvent.click(
      screen.getByRole('button', { name: action === 'save' ? 'Save to HubSpot' : 'Discard' }),
    );

    const link = await screen.findByRole('link', { name: 'Download PDF summary' });
    expect(link).toHaveAttribute('href', '/api/uploads/u1/summary.pdf');
  });

  it('links the PDF summary even when nothing was saved', async () => {
    const save = { ...result.save!, status: 'needs_review' as const, reason: 'phone is partial' };
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': { status: 200, body: { ...result, save } },
    });
    render(<UploadForm />);
    selectAndUpload();

    expect(await screen.findByRole('link', { name: 'Download PDF summary' })).toBeInTheDocument();
  });

  it('shows the sample contact fields after upload', async () => {
    mockApi({ '/api/openai/status': noServerKey, '/api/uploads': { status: 200, body: result } });
    render(<UploadForm />);
    selectAndUpload();

    const contact = await screen.findByLabelText('Contact');
    expect(contact).toHaveTextContent('Ada Lovelace');
    expect(contact).toHaveTextContent('ada.lovelace@example.com');
    expect(contact).toHaveTextContent('+1 555 0100');
    expect(contact).toHaveTextContent('Head of Engineering');
    expect(contact).toHaveTextContent('www.example.com');
    expect(contact).toHaveTextContent('Sample data');
  });

  it('renders a blank field as a dash with the evidence for why', async () => {
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': {
        status: 200,
        body: {
          ...result,
          contact: {
            ...result.contact!,
            extractor: 'openai',
            model: 'gpt-4o-mini',
            email: null,
            evidence: {
              email: { legibility: 'unreadable', source_text: 'ada.lov???@???', note: 'blurred' },
            },
          },
        },
      },
    });
    render(<UploadForm />);
    selectAndUpload();

    const contact = await screen.findByLabelText('Contact');
    const blank = screen.getByLabelText('blank');
    expect(blank).toHaveTextContent('—');
    expect(blank).toHaveTextContent('Unreadable — read as “ada.lov???@???” (blurred)');
    expect(contact).toHaveTextContent('Extracted by OpenAI (gpt-4o-mini)');
    expect(contact).not.toHaveTextContent('Sample data');
  });

  it('shows a banner when extraction failed', async () => {
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': {
        status: 200,
        body: {
          ...result,
          contact: {
            ...result.contact!,
            extractor: 'openai',
            status: 'failed',
            error_code: 'openai_timeout',
            error: 'OpenAI timed out reading the photo.',
            first_name: null,
            last_name: null,
            email: null,
            phone: null,
            job_title: null,
            website: null,
          },
        },
      },
    });
    render(<UploadForm />);
    selectAndUpload();
    expect(await screen.findByRole('status')).toHaveTextContent(
      'Contact extraction failed: OpenAI timed out reading the photo.',
    );
  });

  it('clears a rejected key and asks for a new one, keeping the selected file', async () => {
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': {
        status: 401,
        body: {
          error: {
            code: 'openai_key_invalid',
            message: 'OpenAI rejected the API key. Check it and enter it again.',
          },
        },
      },
    });
    render(<UploadForm />);
    selectAndUpload();

    const form = await screen.findByRole('form', { name: 'AI API key' });
    expect(form).toHaveTextContent('OpenAI rejected the API key');
    expect(getOpenAIKey()).toBeNull();
    expect(screen.getByRole('button', { name: 'Upload' })).toBeEnabled();
  });

  it('shows the server error message', async () => {
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': {
        status: 415,
        body: { error: { code: 'unsupported_type', message: 'Unsupported file type.' } },
      },
    });
    render(<UploadForm />);
    selectAndUpload();
    expect(await screen.findByRole('alert')).toHaveTextContent('Unsupported file type.');
  });

  it('forgets the key on request', () => {
    mockApi({ '/api/openai/status': noServerKey });
    render(<UploadForm />);
    fireEvent.click(screen.getByRole('button', { name: 'Forget' }));
    expect(getOpenAIKey()).toBeNull();
    expect(screen.getByRole('form', { name: 'AI API key' })).toBeInTheDocument();
  });

  it('rejects files over the limit without calling the server', () => {
    const fetchSpy = mockApi({ '/api/openai/status': noServerKey });
    render(<UploadForm />);
    const big = new File(['x'], 'big.jpg', { type: 'image/jpeg' });
    Object.defineProperty(big, 'size', { value: MAX_UPLOAD_BYTES + 1 });
    selectFile(big);
    expect(screen.getByRole('alert')).toHaveTextContent('10 MB limit');
    expect(screen.getByRole('button', { name: 'Upload' })).toBeDisabled();
    expect(uploadCalls(fetchSpy)).toHaveLength(0);
  });
});

describe('UploadForm (bring your own key)', () => {
  it('asks for a key, verifies and saves it, then sends it with the upload', async () => {
    const fetchSpy = mockApi({
      '/api/openai/status': noServerKey,
      '/api/openai/verify': { status: 200, body: { valid: true, message: null } },
      '/api/uploads': { status: 200, body: result },
    });
    render(<UploadForm />);

    fireEvent.change(screen.getByLabelText('OpenAI API key', { selector: 'input' }), {
      target: { value: `  ${USER_KEY} ` },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Verify & save' }));

    expect(await screen.findByLabelText('AI key status')).toHaveTextContent('sk-…abcd');
    expect(sessionStorage.getItem('hubspot-importer.openai-key')).toBe(USER_KEY);
    expect(localStorage.length).toBe(0);
    const verify = fetchSpy.mock.calls.find(([url]) => url === '/api/openai/verify')!;
    expect((verify[1]?.headers as Record<string, string>)['X-OpenAI-Key']).toBe(USER_KEY);

    selectAndUpload();
    await screen.findByText('Upload complete');
    const [, init] = uploadCalls(fetchSpy)[0]!;
    expect((init?.headers as Record<string, string>)['X-OpenAI-Key']).toBe(USER_KEY);
  });

  it('"Remember on this device" stores the key in localStorage', async () => {
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/openai/verify': { status: 200, body: { valid: true, message: null } },
    });
    render(<UploadForm />);
    fireEvent.change(screen.getByLabelText('OpenAI API key', { selector: 'input' }), {
      target: { value: USER_KEY },
    });
    fireEvent.click(screen.getByRole('checkbox', { name: /remember on this device/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Verify & save' }));

    await screen.findByLabelText('AI key status');
    expect(localStorage.getItem('hubspot-importer.openai-key')).toBe(USER_KEY);
    expect(sessionStorage.length).toBe(0);
  });

  it('does not save a key OpenAI rejects', async () => {
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/openai/verify': {
        status: 200,
        body: { valid: false, message: 'OpenAI rejected this API key.' },
      },
    });
    render(<UploadForm />);
    fireEvent.change(screen.getByLabelText('OpenAI API key', { selector: 'input' }), {
      target: { value: 'sk-bad' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Verify & save' }));

    expect(await screen.findByText('OpenAI rejected this API key.')).toBeInTheDocument();
    expect(getOpenAIKey()).toBeNull();
  });

  it('uses the server dev key when available, and prompts if the server says it is missing', async () => {
    const fetchSpy = mockApi({
      '/api/openai/status': { status: 200, body: { server_key_available: true, model: 'm' } },
      '/api/uploads': {
        status: 400,
        body: {
          error: {
            code: 'openai_key_missing',
            message: 'Add your OpenAI API key to extract contacts.',
          },
        },
      },
    });
    render(<UploadForm />);

    expect(await screen.findByText(/server's development AI key/)).toBeInTheDocument();
    selectAndUpload();

    const form = await screen.findByRole('form', { name: 'AI API key' });
    expect(form).toHaveTextContent('Add your OpenAI API key to extract contacts.');
    await waitFor(() => expect(uploadCalls(fetchSpy)).toHaveLength(1));
    const [, init] = uploadCalls(fetchSpy)[0]!;
    expect((init?.headers as Record<string, string>)['X-OpenAI-Key']).toBeUndefined();
  });
});

describe('formatBytes', () => {
  it.each([
    [0, '0 B'],
    [1023, '1023 B'],
    [1536, '1.5 KB'],
    [10 * 1024 * 1024, '10.0 MB'],
  ])('%i -> %s', (n, expected) => {
    expect(formatBytes(n)).toBe(expected);
  });
});

describe('UploadForm (OpenRouter key)', () => {
  it('lets the user pick OpenRouter, verifies with /openrouter/verify and uploads with it', async () => {
    const fetchSpy = mockApi({
      '/api/openai/status': noServerKey,
      '/api/openrouter/verify': { status: 200, body: { valid: true, message: null } },
      '/api/uploads': { status: 200, body: result },
    });
    render(<UploadForm />);

    fireEvent.click(screen.getByRole('radio', { name: 'OpenRouter' }));
    expect(
      screen.getByRole('heading', { name: 'Add your OpenRouter API key' }),
    ).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('OpenRouter API key', { selector: 'input' }), {
      target: { value: OPENROUTER_KEY },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Verify & save' }));

    const status = await screen.findByLabelText('AI key status');
    expect(status).toHaveTextContent('Using your OpenRouter key');
    expect(status).toHaveTextContent('sk-…wxyz');
    expect(getStoredKey()).toEqual({ provider: 'openrouter', key: OPENROUTER_KEY });
    expect(getOpenAIKey()).toBeNull();
    const verify = fetchSpy.mock.calls.find(([url]) => url === '/api/openrouter/verify')!;
    expect((verify[1]?.headers as Record<string, string>)['X-OpenRouter-Key']).toBe(OPENROUTER_KEY);

    selectAndUpload();
    await screen.findByText('Upload complete');
    const headers = uploadCalls(fetchSpy)[0]![1]?.headers as Record<string, string>;
    expect(headers['X-OpenRouter-Key']).toBe(OPENROUTER_KEY);
    expect(headers['X-OpenAI-Key']).toBeUndefined();
  });

  it('re-opens the key form on the OpenRouter option when that key is rejected', async () => {
    setStoredKey('openrouter', OPENROUTER_KEY, { remember: false });
    mockApi({
      '/api/openai/status': noServerKey,
      '/api/uploads': {
        status: 401,
        body: {
          error: {
            code: 'openai_key_invalid',
            message: 'OpenRouter rejected the API key. Check it and enter it again.',
          },
        },
      },
    });
    render(<UploadForm />);

    selectAndUpload();
    const form = await screen.findByRole('form', { name: 'AI API key' });
    expect(form).toHaveTextContent('OpenRouter rejected the API key');
    expect(screen.getByRole('radio', { name: 'OpenRouter' })).toBeChecked();
    expect(getStoredKey()).toBeNull();
  });

  it('treats a key saved before OpenRouter existed as an OpenAI key', () => {
    sessionStorage.setItem('hubspot-importer.openai-key', USER_KEY);
    expect(getStoredKey()).toEqual({ provider: 'openai', key: USER_KEY });
  });
});
