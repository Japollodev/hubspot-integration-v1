import type { ContactSaveResult, UploadResponse } from '../../lib/api';

/** "Note added", or "already on the timeline" when a repeat upload reused the first note. */
export function noteText(save: ContactSaveResult): string | null {
  if (!save.note_id) return null;
  return save.note_reused ? 'Note already on the timeline' : 'Note added to the timeline';
}

/** The toast after a save, or null when nothing was saved (the outcome block explains why). */
export function savedMessage(result: UploadResponse): string | null {
  const save = result.save;
  if (!save || !['created', 'updated', 'unchanged'].includes(save.status)) return null;
  let message = `Saved to HubSpot: contact #${save.contact_id}`;
  if (save.note_id) message += save.note_reused ? ', note already on the timeline' : ', note added';
  const conflicts = Object.keys(save.conflicts).length;
  if (conflicts > 0) {
    message += `, ${conflicts} ${conflicts === 1 ? 'field differs' : 'fields differ'} (not changed)`;
  }
  return message;
}

const isHandwritten = (result: UploadResponse) =>
  result.contact?.source_kind === 'handwritten_notes';

/** Handwritten notes are never saved automatically: they wait for the review page. */
export const awaitsReview = (result: UploadResponse) =>
  isHandwritten(result) && result.save?.status === 'needs_review';

/**
 * A review save that failed (HubSpot error) can be tried again from the review page. The
 * server allows it for handwritten uploads only; Discard stays off, because a failed save may
 * have written to HubSpot and Step 8 finds those by their `failed` status.
 */
export const canRetryReview = (result: UploadResponse) =>
  isHandwritten(result) && result.save?.status === 'failed';
