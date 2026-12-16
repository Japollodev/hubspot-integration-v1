import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { vi } from 'vitest';
import type { UploadResponse } from '../../lib/api';
import { setOpenAIKey } from '../../lib/openaiKey';
import { UploadForm } from '../upload/UploadForm';
import { savedMessage } from './messages';
import { ReviewUpload } from './ReviewUpload';

const handwritten: UploadResponse = {
  id: 'u1',
  filename: 'notes_handwritten.png',
  content_type: 'image/png',
  size_bytes: 2048,
  sha256: 'abc',
  uploaded_at: '2026-12-16T10:00:00Z',
  hubspot: { status: 'uploaded', file_id: '987', url: null, error: null },
  crm: { status: 'no_match', email: null, contact_id: null, record_url: null, reason: null },
  save: {
    status: 'needs_review',
    contact_id: null,
    record_url: null,
    filled_fields: [],
    conflicts: {},
    note_id: null,
    note_reused: false,
    note_text: null,
    reason: 'handwritten notes are reviewed before saving; phone is partial',
    corrections: {},
  },
  contact: {
    extractor: 'openai',
    status: 'succeeded',
    model: 'gpt-4o-mini',
    error_code: null,
    error: null,
    source_kind: 'handwritten_notes',
    notes: 'Met at the compilers meetup\nWants a demo [illegible] January',
    evidence: {
      email: { legibility: 'clear', source_text: 'grace.hopper@example.com', note: null },
      phone: { legibility: 'partial', source_text: '555-01?-2000', note: 'smudged' },
      notes: { legibility: 'partial', source_text: null, note: 'one word illegible' },
    },
    first_name: 'Grace',
    last_name: 'Hopper',
    email: 'grace.hopper@example.com',
    phone: null,
    job_title: null,
    website: null,
  },
};

const saved: UploadResponse = {
  ...handwritten,
  save: {
    ...handwritten.save!,
    status: 'created',
    contact_id: '77',
    record_url: 'https://app.hubspot.com/contacts/1/record/0-1/77',
    note_id: 'n1',
    reason: null,
    corrections: { phone: { extracted: null, confirmed: '555-010-2000' } },
  },
};

/** A review save that hit a HubSpot error: the server allows trying again. */
const failedReview: UploadResponse = {
  ...handwritten,
  save: {
    ...handwritten.save!,
    status: 'failed',
    reason: 'HubSpot returned 503 for create',
    corrections: { phone: { extracted: null, confirmed: '555-010-2000' } },
  },
};

type Route = { status: number; body: unknown };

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

function renderReview(onDone = vi.fn()) {
  render(<ReviewUpload upload={handwritten} onDone={onDone} onCancel={vi.fn()} />);
  return onDone;
}

const save = () => screen.getByRole('button', { name: 'Save to HubSpot' });

describe('ReviewUpload', () => {
  it('shows the photo next to prefilled fields and the notes', () => {
    renderReview();
    expect(screen.getByAltText('Uploaded photo')).toHaveAttribute('src', '/api/uploads/u1/photo');
    expect(screen.getByLabelText('First name')).toHaveValue('Grace');
    expect(screen.getByLabelText(/Email/)).toHaveValue('grace.hopper@example.com');
    expect(screen.getByLabelText('Job title')).toHaveValue(''); // blank, but shown
    expect(screen.getByLabelText('Notes')).toHaveValue(
      'Met at the compilers meetup\nWants a demo [illegible] January',
    );
  });

  it('highlights a partly readable field with what the model saw', () => {
    renderReview();
    const phone = screen.getByLabelText(/Phone/);
    expect(phone).toHaveAttribute('data-unclear', 'true');
    expect(phone).toHaveAccessibleDescription(/read as “555-01\?-2000” \(smudged\)/);
    expect(screen.getByLabelText(/Email/)).not.toHaveAttribute('data-unclear');
  });

  it('keeps Save disabled until email and phone are filled', () => {
    renderReview();
    expect(save()).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Phone/), { target: { value: '555-010-2000' } });
    expect(save()).toBeEnabled();
    fireEvent.change(screen.getByLabelText(/Email/), { target: { value: ' ' } });
    expect(save()).toBeDisabled();
  });

  it('posts the confirmed values and hands back the result', async () => {
    const fetchSpy = mockApi({ '/api/uploads/u1/save': { status: 200, body: saved } });
    const onDone = renderReview();

    fireEvent.change(screen.getByLabelText(/Phone/), { target: { value: '555-010-2000' } });
    fireEvent.click(save());

    await waitFor(() => expect(onDone).toHaveBeenCalledWith(saved));
    const [, init] = fetchSpy.mock.calls[0]!;
    expect(init?.method).toBe('POST');
    expect(JSON.parse(String(init?.body))).toMatchObject({
      first_name: 'Grace',
      phone: '555-010-2000',
      notes: 'Met at the compilers meetup\nWants a demo [illegible] January',
    });
  });

  it('shows the 422 message next to the field it names', async () => {
    mockApi({
      '/api/uploads/u1/save': {
        status: 422,
        body: {
          error: {
            code: 'invalid_review',
            message: 'Check the highlighted fields.',
            details: { fields: { email: 'Enter a valid email address.' } },
          },
        },
      },
    });
    const onDone = renderReview();

    fireEvent.change(screen.getByLabelText(/Phone/), { target: { value: '555-010-2000' } });
    fireEvent.click(save());

    expect(await screen.findByText('Enter a valid email address.')).toBeInTheDocument();
    expect(screen.getByLabelText(/Email/)).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByRole('alert')).toHaveTextContent('Check the highlighted fields.');
    expect(onDone).not.toHaveBeenCalled();

    // Editing the field clears its message.
    fireEvent.change(screen.getByLabelText(/Email/), { target: { value: 'grace@example.com' } });
    expect(screen.queryByText('Enter a valid email address.')).not.toBeInTheDocument();
  });

  it('discards without saving', async () => {
    const skipped = { ...handwritten, save: { ...handwritten.save!, status: 'skipped' as const } };
    const fetchSpy = mockApi({ '/api/uploads/u1/discard': { status: 200, body: skipped } });
    const onDone = renderReview();

    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));

    await waitFor(() => expect(onDone).toHaveBeenCalledWith(skipped));
    expect(fetchSpy.mock.calls.map(([url]) => url)).toEqual(['/api/uploads/u1/discard']);
  });

  it('after a failed save, keeps the values entered and offers no Discard', () => {
    render(<ReviewUpload upload={failedReview} onDone={vi.fn()} onCancel={vi.fn()} />);

    expect(screen.getByText(/The last save failed: HubSpot returned 503/)).toBeInTheDocument();
    expect(screen.getByLabelText(/Email/)).toHaveAttribute('readonly');
    expect(screen.getByLabelText(/Phone/)).toHaveValue('555-010-2000'); // the correction
    expect(screen.getByLabelText('First name')).toHaveValue('Grace'); // unchanged, extracted
    expect(save()).toBeEnabled();
    expect(screen.queryByRole('button', { name: 'Discard' })).not.toBeInTheDocument();
  });
});

describe('savedMessage', () => {
  it.each([
    [saved, 'Saved to HubSpot: contact #77, note added'],
    [
      { ...saved, save: { ...saved.save!, status: 'unchanged' as const, note_reused: true } },
      'Saved to HubSpot: contact #77, note already on the timeline',
    ],
    [
      {
        ...saved,
        save: {
          ...saved.save!,
          status: 'unchanged' as const,
          note_id: null,
          conflicts: { job_title: { extracted: 'CTO' } },
        },
      },
      'Saved to HubSpot: contact #77, 1 field differs (not changed)',
    ],
    [handwritten, null],
  ])('%#', (result, expected) => {
    expect(savedMessage(result)).toBe(expected);
  });
});

describe('UploadForm with a handwritten upload', () => {
  beforeAll(() => {
    URL.createObjectURL = vi.fn(() => 'blob:preview');
    URL.revokeObjectURL = vi.fn();
  });
  beforeEach(() => setOpenAIKey('sk-test-user-key-abcd', { remember: false }));
  afterEach(() => sessionStorage.clear());

  it('asks for review instead of saving, then shows a toast after the save', async () => {
    mockApi({
      '/api/openai/status': { status: 200, body: { server_key_available: false } },
      '/api/uploads': { status: 200, body: handwritten },
      '/api/uploads/u1/save': { status: 200, body: saved },
    });
    render(<UploadForm />);

    fireEvent.change(screen.getByLabelText(/business card photo/i), {
      target: { files: [new File(['x'], 'notes.png', { type: 'image/png' })] },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Upload' }));

    fireEvent.click(await screen.findByRole('button', { name: 'Review before saving' }));
    expect(screen.getByRole('region', { name: 'Review upload' })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/Phone/), { target: { value: '555-010-2000' } });
    fireEvent.click(save());

    expect(await screen.findByRole('status', { name: 'Notification' })).toHaveTextContent(
      'Saved to HubSpot: contact #77, note added',
    );
    // Back on the outcome block, now showing the saved result.
    expect(screen.getByRole('link', { name: 'Created contact #77' })).toBeInTheDocument();
    expect(screen.getByText('Note added to the timeline')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Review upload' })).not.toBeInTheDocument();
  });

  it('shows the upload kind and the transcribed notes', async () => {
    mockApi({
      '/api/openai/status': { status: 200, body: { server_key_available: false } },
      '/api/uploads': { status: 200, body: handwritten },
    });
    render(<UploadForm />);
    fireEvent.change(screen.getByLabelText(/business card photo/i), {
      target: { files: [new File(['x'], 'notes.png', { type: 'image/png' })] },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Upload' }));

    const notes = await screen.findByLabelText('Transcribed notes');
    expect(notes).toHaveTextContent('Met at the compilers meetup');
    expect(notes).toHaveTextContent('Wants a demo [illegible] January');
    expect(screen.getByText('Handwritten notes')).toBeInTheDocument();
  });

  it('says a discarded upload saved nothing', async () => {
    mockApi({
      '/api/openai/status': { status: 200, body: { server_key_available: false } },
      '/api/uploads': {
        status: 200,
        body: { ...handwritten, save: { ...handwritten.save!, status: 'skipped' } },
      },
    });
    render(<UploadForm />);
    fireEvent.change(screen.getByLabelText(/business card photo/i), {
      target: { files: [new File(['x'], 'notes.png', { type: 'image/png' })] },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Upload' }));

    expect(await screen.findByText('Discarded: nothing was saved to HubSpot')).toBeInTheDocument();
  });

  it('offers Try again after a failed review save, prefilled with the last values', async () => {
    const fetchSpy = mockApi({
      '/api/openai/status': { status: 200, body: { server_key_available: false } },
      '/api/uploads': { status: 200, body: failedReview },
      '/api/uploads/u1/save': { status: 200, body: saved },
    });
    render(<UploadForm />);
    fireEvent.change(screen.getByLabelText(/business card photo/i), {
      target: { files: [new File(['x'], 'notes.png', { type: 'image/png' })] },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Upload' }));

    expect(await screen.findByText(/Save failed/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(screen.getByLabelText(/Phone/)).toHaveValue('555-010-2000');
    fireEvent.click(save());

    expect(await screen.findByRole('status', { name: 'Notification' })).toHaveTextContent(
      'Saved to HubSpot: contact #77, note added',
    );
    const saveCall = fetchSpy.mock.calls.find(([url]) => url === '/api/uploads/u1/save');
    expect(JSON.parse(String(saveCall?.[1]?.body))).toMatchObject({ phone: '555-010-2000' });
  });

  it('says a reused note is already on the timeline, not added', async () => {
    mockApi({
      '/api/openai/status': { status: 200, body: { server_key_available: false } },
      '/api/uploads': {
        status: 200,
        body: { ...saved, save: { ...saved.save!, status: 'unchanged', note_reused: true } },
      },
    });
    render(<UploadForm />);
    fireEvent.change(screen.getByLabelText(/business card photo/i), {
      target: { files: [new File(['x'], 'notes.png', { type: 'image/png' })] },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Upload' }));

    expect(await screen.findByText('Note already on the timeline')).toBeInTheDocument();
    expect(screen.queryByText('Note added to the timeline')).not.toBeInTheDocument();
  });
});
