import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { clearCache } from '@/hooks/dataLayer';
import * as backendHook from '@/hooks/useBackendReady';
import * as libraryHook from '@/hooks/useLibrary';
import * as statsHook from '@/hooks/useStats';
import * as themeHook from '@/hooks/useTheme';

import App from '../App';

const originalFetch = global.fetch;

const baseLibraryResult = {
  status: {
    initialized: true,
    ready: true,
    schema_version: 1,
    corpus_generation: 1,
    document_count: 5,
    source_configured: true,
    source_available: true,
    background_check: 'idle',
    checks_scheduled: 1,
    last_checked_at: null,
    last_error: null,
    pending_conflicts: 0,
    latest_import: null,
  },
  conflicts: [],
  isLoading: false,
  isBusy: false,
  actionMessage: null,
  error: null,
  clearFeedback: vi.fn(),
  refreshStatus: vi.fn(),
  triggerImport: vi.fn(),
  resolveConflict: vi.fn(),
  createBackup: vi.fn(),
  restoreBackup: vi.fn(),
};

describe('App loading behavior', () => {
  beforeEach(() => {
    clearCache();
    vi.restoreAllMocks();
    global.fetch = vi.fn(async () => ({
      ok: true,
      json: async () => ({ notes: [], tags: [], excluded_tags: [] }),
    })) as unknown as typeof global.fetch;
    vi.spyOn(themeHook, 'useTheme').mockReturnValue({
      theme: 'LIGHT',
      toggleTheme: vi.fn(),
    });
    vi.spyOn(libraryHook, 'useLibrary').mockReturnValue(baseLibraryResult);
  });

  afterEach(() => {
    global.fetch = originalFetch;
  });

  it('shows loading screen while backend is not yet ready', () => {
    vi.spyOn(backendHook, 'useBackendReady').mockReturnValue({ ready: false, error: null });
    vi.spyOn(statsHook, 'useStats').mockReturnValue({
      stats: null,
      isLoading: false,
      error: null,
      refetchStats: vi.fn(),
    });

    render(<App />);
    expect(screen.getByTestId('loading-screen')).toBeInTheDocument();
    expect(screen.getByText(/Indexing your notes/i)).toBeInTheDocument();
  });

  it('renders main chrome when backend is ready', async () => {
    vi.spyOn(backendHook, 'useBackendReady').mockReturnValue({ ready: true, error: null });
    vi.spyOn(statsHook, 'useStats').mockReturnValue({
      stats: {
        total_notes: 0,
        archived_notes: 0,
        pinned_notes: 0,
        image_search: { enabled: false },
      },
      isLoading: false,
      error: null,
      refetchStats: vi.fn(),
    });

    await act(async () => {
      render(<App />);
    });
    expect(screen.getByText('Google Keep Vibe Search')).toBeInTheDocument();
    expect(screen.getByText('0 notes loaded')).toBeInTheDocument();
  });

  it('shows automatic sync for an empty library without manual library controls', async () => {
    vi.spyOn(backendHook, 'useBackendReady').mockReturnValue({ ready: true, error: null });
    vi.spyOn(statsHook, 'useStats').mockReturnValue({
      stats: {
        total_notes: 0,
        archived_notes: 0,
        pinned_notes: 0,
        image_search: { enabled: false },
      },
      isLoading: false,
      error: null,
      refetchStats: vi.fn(),
    });
    vi.spyOn(libraryHook, 'useLibrary').mockReturnValue({
      ...baseLibraryResult,
      status: { ...baseLibraryResult.status, document_count: 0, background_check: 'running' },
    });

    await act(async () => {
      render(<App />);
    });
    expect(screen.queryByRole('region', { name: /Library onboarding/i })).not.toBeInTheDocument();

    expect(
      screen.queryByRole('button', { name: /Open library settings/i }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: /Library management/i })).not.toBeInTheDocument();
    expect(screen.getByText(/Syncing your Keep export/i)).toBeInTheDocument();
  });
});
