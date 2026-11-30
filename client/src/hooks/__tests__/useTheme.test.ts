import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

import { renderHook, act, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

import { useTheme } from '@/hooks/useTheme';

const originalFetch = global.fetch;

describe('useTheme (server-backed preferences)', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute('data-theme');
  });

  it('uses the cached dark theme before React mounts and while the backend starts', () => {
    localStorage.setItem('theme', 'DARK');
    const html = readFileSync('index.html', 'utf8');
    const script = new DOMParser()
      .parseFromString(html, 'text/html')
      .querySelector('#theme-bootstrap');
    expect(script).not.toBeNull();
    runInNewContext(script!.textContent!, { localStorage, document });
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');

    global.fetch = vi.fn();
    const { result } = renderHook(() => useTheme(false));
    expect(result.current.theme).toBe('DARK');
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(global.fetch).not.toHaveBeenCalled();
  });

  afterEach(() => {
    global.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it('waits for backend readiness before restoring the saved dark theme', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ theme: 'DARK' }),
    });
    global.fetch = fetchMock;

    const { result, rerender } = renderHook(({ ready }) => useTheme(ready), {
      initialProps: { ready: false },
    });

    expect(fetchMock).not.toHaveBeenCalled();

    rerender({ ready: true });

    await waitFor(() => expect(result.current.theme).toBe('DARK'));
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith('/api/preferences', { method: 'GET' });
  });

  it('replaces a stale startup theme with the server preference', async () => {
    document.documentElement.setAttribute('data-theme', 'dark');
    global.fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ theme: 'LIGHT' }) });
    const { result } = renderHook(() => useTheme());

    await waitFor(() => expect(result.current.theme).toBe('LIGHT'));
    expect(localStorage.getItem('theme')).toBe('LIGHT');
    expect(document.documentElement.getAttribute('data-theme')).toBe('light');
  });

  it('still loads server preferences when browser storage is disabled', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('Storage disabled');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('Storage disabled');
    });
    const html = readFileSync('index.html', 'utf8');
    const script = new DOMParser()
      .parseFromString(html, 'text/html')
      .querySelector('#theme-bootstrap');
    expect(() => runInNewContext(script!.textContent!, { localStorage, document })).not.toThrow();
    global.fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ theme: 'DARK' }) });
    const { result } = renderHook(() => useTheme());

    await waitFor(() => expect(result.current.theme).toBe('DARK'));
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
  });

  it('restores the server theme and updates the startup cache without PATCHing on mount', async () => {
    const getItemSpy = vi.spyOn(Storage.prototype, 'getItem');
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem');

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (input === '/api/preferences' && (!init?.method || init.method === 'GET')) {
        return {
          ok: true,
          json: async () => ({ theme: 'DARK' }),
        } as Response;
      }
      throw new Error(`Unexpected fetch: ${String(input)} ${init?.method}`);
    });
    global.fetch = fetchMock as typeof global.fetch;

    const { result } = renderHook(() => useTheme());

    await waitFor(() => {
      expect(result.current.theme).toBe('DARK');
    });

    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(getItemSpy).not.toHaveBeenCalled();
    expect(setItemSpy).toHaveBeenLastCalledWith('theme', 'DARK');
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith('/api/preferences', expect.anything());
  });

  it('calls PATCH /api/preferences only inside toggleTheme and updates data-theme', async () => {
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem');

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (input === '/api/preferences' && init?.method === 'PATCH') {
        const body = JSON.parse(init.body as string);
        return {
          ok: true,
          json: async () => ({ theme: body.theme }),
        } as Response;
      }
      return {
        ok: true,
        json: async () => ({ theme: 'LIGHT' }),
      } as Response;
    });
    global.fetch = fetchMock as typeof global.fetch;

    const { result } = renderHook(() => useTheme());

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
    expect(result.current.theme).toBe('LIGHT');
    expect(document.documentElement.getAttribute('data-theme')).toBe('light');

    await act(async () => {
      result.current.toggleTheme();
    });

    expect(result.current.theme).toBe('DARK');
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(setItemSpy).toHaveBeenLastCalledWith('theme', 'DARK');

    const patchCalls = fetchMock.mock.calls.filter(([, init]) => init?.method === 'PATCH');
    expect(patchCalls).toHaveLength(1);
    expect(patchCalls[0][0]).toBe('/api/preferences');
    expect(JSON.parse(patchCalls[0][1]!.body as string)).toEqual({ theme: 'DARK' });
  });
});
