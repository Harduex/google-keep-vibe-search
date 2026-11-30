import { ConflictResolutionAction, ImportConflict, LibraryStatus } from '@/types';

import './styles.css';

interface LibrarySyncNoticeProps {
  status: LibraryStatus | null;
  conflicts: ImportConflict[];
  isBusy: boolean;
  actionMessage: string | null;
  error: string | null;
  onResolveConflict: (
    id: string,
    action: ConflictResolutionAction,
    docId?: string,
  ) => Promise<void>;
}

export const LibrarySyncNotice = ({
  status,
  conflicts,
  isBusy,
  actionMessage,
  error,
  onResolveConflict,
}: LibrarySyncNoticeProps) => {
  const syncing = status?.background_check === 'running';
  let syncIssue: string | null = null;
  if (status?.background_check === 'failed') {
    syncIssue =
      'Keep sync failed. Your saved library is still available. Restart the app to retry.';
  } else if (status?.background_check === 'unavailable' && status.document_count === 0) {
    syncIssue =
      'The Keep export folder is unavailable. Check GOOGLE_KEEP_PATH and restart to import your notes.';
  } else if (status && !status.source_configured && status.document_count === 0) {
    syncIssue = 'Set GOOGLE_KEEP_PATH and restart the app to sync your Keep export.';
  }

  if (!syncing && !syncIssue && !error && conflicts.length === 0 && !actionMessage) {
    return null;
  }

  return (
    <section className="library-sync-notice" aria-label="Keep sync">
      {syncing && <p role="status">Syncing your Keep export…</p>}
      {syncIssue && <p role="alert">{syncIssue}</p>}
      {error && <p role="alert">{error}</p>}
      {actionMessage && <p role="status">{actionMessage}</p>}
      {conflicts.length > 0 && (
        <>
          <p role="status">
            {conflicts.length} {conflicts.length === 1 ? 'note needs' : 'notes need'} your review
            before importing. The importer could not safely match{' '}
            {conflicts.length === 1 ? 'it' : 'them'} to existing notes.
          </p>
          <details>
            <summary>Review import conflicts ({conflicts.length})</summary>
            <ul className="import-conflict-list">
              {conflicts.map((conflict) => (
                <li key={conflict.id}>
                  <strong>{conflict.incoming_external_id}</strong>
                  <div className="import-conflict-actions">
                    {conflict.candidate_doc_ids.map((docId) => (
                      <button
                        key={docId}
                        type="button"
                        disabled={isBusy || syncing}
                        onClick={() => onResolveConflict(conflict.id, 'resolve_match', docId)}
                      >
                        {conflict.candidate_doc_ids.length === 1
                          ? 'Update existing note'
                          : `Update existing note (${docId})`}
                      </button>
                    ))}
                    <button
                      type="button"
                      disabled={isBusy || syncing}
                      onClick={() => onResolveConflict(conflict.id, 'resolve_new')}
                    >
                      Import as separate note
                    </button>
                    <button
                      type="button"
                      disabled={isBusy || syncing}
                      onClick={() => onResolveConflict(conflict.id, 'dismiss')}
                    >
                      Skip this import
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          </details>
        </>
      )}
    </section>
  );
};
