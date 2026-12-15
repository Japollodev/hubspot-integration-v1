import type { FieldEvidence, SourceKind } from '../../lib/api';

export const sourceKindLabel: Record<SourceKind, string> = {
  business_card: 'Business card',
  handwritten_notes: 'Handwritten notes',
  unknown: 'Unrecognized upload',
};

const legibilityText: Record<FieldEvidence['legibility'], string> = {
  clear: 'Read clearly',
  partial: 'Partly readable',
  unreadable: 'Unreadable',
  absent: 'Not on the card',
};

/** Why a field is blank, from the extractor's evidence — e.g. Unreadable — read as "ada.lov??@…" (blurred). */
export function evidenceText(ev: FieldEvidence): string {
  let text = legibilityText[ev.legibility];
  if (ev.source_text && ev.legibility !== 'absent') text += ` — read as “${ev.source_text}”`;
  if (ev.note) text += ` (${ev.note})`;
  return text;
}

/** On the photo, but not read reliably: the review page highlights these. */
export const isUnclear = (ev: FieldEvidence | undefined) =>
  ev?.legibility === 'partial' || ev?.legibility === 'unreadable';
