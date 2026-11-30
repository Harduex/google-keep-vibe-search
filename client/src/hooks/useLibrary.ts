import { useCallback, useEffect, useRef, useState } from 'react';

import { API_ROUTES } from '@/const';
import {
  ConflictResolutionAction,
  ImportConflict,
  LibraryBackupResult,
  LibraryImportResult,
  LibraryRestoreResult,
  LibraryStatus,
} from '@/types';

import { invalidateLibraryQueries } from './dataLayer';

const POLL_INTERVAL_MS = 2000;

async function parseErrorMessage(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body?.detail === 'string' && body.detail) {
      return body.detail;
    }
  } catch {
    // Ignore JSON parse errors and fall back to status text.
  }
  return `Request failed (${response.status})`;
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
  return (await response.json()) as T;
}

export interface UseLibraryResult {
  status: LibraryStatus | null;
  conflicts: ImportConflict[];
  isLoading: boolean;
  isBusy: boolean;
  actionMessage: string | null;
  error: string | null;
  clearFeedback: () => void;
  refreshStatus: () => Promise<boolean>;
  triggerImport: (path?: string) => Promise<LibraryImportResult | null>;
  resolveConflict: (
    conflictId: string,
    action: ConflictResolutionAction,
    docId?: string,
  ) => Promise<void>;
  createBackup: (destinationPath?: string) => Promise<LibraryBackupResult | null>;
  restoreBackup: (backupPath: string) => Promise<LibraryRestoreResult | null>;
}

export const useLibrary = (enabled = true): UseLibraryResult => {
  const [status, setStatus] = useState<LibraryStatus | null>(null);
  const [conflicts, setConflicts] = useState<ImportConflict[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [isBusy, setIsBusy] = useState(false);
  const [actionMessage, setActionMessage] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);

  const prevGenerationRef = useRef<number | null>(null);
  const mountedRef = useRef(true);
  const refreshSeqRef = useRef(0);
  const busyRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const refreshStatus = useCallback(async (): Promise<boolean> => {
    if (!enabled) {
      return false;
    }
    const seq = ++refreshSeqRef.current;
    setIsLoading(true);
    try {
      const [nextStatus, conflictPayload] = await Promise.all([
        requestJson<LibraryStatus>(API_ROUTES.LIBRARY_STATUS),
        requestJson<{ conflicts?: ImportConflict[] }>(API_ROUTES.IMPORT_CONFLICTS),
      ]);

      if (!mountedRef.current || seq !== refreshSeqRef.current) {
        return false;
      }

      const previousGen = prevGenerationRef.current;
      prevGenerationRef.current = nextStatus.corpus_generation;
      if (
        (previousGen !== null && nextStatus.corpus_generation > previousGen) ||
        (previousGen === null && nextStatus.background_check === 'completed')
      ) {
        invalidateLibraryQueries();
      }

      setStatus(nextStatus);
      setConflicts(conflictPayload.conflicts ?? []);
      setStatusError(null);
      return true;
    } catch (err) {
      if (mountedRef.current && seq === refreshSeqRef.current) {
        setStatusError(err instanceof Error ? err.message : 'Failed to load library status');
      }
      return false;
    } finally {
      if (mountedRef.current && seq === refreshSeqRef.current) {
        setIsLoading(false);
      }
    }
  }, [enabled]);

  useEffect(() => {
    if (enabled) {
      void refreshStatus();
    }
  }, [enabled, refreshStatus]);

  useEffect(() => {
    if (!enabled || status?.background_check !== 'running') {
      return;
    }
    const timer = setInterval(() => {
      void refreshStatus();
    }, POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [enabled, status?.background_check, refreshStatus]);

  const clearFeedback = useCallback(() => {
    setActionMessage(null);
    setActionError(null);
    setStatusError(null);
  }, []);

  const runAction = useCallback(
    async <T>(options: {
      fallbackError: string;
      refresh?: boolean;
      execute: () => Promise<T>;
      getSuccessMessage: (result: T) => string;
    }): Promise<T | null> => {
      if (busyRef.current) {
        return null;
      }
      busyRef.current = true;
      setIsBusy(true);
      setActionError(null);
      setActionMessage(null);
      try {
        const result = await options.execute();
        if (options.refresh) {
          invalidateLibraryQueries();
          await refreshStatus();
        }
        if (mountedRef.current) {
          setActionMessage(options.getSuccessMessage(result));
        }
        return result;
      } catch (err) {
        if (mountedRef.current) {
          setActionError(err instanceof Error ? err.message : options.fallbackError);
        }
        return null;
      } finally {
        busyRef.current = false;
        if (mountedRef.current) {
          setIsBusy(false);
        }
      }
    },
    [refreshStatus],
  );

  const triggerImport = useCallback(
    (path?: string): Promise<LibraryImportResult | null> => {
      const trimmed = path?.trim();
      return runAction({
        fallbackError: 'Import failed',
        refresh: true,
        execute: () =>
          requestJson<LibraryImportResult>(API_ROUTES.LIBRARY_IMPORT, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(trimmed ? { path: trimmed } : {}),
          }),
        getSuccessMessage: (result) =>
          `Import complete: +${result.counts.added} added, ${result.counts.updated} updated, ${result.counts.ambiguous} ambiguous.`,
      });
    },
    [runAction],
  );

  const resolveConflict = useCallback(
    async (conflictId: string, action: ConflictResolutionAction, docId?: string): Promise<void> => {
      await runAction({
        fallbackError: 'Failed to resolve conflict',
        refresh: true,
        execute: () =>
          requestJson(`${API_ROUTES.IMPORT_CONFLICTS}/${encodeURIComponent(conflictId)}/resolve`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(docId ? { action, doc_id: docId } : { action }),
          }),
        getSuccessMessage: () => 'Conflict decision saved.',
      });
    },
    [runAction],
  );

  const createBackup = useCallback(
    (destinationPath?: string): Promise<LibraryBackupResult | null> => {
      const trimmed = destinationPath?.trim();
      return runAction({
        fallbackError: 'Backup failed',
        execute: () =>
          requestJson<LibraryBackupResult>(API_ROUTES.LIBRARY_BACKUP, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(trimmed ? { destination_path: trimmed } : {}),
          }),
        getSuccessMessage: (result) => `Backup created (${result.byte_size} bytes).`,
      });
    },
    [runAction],
  );

  const restoreBackup = useCallback(
    (backupPath: string): Promise<LibraryRestoreResult | null> => {
      const trimmed = backupPath.trim();
      if (!trimmed) {
        setActionError('Backup file path is required.');
        return Promise.resolve(null);
      }
      return runAction({
        fallbackError: 'Restore failed',
        refresh: true,
        execute: () =>
          requestJson<LibraryRestoreResult>(API_ROUTES.LIBRARY_RESTORE, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ backup_path: trimmed }),
          }),
        getSuccessMessage: () => 'Library restored successfully.',
      });
    },
    [runAction],
  );

  return {
    status,
    conflicts,
    isLoading,
    isBusy,
    actionMessage,
    error: actionError ?? statusError,
    clearFeedback,
    refreshStatus,
    triggerImport,
    resolveConflict,
    createBackup,
    restoreBackup,
  };
};
