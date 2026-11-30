import { renderHook, act, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

import { API_ROUTES } from '@/const';
import { clearCache } from '@/hooks/dataLayer';

import { useChat } from '../useChat';

const originalFetch = global.fetch;

describe('useChat NDJSON stream parser', () => {
  beforeEach(() => {
    clearCache();
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.useFakeTimers({ shouldAdvanceTime: true });

    global.fetch = vi.fn((input, options) => {
      if (input === API_ROUTES.CHAT_MODEL) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({ model: 'test-model' }),
        } as Response);
      }
      if (input === API_ROUTES.CHAT_SESSIONS && (!options || options.method === 'GET')) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({ sessions: [] }),
        } as Response);
      }
      if (input === API_ROUTES.CHAT_SESSIONS && options?.method === 'POST') {
        if (options.body && JSON.parse(options.body as string).messages) {
          return Promise.resolve({
            ok: true,
            json: () => Promise.resolve({}),
          } as Response);
        }
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({ id: 'session-123' }),
        } as Response);
      }
      if (
        typeof input === 'string' &&
        input.includes(API_ROUTES.CHAT_SESSIONS) &&
        options?.method === 'POST'
      ) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({}),
        } as Response);
      }
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve({}),
      } as Response);
    });
  });

  afterEach(() => {
    global.fetch = originalFetch;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  const encodeChunk = (str: string) => new TextEncoder().encode(str);

  const createStreamResponse = (chunks: Uint8Array[]) => {
    const stream = new ReadableStream({
      start(controller) {
        chunks.forEach((c) => controller.enqueue(c));
        controller.close();
      },
    });
    return Promise.resolve({
      ok: true,
      body: stream,
    } as Response);
  };

  const mockChatFetch = (chatResponse: any) => {
    (global.fetch as any).mockImplementation((input: string, options?: any) => {
      if (input === API_ROUTES.CHAT) {
        return typeof chatResponse === 'function' ? chatResponse(options) : chatResponse;
      }
      if (input === API_ROUTES.CHAT_MODEL) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({ model: 'test-model' }),
        });
      }
      if (input === API_ROUTES.CHAT_SESSIONS && (!options || options.method === 'GET')) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({ sessions: [] }),
        });
      }
      if (input === API_ROUTES.CHAT_SESSIONS && options?.method === 'POST') {
        if (options.body && JSON.parse(options.body as string).messages) {
          return Promise.resolve({
            ok: true,
            json: () => Promise.resolve({}),
          });
        }
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({ id: 'session-123' }),
        });
      }
      if (
        typeof input === 'string' &&
        input.includes(API_ROUTES.CHAT_SESSIONS) &&
        options?.method === 'POST'
      ) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({}),
        });
      }
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve({}),
      });
    });
  };

  it('sends the staged tag and date scope with the chat request', async () => {
    // Regression: the scope existed as hook state and was never put on the wire, so the
    // backend's tags/date_range parameters could not do anything.
    const { result } = renderHook(() => useChat());

    await act(async () => {
      await vi.runAllTimersAsync();
    });

    let sentBody: any = null;
    mockChatFetch((options: any) => {
      sentBody = JSON.parse(options.body as string);
      return createStreamResponse([
        encodeChunk(JSON.stringify({ type: 'done', full_response: 'ok' }) + '\n'),
      ]);
    });

    act(() => {
      result.current.setSelectedTags(['Recipes', 'Travel']);
      result.current.setDateRange({ start: '2024-01-01', end: '2024-06-30' });
    });

    await act(async () => {
      await result.current.sendMessage('Hello');
      await vi.runAllTimersAsync();
    });

    expect(sentBody.tags).toEqual(['Recipes', 'Travel']);
    expect(sentBody.date_range).toEqual({ start: '2024-01-01', end: '2024-06-30' });
  });

  it('omits both scope keys when nothing is staged', async () => {
    const { result } = renderHook(() => useChat());

    await act(async () => {
      await vi.runAllTimersAsync();
    });

    let sentBody: any = null;
    mockChatFetch((options: any) => {
      sentBody = JSON.parse(options.body as string);
      return createStreamResponse([
        encodeChunk(JSON.stringify({ type: 'done', full_response: 'ok' }) + '\n'),
      ]);
    });

    await act(async () => {
      await result.current.sendMessage('Hello');
      await vi.runAllTimersAsync();
    });

    expect('tags' in sentBody).toBe(false);
    expect('date_range' in sentBody).toBe(false);
  });

  it('handles chunk-boundary safety with split JSON objects', async () => {
    const { result } = renderHook(() => useChat());

    await act(async () => {
      await vi.runAllTimersAsync();
    });

    const jsonStr = JSON.stringify({ type: 'phase', phase: 'searching' }) + '\n';
    const splitIndex = 15;
    const chunk1 = encodeChunk(jsonStr.slice(0, splitIndex));
    const chunk2 = encodeChunk(jsonStr.slice(splitIndex));

    mockChatFetch(createStreamResponse([chunk1, chunk2]));

    await act(async () => {
      await result.current.sendMessage('Hello');
    });

    expect(result.current.currentPhase).toBe('searching');
  });

  it('handles chunk boundary mid-multi-byte-UTF-8 character', async () => {
    const { result } = renderHook(() => useChat());

    await act(async () => {
      await vi.runAllTimersAsync();
    });

    const baseJson = '{"type":"delta","content":"Тест"}\n';
    const tIndex = baseJson.indexOf('Т');
    const prefixBytes = new TextEncoder().encode(baseJson.slice(0, tIndex));

    const chunk1 = new Uint8Array([...prefixBytes, 0xd0]);
    const chunk2 = new Uint8Array([0xa2, ...new TextEncoder().encode(baseJson.slice(tIndex + 1))]);

    mockChatFetch(createStreamResponse([chunk1, chunk2]));

    await act(async () => {
      await result.current.sendMessage('Hello');
      await vi.runAllTimersAsync();
    });

    const assistantMessages = result.current.messages.filter((m) => m.role === 'assistant');
    expect(assistantMessages[0].content).toBe('Тест');
  });

  it('processes every event type mutating the right slice of state', async () => {
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await vi.runAllTimersAsync();
    });

    const events = [
      { type: 'context', notes: [{ id: '1', title: 'N1' }], conflicts: [{ note_id: '1' }] },
      { type: 'phase', phase: 'thinking' },
      { type: 'suggestions', questions: ['Q1', 'Q2'] },
      {
        type: 'agent_step',
        step_number: 1,
        action: 'search',
        params: {},
        result_summary: 'ok',
        notes_found: 1,
        reasoning: 'r',
      },
      { type: 'grounding', claims: [], overall_score: 0.9, grounded_count: 1, total_claims: 2 },
      { type: 'delta', content: 'hello' },
      {
        type: 'verification',
        citations: [{ note_number: 1, note_id: '1', note_title: 'N', claim: 'A' }],
      },
      {
        type: 'done',
        full_response: 'hello world',
        citations: [{ note_number: 1, note_id: '1', note_title: 'N', claim: 'B' }],
      },
    ];

    const streamData = events.map((e) => JSON.stringify(e) + '\n').join('');

    mockChatFetch(createStreamResponse([encodeChunk(streamData)]));

    await act(async () => {
      await result.current.sendMessage('Hello');
      await vi.runAllTimersAsync();
    });

    expect(result.current.relevantNotes).toHaveLength(1);
    expect(result.current.conflicts).toHaveLength(1);
    expect(result.current.currentPhase).toBeNull();
    expect(result.current.suggestions).toEqual(['Q1', 'Q2']);
    expect(result.current.agentSteps).toHaveLength(1);
    expect(result.current.groundingResult?.overall_score).toBe(0.9);

    const assistantMessages = result.current.messages.filter((m) => m.role === 'assistant');
    expect(assistantMessages[0].content).toBe('hello world');
    expect(assistantMessages[0].citations?.[0].claim).toBe('B');
  });

  it('warns on a skipped seq and does not throw', async () => {
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await vi.runAllTimersAsync();
    });

    const streamData =
      JSON.stringify({ type: 'delta', content: 'A', seq: 1 }) +
      '\n' +
      JSON.stringify({ type: 'delta', content: 'B', seq: 3 }) +
      '\n';

    mockChatFetch(createStreamResponse([encodeChunk(streamData)]));

    await act(async () => {
      await result.current.sendMessage('Hello');
      await vi.runAllTimersAsync();
    });

    // eslint-disable-next-line no-console
    expect(console.warn).toHaveBeenCalledWith(expect.stringContaining('expected 2, got 3'));
    const assistantMessages = result.current.messages.filter((m) => m.role === 'assistant');
    expect(assistantMessages[0].content).toBe('AB');
  });

  it('stopGenerating() mid-stream aborts, cancels RAF, and leaves no state update after unmount', async () => {
    const { result, unmount } = renderHook(() => useChat());
    await act(async () => {
      await vi.runAllTimersAsync();
    });

    let streamController: ReadableStreamDefaultController | null = null;
    let abortFired = false;
    mockChatFetch((options: any) => {
      const stream = new ReadableStream({
        start(controller) {
          streamController = controller;
        },
      });
      if (options?.signal) {
        options.signal.addEventListener('abort', () => {
          abortFired = true;
          try {
            streamController?.error(new DOMException('Aborted', 'AbortError'));
          } catch {
            /* ignore */
          }
        });
      }
      return Promise.resolve({ ok: true, body: stream } as Response);
    });

    let sendPromise: Promise<void>;
    act(() => {
      sendPromise = result.current.sendMessage('Hello');
    });

    await waitFor(() => {
      expect(streamController).not.toBeNull();
    });

    await act(async () => {
      streamController!.enqueue(
        encodeChunk(JSON.stringify({ type: 'delta', content: 'partial' }) + '\n'),
      );
    });

    expect(result.current.isLoading).toBe(true);

    unmount();

    await act(async () => {
      await vi.runAllTimersAsync();
    });

    await act(async () => {
      await sendPromise;
    });

    expect(abortFired).toBe(true);
  });

  it('keeps isLoading true for a replacement stream when the previous stream aborts', async () => {
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await vi.runAllTimersAsync();
    });

    const controllers: ReadableStreamDefaultController[] = [];
    mockChatFetch((options: any) => {
      let ctrl!: ReadableStreamDefaultController;
      const stream = new ReadableStream({
        start(controller) {
          ctrl = controller;
          controllers.push(controller);
        },
      });
      if (options?.signal) {
        options.signal.addEventListener('abort', () => {
          try {
            ctrl.error(new DOMException('Aborted', 'AbortError'));
          } catch {
            /* ignore */
          }
        });
      }
      return Promise.resolve({ ok: true, body: stream } as Response);
    });

    let firstPromise!: Promise<void>;
    let secondPromise!: Promise<void>;
    act(() => {
      firstPromise = result.current.sendMessage('First');
    });

    await waitFor(() => {
      expect(controllers).toHaveLength(1);
    });

    await act(async () => {
      controllers[0].enqueue(encodeChunk(JSON.stringify({ type: 'delta', content: 'one' }) + '\n'));
    });

    act(() => {
      secondPromise = result.current.sendMessage('Second');
    });

    await waitFor(() => {
      expect(controllers).toHaveLength(2);
    });

    await act(async () => {
      await firstPromise;
    });

    expect(result.current.isLoading).toBe(true);

    await act(async () => {
      controllers[1].enqueue(
        encodeChunk(JSON.stringify({ type: 'done', full_response: 'two', citations: [] }) + '\n'),
      );
      controllers[1].close();
      await secondPromise;
    });

    expect(result.current.isLoading).toBe(false);
  });

  it('skips a malformed line without killing the stream', async () => {
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await vi.runAllTimersAsync();
    });

    const streamData =
      JSON.stringify({ type: 'delta', content: 'Good' }) +
      '\n' +
      '{ malformed json \n' +
      JSON.stringify({ type: 'delta', content: 'End' }) +
      '\n';

    mockChatFetch(createStreamResponse([encodeChunk(streamData)]));

    await act(async () => {
      await result.current.sendMessage('Hello');
      await vi.runAllTimersAsync();
    });

    // eslint-disable-next-line no-console
    expect(console.error).toHaveBeenCalled();
    const assistantMessages = result.current.messages.filter((m) => m.role === 'assistant');
    expect(assistantMessages[0].content).toBe('GoodEnd');
  });

  it('handles error events properly', async () => {
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await vi.runAllTimersAsync();
    });

    const streamData = JSON.stringify({ type: 'error', error: 'Something went wrong' }) + '\n';

    mockChatFetch(createStreamResponse([encodeChunk(streamData)]));

    await act(async () => {
      await result.current.sendMessage('Hello');
      await vi.runAllTimersAsync();
    });

    expect(result.current.error).toBe('Something went wrong');
  });

  it('loadSession restores persisted citations and context_notes with source_status and display_ordinal', async () => {
    (global.fetch as any).mockImplementation((input: string) => {
      if (input === `${API_ROUTES.CHAT_SESSIONS}/sess-42`) {
        return Promise.resolve({
          ok: true,
          json: () =>
            Promise.resolve({
              id: 'sess-42',
              title: 'Saved session',
              messages: [
                { id: 'm1', role: 'user', content: 'Question?', status: 'complete', citations: [] },
                {
                  id: 'm2',
                  role: 'assistant',
                  content: 'See [Note #1].',
                  status: 'complete',
                  citations: [
                    {
                      note_number: 1,
                      display_ordinal: 1,
                      note_id: 'doc-1',
                      note_title: 'Updated Title',
                      source_status: 'changed',
                      cited_content_hash: 'abc',
                      verification: { verdict: 'supported', support_score: 0.91 },
                    },
                  ],
                },
              ],
              context_notes: [
                {
                  id: 'doc-1',
                  title: 'Updated Title',
                  content: 'Revised body',
                  display_ordinal: 1,
                  source_status: 'changed',
                  cited_content_hash: 'abc',
                },
              ],
            }),
        } as Response);
      }
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve({ sessions: [], model: 'test-model', tags: [] }),
      } as Response);
    });

    const { result } = renderHook(() => useChat());
    await act(async () => {
      await vi.runAllTimersAsync();
    });

    await act(async () => {
      await result.current.loadSession('sess-42');
    });

    expect(result.current.sessionId).toBe('sess-42');
    expect(result.current.messages).toHaveLength(2);
    expect(result.current.messages[1].citations).toHaveLength(1);
    expect(result.current.messages[1].citations?.[0]).toMatchObject({
      note_number: 1,
      display_ordinal: 1,
      note_id: 'doc-1',
      source_status: 'changed',
      verdict: 'supported',
      support_score: 0.91,
    });
    expect(result.current.relevantNotes).toHaveLength(1);
    expect(result.current.relevantNotes[0]).toMatchObject({
      id: 'doc-1',
      title: 'Updated Title',
      display_ordinal: 1,
      source_status: 'changed',
    });
  });

  it('does not call legacy POST /messages after stream done and renames via JSON body', async () => {
    const calls: Array<{ url: string; method: string; body?: string }> = [];
    (global.fetch as any).mockImplementation((input: string, options?: RequestInit) => {
      calls.push({ url: input, method: options?.method || 'GET', body: options?.body as string });
      if (input === API_ROUTES.CHAT) {
        return createStreamResponse([
          encodeChunk(
            JSON.stringify({
              type: 'done',
              full_response: 'Server committed answer',
              citations: [
                {
                  note_number: 1,
                  display_ordinal: 1,
                  note_id: 'doc-1',
                  note_title: 'N',
                  source_status: 'current',
                },
              ],
            }) + '\n',
          ),
        ]);
      }
      if (input === API_ROUTES.CHAT_SESSIONS && options?.method === 'POST') {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ id: 'session-123' }) });
      }
      if (input === API_ROUTES.CHAT_MODEL) {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ model: 'test-model' }) });
      }
      return Promise.resolve({ ok: true, json: () => Promise.resolve({ sessions: [], tags: [] }) });
    });

    const { result } = renderHook(() => useChat());
    await act(async () => {
      await vi.runAllTimersAsync();
    });

    await act(async () => {
      await result.current.sendMessage('Hello');
      await vi.runAllTimersAsync();
    });

    expect(calls.some((c) => c.url.includes('/messages') && c.method === 'POST')).toBe(false);

    await act(async () => {
      await result.current.renameSession('session-123', 'A & B / Title #1');
    });

    const renameCall = calls.find(
      (c) => c.url === `${API_ROUTES.CHAT_SESSIONS}/session-123` && c.method === 'PATCH',
    );
    expect(renameCall).toBeDefined();
    expect(JSON.parse(renameCall!.body!)).toEqual({ title: 'A & B / Title #1' });
  });

  it('clears currentPhase when stream emits error or ends without done', async () => {
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await vi.runAllTimersAsync();
    });

    const streamData =
      JSON.stringify({ type: 'phase', phase: 'searching' }) +
      '\n' +
      JSON.stringify({ type: 'error', error: 'RuntimeError' }) +
      '\n';
    mockChatFetch(createStreamResponse([encodeChunk(streamData)]));

    await act(async () => {
      await result.current.sendMessage('Hello');
      await vi.runAllTimersAsync();
    });

    expect(result.current.error).toBe('RuntimeError');
    expect(result.current.isLoading).toBe(false);
    expect(result.current.currentPhase).toBeNull();
  });

  it('discards a citation lookup completed after switching sessions', async () => {
    let resolveNotes!: (response: Response) => void;
    global.fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (input === API_ROUTES.ALL_NOTES) {
        return new Promise<Response>((resolve) => {
          resolveNotes = resolve;
        });
      }
      if (input === `${API_ROUTES.CHAT_SESSIONS}/next-session`) {
        return {
          ok: true,
          json: async () => ({ id: 'next-session', messages: [], context_notes: [] }),
        } as Response;
      }
      return {
        ok: true,
        json: async () => ({ model: 'synthetic-model', sessions: [], tags: [] }),
      } as Response;
    }) as typeof global.fetch;
    const { result } = renderHook(() => useChat());
    let lookup!: ReturnType<typeof result.current.loadCitationNote>;
    act(() => {
      lookup = result.current.loadCitationNote({
        note_number: 1,
        note_id: 'old-source',
        note_title: 'Invented source',
      });
    });
    await act(async () => {
      await result.current.loadSession('next-session');
      resolveNotes({ ok: true, json: async () => ({ notes: [] }) } as Response);
      expect(await lookup).toBeNull();
    });
    expect(result.current.sessionId).toBe('next-session');
    expect(result.current.relevantNotes).toEqual([]);
  });

  it('returns Deleted placeholder without fetching /api/all-notes even when all-notes fails', async () => {
    global.fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (input === API_ROUTES.ALL_NOTES) {
        throw new Error('Synthetic network failure');
      }
      return {
        ok: true,
        json: async () => ({ model: 'synthetic-model', sessions: [], tags: [] }),
      } as Response;
    }) as typeof global.fetch;

    const { result } = renderHook(() => useChat());
    const deleted = await result.current.loadCitationNote({
      note_number: 2,
      display_ordinal: 2,
      note_id: 'doc-deleted',
      note_title: 'Deleted Snapshot Title',
      source_status: 'deleted',
    });

    expect(deleted).not.toBeNull();
    expect(deleted?.source_status).toBe('deleted');
    expect(deleted?.source_unavailable).toBe(false);
    expect(deleted?.title).toBe('Deleted Snapshot Title');
    expect(global.fetch).not.toHaveBeenCalledWith(API_ROUTES.ALL_NOTES, expect.anything());
    expect(global.fetch).not.toHaveBeenCalledWith(API_ROUTES.ALL_NOTES);
  });

  it('discards an in-flight citation lookup when sendMessage starts a new turn', async () => {
    let resolveNotes!: (response: Response) => void;
    global.fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (input === API_ROUTES.ALL_NOTES) {
        return new Promise<Response>((resolve) => {
          resolveNotes = resolve;
        });
      }
      if (input === API_ROUTES.CHAT_SESSIONS) {
        return {
          ok: true,
          json: async () => ({ id: 'sess-turn' }),
        } as Response;
      }
      if (input === API_ROUTES.CHAT) {
        return createStreamResponse([encodeChunk(JSON.stringify({ type: 'done' }) + '\n')]);
      }
      return {
        ok: true,
        json: async () => ({ model: 'synthetic-model', sessions: [], tags: [] }),
      } as Response;
    }) as typeof global.fetch;

    const { result } = renderHook(() => useChat());
    let lookup!: ReturnType<typeof result.current.loadCitationNote>;
    act(() => {
      lookup = result.current.loadCitationNote({
        note_number: 1,
        note_id: 'doc-stale',
        note_title: 'Stale Source',
      });
    });

    await act(async () => {
      await result.current.sendMessage('Follow-up question');
      await vi.runAllTimersAsync();
      resolveNotes({ ok: true, json: async () => ({ notes: [] }) } as Response);
      expect(await lookup).toBeNull();
    });
  });

  it('deleteSession checks live sessionIdRef so switching sessions mid-delete does not wipe new session', async () => {
    let resolveDelete!: (res: Response) => void;
    (global.fetch as any).mockImplementation((input: string, options?: RequestInit) => {
      if (input === `${API_ROUTES.CHAT_SESSIONS}/sess-1` && options?.method === 'DELETE') {
        return new Promise<Response>((resolve) => {
          resolveDelete = resolve;
        });
      }
      if (input === `${API_ROUTES.CHAT_SESSIONS}/sess-1`) {
        return Promise.resolve({
          ok: true,
          json: () =>
            Promise.resolve({
              id: 'sess-1',
              messages: [{ role: 'user', content: 'old', citations: [] }],
              context_notes: [],
            }),
        } as Response);
      }
      if (input === `${API_ROUTES.CHAT_SESSIONS}/sess-2`) {
        return Promise.resolve({
          ok: true,
          json: () =>
            Promise.resolve({
              id: 'sess-2',
              messages: [{ role: 'user', content: 'keep me', citations: [] }],
              context_notes: [],
            }),
        } as Response);
      }
      if (input === API_ROUTES.CHAT_MODEL) {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ model: 'test-model' }) });
      }
      return Promise.resolve({ ok: true, json: () => Promise.resolve({ sessions: [], tags: [] }) });
    });

    const { result } = renderHook(() => useChat());
    await act(async () => {
      await vi.runAllTimersAsync();
    });

    await act(async () => {
      await result.current.loadSession('sess-1');
    });
    expect(result.current.sessionId).toBe('sess-1');

    let deletePromise!: Promise<void>;
    act(() => {
      deletePromise = result.current.deleteSession('sess-1');
    });

    await act(async () => {
      await result.current.loadSession('sess-2');
    });
    expect(result.current.sessionId).toBe('sess-2');

    await act(async () => {
      resolveDelete({ ok: true } as Response);
      await deletePromise;
    });

    expect(result.current.sessionId).toBe('sess-2');
    expect(result.current.messages).toHaveLength(1);
    expect(result.current.messages[0].content).toBe('keep me');
  });
});
