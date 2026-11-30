import { renderHook, act, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

import * as dataLayer from '@/hooks/dataLayer';
import { useLibrary } from '@/hooks/useLibrary';

const originalFetch = global.fetch;

const baseStatus = {
  initialized: true,
  ready: true,
  schema_version: 1,
  corpus_generation: 1,
  document_count: 5,
  source_configured: true,
  source_available: true,
  background_check: 'idle',
  checks_scheduled: 1,
  last_checked_at: '2026-11-28T10:00:00Z',
  last_error: null,
  pending_conflicts: 0,
  latest_import: null,
};

describe('useLibrary', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  afterEach(() => {
    global.fetch = originalFetch;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('loads status and conflicts, polls while background_check is running, and invalidates queries when corpus_generation increases', async () => {
    dataLayer.clearCache();
    let statusCall = 0;

    global.fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (input === '/api/library/status') {
        statusCall += 1;
        return {
          ok: true,
          json: async () =>
            statusCall === 1
              ? { ...baseStatus, background_check: 'running', corpus_generation: 1 }
              : {
                  ...baseStatus,
                  background_check: 'idle',
                  corpus_generation: 2,
                  pending_conflicts: 1,
                },
        } as Response;
      }
      if (input === '/api/imports/conflicts') {
        return {
          ok: true,
          json: async () => ({
            conflicts:
              statusCall >= 2
                ? [
                    {
                      id: 'c-1',
                      import_id: 2,
                      source_key: 'keep',
                      status: 'pending',
                      incoming_external_id: 'new.json',
                      candidate_doc_ids: ['doc-1'],
                      reason: 'ambiguous_timestamp',
                      created_at: '2026-11-28T10:01:00Z',
                    },
                  ]
                : [],
          }),
        } as Response;
      }
      return { ok: true, json: async () => ({ notes: [], tags: [] }) } as Response;
    }) as typeof global.fetch;

    await dataLayer.readQuery(dataLayer.QUERY_KEYS.ALL_NOTES).promise;
    await dataLayer.readQuery(dataLayer.QUERY_KEYS.STATS).promise;
    await dataLayer.readQuery(dataLayer.QUERY_KEYS.TAGS).promise;

    const invalidatedKeys: string[] = [];
    const unsubscribe = dataLayer.subscribe((key) => invalidatedKeys.push(key));

    const { result } = renderHook(() => useLibrary(true));

    await waitFor(() => {
      expect(result.current.status?.background_check).toBe('running');
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });

    await waitFor(() => {
      expect(result.current.status?.corpus_generation).toBe(2);
    });

    unsubscribe();

    expect(result.current.conflicts).toHaveLength(1);
    expect(invalidatedKeys).toContain(dataLayer.QUERY_KEYS.ALL_NOTES);
    expect(invalidatedKeys).toContain(dataLayer.QUERY_KEYS.STATS);
    expect(invalidatedKeys).toContain(dataLayer.QUERY_KEYS.TAGS);
  });

  it('refreshes cached views when startup sync finishes before the first status request', async () => {
    const invalidate = vi.spyOn(dataLayer, 'invalidateLibraryQueries');
    global.fetch = vi.fn(async (input: RequestInfo | URL) => ({
      ok: true,
      json: async () =>
        input === '/api/library/status'
          ? { ...baseStatus, background_check: 'completed' }
          : { conflicts: [] },
    })) as unknown as typeof global.fetch;
    renderHook(() => useLibrary(true));
    await waitFor(() => expect(invalidate).toHaveBeenCalledOnce());
  });

  it('supports triggerImport, resolveConflict, createBackup, and restoreBackup', async () => {
    const calls: Array<{ url: string; method: string; body?: string }> = [];
    global.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, method: init?.method || 'GET', body: init?.body as string });
      if (url === '/api/library/status') {
        return { ok: true, json: async () => baseStatus } as Response;
      }
      if (url === '/api/imports/conflicts') {
        return { ok: true, json: async () => ({ conflicts: [] }) } as Response;
      }
      if (url === '/api/library/import') {
        return {
          ok: true,
          json: async () => ({
            source_key: 'keep',
            importer: 'keep-takeout',
            dry_run: false,
            import_id: 2,
            document_count: 6,
            counts: {
              added: 1,
              updated: 0,
              removed: 0,
              unchanged: 5,
              metadata_updated: 0,
              attachments_updated: 0,
              ambiguous: 0,
            },
          }),
        } as Response;
      }
      if (url === '/api/imports/conflicts/c-1/resolve') {
        return { ok: true, json: async () => ({ id: 'c-1', status: 'resolve_match' }) } as Response;
      }
      if (url === '/api/library/backup') {
        return {
          ok: true,
          json: async () => ({ destination_path: 'backups/b1.sqlite3', byte_size: 4096 }),
        } as Response;
      }
      if (url === '/api/library/restore') {
        return { ok: true, json: async () => ({ restored: true, byte_size: 4096 }) } as Response;
      }
      throw new Error(`Unexpected URL: ${url}`);
    }) as typeof global.fetch;

    const { result } = renderHook(() => useLibrary(true));
    await waitFor(() => expect(result.current.status).not.toBeNull());

    await act(async () => {
      await result.current.triggerImport('C:/fake/keep');
      await result.current.resolveConflict('c-1', 'resolve_match', 'doc-1');
      await result.current.createBackup('C:/fake/backup.sqlite3');
      await result.current.restoreBackup('C:/fake/backup.sqlite3');
    });

    expect(calls.some((c) => c.url === '/api/library/import' && c.method === 'POST')).toBe(true);
    expect(
      calls.some((c) => c.url === '/api/imports/conflicts/c-1/resolve' && c.method === 'POST'),
    ).toBe(true);
    expect(calls.some((c) => c.url === '/api/library/backup' && c.method === 'POST')).toBe(true);
    expect(calls.some((c) => c.url === '/api/library/restore' && c.method === 'POST')).toBe(true);
  });

  it('keeps a committed action confirmation when polling supersedes its status refresh', async () => {
    let statusCalls = 0;
    let finishActionRefresh!: (response: Response) => void;
    const statusResponse = () =>
      ({
        ok: true,
        json: async () => ({ ...baseStatus, background_check: 'running' }),
      }) as Response;
    global.fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (input === '/api/library/status') {
        statusCalls += 1;
        if (statusCalls === 2) {
          return new Promise<Response>((resolve) => {
            finishActionRefresh = resolve;
          });
        }
        return statusResponse();
      }
      if (input === '/api/imports/conflicts') {
        return { ok: true, json: async () => ({ conflicts: [] }) } as Response;
      }
      if (input === '/api/imports/conflicts/c-1/resolve') {
        return { ok: true, json: async () => ({ id: 'c-1', status: 'dismissed' }) } as Response;
      }
      throw new Error(`Unexpected URL: ${String(input)}`);
    }) as typeof global.fetch;

    const { result, unmount } = renderHook(() => useLibrary(true));
    await waitFor(() => expect(result.current.status?.background_check).toBe('running'));
    let action!: Promise<void>;
    await act(async () => {
      action = result.current.resolveConflict('c-1', 'dismiss');
    });
    expect(statusCalls).toBe(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(statusCalls).toBeGreaterThanOrEqual(3);
    await act(async () => {
      finishActionRefresh(statusResponse());
      await action;
    });
    expect(result.current.actionMessage).toBe('Conflict decision saved.');
    expect(result.current.isBusy).toBe(false);
    unmount();
  });

  it('validates empty restoreBackup path, parses HTTP error detail, and clears feedback', async () => {
    global.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (input === '/api/library/status') {
        return { ok: true, json: async () => baseStatus } as Response;
      }
      if (input === '/api/imports/conflicts') {
        return { ok: true, json: async () => ({ conflicts: [] }) } as Response;
      }
      if (input === '/api/library/import' && init?.method === 'POST') {
        return {
          ok: false,
          status: 404,
          json: async () => ({ detail: 'import source directory not found' }),
        } as Response;
      }
      throw new Error(`Unexpected URL: ${String(input)}`);
    }) as typeof global.fetch;

    const { result } = renderHook(() => useLibrary(true));
    await waitFor(() => expect(result.current.status).not.toBeNull());

    await act(async () => {
      const emptyRes = await result.current.restoreBackup('   ');
      expect(emptyRes).toBeNull();
    });
    expect(result.current.error).toBe('Backup file path is required.');

    act(() => {
      result.current.clearFeedback();
    });
    expect(result.current.error).toBeNull();

    await act(async () => {
      await result.current.triggerImport('C:/missing');
    });
    expect(result.current.error).toBe('import source directory not found');
  });

  it('does not fetch when enabled=false and cleans up polling interval on unmount', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (input === '/api/library/status') {
        return {
          ok: true,
          json: async () => ({ ...baseStatus, background_check: 'running' }),
        } as Response;
      }
      return { ok: true, json: async () => ({ conflicts: [] }) } as Response;
    });
    global.fetch = fetchMock as typeof global.fetch;

    const disabled = renderHook(() => useLibrary(false));
    expect(fetchMock).not.toHaveBeenCalled();
    disabled.unmount();

    const active = renderHook(() => useLibrary(true));
    await waitFor(() => expect(active.result.current.status?.background_check).toBe('running'));
    const callsBeforeUnmount = fetchMock.mock.calls.length;

    active.unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000);
    });
    expect(fetchMock.mock.calls.length).toBe(callsBeforeUnmount);
  });
});
