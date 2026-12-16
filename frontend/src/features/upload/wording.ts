import type { ContactLookupResult, ContactSaveResult } from '../../lib/api';

/**
 * Status text shared with the Step 6 PDF. The backend twin is
 * `backend/app/services/pdf/wording.py`; `lib/wording-cases.json` holds cases that BOTH test
 * suites check, so the page and the PDF can't drift apart.
 */

const inlineLabel = (name: string) => name.replace(/_/g, ' ');

/** "Existing contact #42", "New contact (not in HubSpot yet)", ... */
export function lookupText(crm: ContactLookupResult): string {
  switch (crm.status) {
    case 'matched':
      return `Existing contact #${crm.contact_id}`;
    case 'no_match':
      return 'New contact (not in HubSpot yet)';
    case 'not_checked':
      return crm.reason ? `Not checked: ${crm.reason}` : 'Not checked';
    case 'failed':
      return crm.reason ? `Lookup failed: ${crm.reason}` : 'Lookup failed';
  }
}

/** "Created contact #77", "Needs review: reason", ... */
export function saveStatusText(save: ContactSaveResult): string {
  const reason = save.reason ? `: ${save.reason}` : '';
  switch (save.status) {
    case 'pending':
      return 'Save did not finish; check HubSpot before retrying';
    case 'created':
      return `Created contact #${save.contact_id}`;
    case 'updated':
      return `Updated contact #${save.contact_id}: filled ${save.filled_fields.map(inlineLabel).join(', ')}`;
    case 'unchanged':
      return Object.keys(save.conflicts).length > 0
        ? `Not changed (#${save.contact_id})`
        : `Already up to date (#${save.contact_id})`;
    case 'needs_review':
      return `Needs review${reason}`;
    case 'blocked':
      return `Not saved${reason}`;
    case 'failed':
      return `Save failed${reason}`;
    case 'skipped':
      return 'Discarded: nothing was saved to HubSpot';
  }
}
