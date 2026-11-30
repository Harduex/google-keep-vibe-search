import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { Chat } from '@/components/Chat';
import { clearCache } from '@/hooks/dataLayer';
import { Note } from '@/types';

const originalFetch = global.fetch;

const makeNote = (id: string, title: string): Note => ({
  id,
  title,
  content: `Invented content for ${id}`,
  created: '',
  edited: '',
  archived: false,
  pinned: false,
  color: 'DEFAULT',
  tags: [],
});

describe('Chat saved citation targets', () => {
  beforeEach(() => {
    clearCache();
    vi.stubGlobal('fetch', originalFetch);
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      configurable: true,
      value: vi.fn(),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it.each(['current', 'deleted', 'excluded'] as const)(
    'follows the correct document when saved turns reuse the same citation ordinal (source=%s)',
    async (source) => {
      const first = makeNote('doc-a', 'Invented first source');
      const second = makeNote('doc-b', 'Invented second source');
      const citation = (note: Note) => ({
        note_number: 1,
        display_ordinal: 1,
        note_id: note.id,
        note_title: note.title,
        source_status: source === 'deleted' && note.id === first.id ? 'deleted' : 'current',
      });
      global.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        let data: unknown;
        if (url === '/api/chat/sessions') {
          data = {
            sessions: [
              { id: 'saved', title: 'Invented saved chat', message_count: 4, updated_at: '' },
            ],
          };
        } else if (url === '/api/chat/sessions/saved') {
          data = {
            id: 'saved',
            messages: [
              { role: 'user', content: 'Invented first question' },
              { role: 'assistant', content: 'Invented first answer', citations: [citation(first)] },
              { role: 'user', content: 'Invented second question' },
              {
                role: 'assistant',
                content: 'Invented second answer',
                citations: [citation(second)],
              },
            ],
            context_notes: [{ ...second, display_ordinal: 1, source_status: 'current' }],
          };
        } else if (url === '/api/all-notes') {
          data = { notes: source === 'current' ? [first, second] : [second] };
        } else if (url === '/api/chat/model') {
          data = { model: 'synthetic-model' };
        } else if (url === '/api/tags') {
          data = { tags: [] };
        } else if (url === '/api/tags/excluded') {
          data = { excluded_tags: source === 'excluded' ? ['Invented excluded tag'] : [] };
        } else if (url === '/api/tags/coverage') {
          data = {
            total_notes: 2,
            tagged_notes: 0,
            untagged_notes: 2,
            distinct_tags: 0,
            assignments: 0,
            excluded_tags: 0,
            avg_tags_per_tagged_note: 0,
            tagged_pct: 0,
          };
        } else {
          throw new Error('Unexpected synthetic request');
        }
        return { ok: true, json: async () => data } as Response;
      }) as typeof global.fetch;

      const { container } = render(<Chat query="" onShowRelated={vi.fn()} />);
      fireEvent.click(await screen.findByText('Invented saved chat'));
      await screen.findByText('Invented second source');

      fireEvent.click(screen.getAllByRole('button', { name: /^Note #1/ })[0]);
      await waitFor(() => {
        const target = container.querySelector('#context-note-1');
        expect(target).toHaveTextContent('Invented first source');
        expect(target).not.toHaveTextContent('Invented second source');
        expect(target).toHaveClass('citation-highlight');
        if (source === 'deleted') {
          expect(target).toHaveTextContent('Deleted');
          expect(target).not.toHaveTextContent(first.content);
        } else if (source === 'excluded') {
          expect(target).toHaveTextContent('Unavailable');
          expect(target).not.toHaveTextContent('Deleted');
          expect(target).not.toHaveTextContent(first.content);
        }
      });

      fireEvent.click(screen.getAllByRole('button', { name: /^Note #1/ })[1]);
      await waitFor(() => {
        expect(container.querySelector('#context-note-1')).toHaveTextContent(
          'Invented second source',
        );
      });
    },
  );

  it('preserves multi-note context and conflicts on current citations and restores them after historical view', async () => {
    const hist = makeNote('doc-hist', 'Invented historical source');
    const cur1 = makeNote('doc-c1', 'Invented current one');
    const cur2 = makeNote('doc-c2', 'Invented current two');

    const encoder = new TextEncoder();
    const turn2Stream = new ReadableStream({
      start(controller) {
        const frames = [
          {
            type: 'context',
            notes: [cur1, cur2],
            conflicts: [{ note_a_index: 1, note_b_index: 2, contradiction_score: 0.85 }],
          },
          { type: 'delta', content: 'Turn 2 answer [Note #1] [Note #2]' },
          {
            type: 'done',
            citations: [
              { note_number: 1, display_ordinal: 1, note_id: cur1.id, note_title: cur1.title },
              { note_number: 2, display_ordinal: 2, note_id: cur2.id, note_title: cur2.title },
            ],
          },
        ];
        for (const frame of frames) {
          controller.enqueue(encoder.encode(JSON.stringify(frame) + '\n'));
        }
        controller.close();
      },
    });

    global.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/chat') {
        return { ok: true, body: turn2Stream } as Response;
      }
      let data: unknown;
      if (url === '/api/chat/sessions') {
        data = {
          sessions: [
            { id: 'multi', title: 'Invented multi chat', message_count: 2, updated_at: '' },
          ],
        };
      } else if (url === '/api/chat/sessions/multi') {
        data = {
          id: 'multi',
          messages: [
            { role: 'user', content: 'Turn 1' },
            {
              role: 'assistant',
              content: 'Answer 1',
              citations: [
                { note_number: 1, display_ordinal: 1, note_id: hist.id, note_title: hist.title },
              ],
            },
          ],
          context_notes: [{ ...hist, display_ordinal: 1, source_status: 'current' }],
        };
      } else if (url === '/api/all-notes') {
        data = { notes: [hist, cur1, cur2] };
      } else if (url === '/api/chat/model') {
        data = { model: 'synthetic-model' };
      } else if (url === '/api/tags') {
        data = { tags: [] };
      } else if (url === '/api/tags/excluded') {
        data = { excluded_tags: [] };
      } else if (url === '/api/tags/coverage') {
        data = {
          total_notes: 3,
          tagged_notes: 0,
          untagged_notes: 3,
          distinct_tags: 0,
          assignments: 0,
          excluded_tags: 0,
          avg_tags_per_tagged_note: 0,
          tagged_pct: 0,
        };
      } else {
        throw new Error(`Unexpected synthetic request: ${url}`);
      }
      return { ok: true, json: async () => data } as Response;
    }) as typeof global.fetch;

    const { container } = render(<Chat query="" onShowRelated={vi.fn()} />);
    fireEvent.click(await screen.findByText('Invented multi chat'));
    await screen.findByText('Answer 1');

    const input = screen.getByPlaceholderText(/Type your message/i);
    fireEvent.change(input, { target: { value: 'Turn 2 question' } });
    fireEvent.submit(input.closest('form')!);
    await screen.findByText('Invented current two');
    expect(screen.getByText('Conflicting notes detected')).toBeInTheDocument();

    // Click current-turn citation #2: keeps both context notes & conflicts visible
    fireEvent.click(screen.getByRole('button', { name: /^Note #2/ }));
    await waitFor(() => {
      expect(container.querySelector('#context-note-1')).toHaveTextContent('Invented current one');
      expect(container.querySelector('#context-note-2')).toHaveTextContent('Invented current two');
      expect(container.querySelector('#context-note-2')).toHaveClass('citation-highlight');
      expect(screen.getByText('Conflicting notes detected')).toBeInTheDocument();
    });

    // Click historical citation #1: switches to historical note
    fireEvent.click(screen.getAllByRole('button', { name: /^Note #1/ })[0]);
    await waitFor(() => {
      expect(container.querySelector('#context-note-1')).toHaveTextContent(
        'Invented historical source',
      );
      expect(screen.queryByText('Conflicting notes detected')).not.toBeInTheDocument();
    });

    // Click current-turn citation #1: restores full multi-note context and conflicts
    fireEvent.click(screen.getAllByRole('button', { name: /^Note #1/ })[1]);
    await waitFor(() => {
      expect(container.querySelector('#context-note-1')).toHaveTextContent('Invented current one');
      expect(container.querySelector('#context-note-2')).toHaveTextContent('Invented current two');
      expect(screen.getByText('Conflicting notes detected')).toBeInTheDocument();
    });
  });

  it('guards rapid citation clicks and clears citation view on follow-up submit', async () => {
    const first = makeNote('doc-first', 'Invented first rapid');
    const second = makeNote('doc-second', 'Invented second rapid');
    const cur = makeNote('doc-cur', 'Invented current note');
    let resolveAllNotes!: (res: Response) => void;

    const encoder = new TextEncoder();
    const emptyStream = new ReadableStream({
      start(controller) {
        controller.enqueue(encoder.encode(JSON.stringify({ type: 'done' }) + '\n'));
        controller.close();
      },
    });

    global.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/all-notes') {
        return new Promise<Response>((resolve) => {
          resolveAllNotes = resolve;
        });
      }
      if (url === '/api/chat') {
        return { ok: true, body: emptyStream } as Response;
      }
      let data: unknown;
      if (url === '/api/chat/sessions') {
        data = {
          sessions: [
            { id: 'rapid', title: 'Invented rapid chat', message_count: 4, updated_at: '' },
          ],
        };
      } else if (url === '/api/chat/sessions/rapid') {
        data = {
          id: 'rapid',
          messages: [
            { role: 'user', content: 'Q1' },
            {
              role: 'assistant',
              content: 'A1',
              citations: [
                { note_number: 1, display_ordinal: 1, note_id: first.id, note_title: first.title },
                {
                  note_number: 2,
                  display_ordinal: 2,
                  note_id: second.id,
                  note_title: second.title,
                },
              ],
            },
            { role: 'user', content: 'Q2' },
            {
              role: 'assistant',
              content: 'A2',
              citations: [
                { note_number: 1, display_ordinal: 1, note_id: cur.id, note_title: cur.title },
              ],
            },
          ],
          context_notes: [{ ...cur, display_ordinal: 1, source_status: 'current' }],
        };
      } else if (url === '/api/chat/model') {
        data = { model: 'synthetic-model' };
      } else if (url === '/api/tags') {
        data = { tags: [] };
      } else if (url === '/api/tags/excluded') {
        data = { excluded_tags: [] };
      } else if (url === '/api/tags/coverage') {
        data = {
          total_notes: 3,
          tagged_notes: 0,
          untagged_notes: 3,
          distinct_tags: 0,
          assignments: 0,
          excluded_tags: 0,
          avg_tags_per_tagged_note: 0,
          tagged_pct: 0,
        };
      } else {
        throw new Error(`Unexpected synthetic request: ${url}`);
      }
      return { ok: true, json: async () => data } as Response;
    }) as typeof global.fetch;

    const { container } = render(<Chat query="" onShowRelated={vi.fn()} />);
    fireEvent.click(await screen.findByText('Invented rapid chat'));
    await screen.findByText('Invented current note');

    // Click historical #1 then historical #2 while /api/all-notes is pending
    fireEvent.click(screen.getAllByRole('button', { name: /^Note #1/ })[0]);
    fireEvent.click(screen.getByRole('button', { name: /^Note #2/ }));

    resolveAllNotes({ ok: true, json: async () => ({ notes: [first, second, cur] }) } as Response);
    await waitFor(() => {
      expect(container.querySelector('#context-note-2')).toHaveTextContent('Invented second rapid');
      expect(container.querySelector('#context-note-1')).toBeNull();
    });

    // Send follow-up message (empty context stream) -> clears historical citationNote back to relevantNotes
    const input = screen.getByPlaceholderText(/Type your message/i);
    fireEvent.change(input, { target: { value: 'Follow up with no new context' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => {
      expect(container.querySelector('#context-note-1')).toHaveTextContent('Invented current note');
    });
  });
});
