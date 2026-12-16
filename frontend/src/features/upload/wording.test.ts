import cases from '../../lib/wording-cases.json';
import type { ContactLookupResult, ContactSaveResult, FieldEvidence } from '../../lib/api';
import { noteText } from '../review/messages';
import { evidenceText } from './evidence';
import { lookupText, saveStatusText } from './wording';

/** Step 6: the same cases run against backend/app/services/pdf/wording.py (pytest). */

const saveDefaults = {
  contact_id: null,
  record_url: null,
  filled_fields: [],
  conflicts: {},
  note_id: null,
  note_reused: false,
  note_text: null,
  reason: null,
  corrections: {},
};

const asSave = (input: object) => ({ ...saveDefaults, ...input }) as unknown as ContactSaveResult;

describe('wording shared with the PDF', () => {
  it.each(cases.lookup)('lookup $expected', ({ input, expected }) => {
    const crm = { email: null, contact_id: null, record_url: null, reason: null, ...input };
    expect(lookupText(crm as ContactLookupResult)).toBe(expected);
  });

  it.each(cases.save)('save $expected', ({ input, expected }) => {
    expect(saveStatusText(asSave(input))).toBe(expected);
  });

  it.each(cases.note)('note $expected', ({ input, expected }) => {
    expect(noteText(asSave(input))).toBe(expected);
  });

  it.each(cases.evidence)('evidence $expected', ({ input, expected }) => {
    const ev = { source_text: null, note: null, ...input } as FieldEvidence;
    expect(evidenceText(ev)).toBe(expected);
  });
});
