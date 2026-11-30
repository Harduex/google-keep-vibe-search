import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { useSearch } from '@/hooks/useSearch';
import { Note } from '@/types';

const note: Note = {
  id: '1',
  title: 'T',
  content: 'C',
  created: '2025-01-01T00:00:00Z',
  edited: '2025-01-02T00:00:00Z',
  archived: false,
  pinned: false,
  color: 'DEFAULT',
  score: 0.5,
  tags: [],
};

describe('useSearch.clearSearch', () => {
  it('resets results, refinement and hasSearched', () => {
    const { result } = renderHook(() => useSearch());

    // setResults is the fetch-free way to enter the searched state (image search uses it).
    act(() => {
      result.current.setResults([note]);
      result.current.refineResults('kw');
    });
    expect(result.current.hasSearched).toBe(true);

    act(() => {
      result.current.clearSearch();
    });

    expect(result.current.query).toBe('');
    expect(result.current.results).toEqual([]);
    expect(result.current.originalResults).toEqual([]);
    expect(result.current.hasSearched).toBe(false);
    expect(result.current.refinementKeywords).toBe('');
  });

  it('clears previous text query and refinement when setResults sets image search results', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ results: [note] }),
      }),
    );
    const { result } = renderHook(() => useSearch());
    await act(async () => {
      await result.current.performSearch('old query');
    });
    expect(result.current.query).toBe('old query');

    act(() => {
      result.current.setResults([note]);
    });
    expect(result.current.query).toBe('');
    expect(result.current.refinementKeywords).toBe('');
    vi.unstubAllGlobals();
  });
});
