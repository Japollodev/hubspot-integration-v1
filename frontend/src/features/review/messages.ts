import type { UploadResponse } from '../../lib/api';

/** The toast after a save, or null when nothing was saved (the outcome block explains why). */
export function savedMessage(result: UploadResponse): string | null {
  const save = result.save;
  if (!save || !['created', 'updated', 'unchanged'].includes(save.status)) return null;
  let message = `Saved to HubSpot: contact #${save.contact_id}`;
  if (save.note_id) message += ', note added';
  const conflicts = Object.keys(save.conflicts).length;
  if (conflicts > 0) {
    message += `, ${conflicts} ${conflicts === 1 ? 'field differs' : 'fields differ'} (not changed)`;
  }
  return message;
}
