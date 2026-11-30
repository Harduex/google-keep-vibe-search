import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi } from 'vitest';

import { LibrarySyncNotice } from '@/components/LibrarySyncNotice';
import { ImportConflict, LibraryStatus } from '@/types';

const status: LibraryStatus = {
  initialized: true,
  ready: true,
  schema_version: 1,
  corpus_generation: 1,
  document_count: 2,
  source_configured: true,
  source_available: true,
  background_check: 'completed',
  checks_scheduled: 1,
  last_checked_at: null,
  last_error: null,
  pending_conflicts: 0,
  latest_import: null,
};
const conflict: ImportConflict = {
  id: 'synthetic-conflict',
  import_id: 1,
  source_key: 'keep',
  status: 'pending',
  incoming_external_id: 'synthetic-note.json',
  candidate_doc_ids: ['synthetic-doc'],
  reason: 'insufficient-or-conflicting-evidence',
  created_at: '2026-11-29T12:00:00Z',
};
const props = {
  status,
  conflicts: [],
  isBusy: false,
  actionMessage: null,
  error: null,
  onResolveConflict: vi.fn(),
};

describe('LibrarySyncNotice', () => {
  it('stays hidden after successful sync without conflicts', () => {
    const { container } = render(<LibrarySyncNotice {...props} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('notifies about pending notes and submits each review decision', async () => {
    const user = userEvent.setup();
    const onResolveConflict = vi.fn().mockResolvedValue(undefined);
    render(
      <LibrarySyncNotice {...props} conflicts={[conflict]} onResolveConflict={onResolveConflict} />,
    );
    expect(screen.getByRole('status')).toHaveTextContent(
      '1 note needs your review before importing',
    );
    await user.click(screen.getByText('Review import conflicts (1)'));
    await user.click(screen.getByRole('button', { name: 'Update existing note' }));
    expect(onResolveConflict).toHaveBeenLastCalledWith(
      'synthetic-conflict',
      'resolve_match',
      'synthetic-doc',
    );
    await user.click(screen.getByRole('button', { name: 'Import as separate note' }));
    expect(onResolveConflict).toHaveBeenLastCalledWith('synthetic-conflict', 'resolve_new');
    await user.click(screen.getByRole('button', { name: 'Skip this import' }));
    expect(onResolveConflict).toHaveBeenLastCalledWith('synthetic-conflict', 'dismiss');
  });

  it('disables decisions during sync and shows save failures', async () => {
    render(
      <LibrarySyncNotice
        {...props}
        status={{ ...status, background_check: 'running' }}
        conflicts={[conflict]}
        error="Decision could not be saved"
      />,
    );
    expect(screen.getByText('Syncing your Keep export…')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Decision could not be saved');
    expect(screen.getByText('Update existing note')).toBeDisabled();
  });

  it.each(['failed', 'unavailable'] as const)(
    'reports %s sync without hiding the saved library',
    (background_check) => {
      render(<LibrarySyncNotice {...props} status={{ ...status, background_check }} />);
      expect(screen.getByRole('alert')).toHaveTextContent('Your saved library is still available');
    },
  );
});
