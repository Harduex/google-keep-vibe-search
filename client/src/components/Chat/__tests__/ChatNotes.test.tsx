import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { ChatNotes } from '@/components/Chat/ChatNotes';
import { Note } from '@/types';

vi.mock('@/hooks/useTags', () => ({
  useTags: () => ({ removeTagFromNote: vi.fn() }),
}));

vi.mock('@/components/NoteCard', () => ({
  NoteCard: ({ note }: { note: Note }) => <div data-testid="note-card">{note.title}</div>,
}));

const makeNote = (overrides: Partial<Note>): Note => ({
  id: 'doc-1',
  title: 'Original Note',
  content: 'Body',
  created: '',
  edited: '',
  archived: false,
  pinned: false,
  color: 'DEFAULT',
  tags: [],
  ...overrides,
});

describe('ChatNotes persisted context ordinals and source status', () => {
  it('uses saved display_ordinal for context-note anchors and renders Changed badge', () => {
    const { container } = render(
      <ChatNotes
        notes={[
          makeNote({
            id: 'doc-9',
            title: 'Revised Note',
            display_ordinal: 3,
            source_status: 'changed',
          }),
        ]}
        query=""
        onShowRelated={vi.fn()}
      />,
    );

    expect(container.querySelector('#context-note-3')).toBeInTheDocument();
    expect(screen.getByText('Changed')).toBeInTheDocument();
    expect(screen.getByText('Revised Note')).toBeInTheDocument();
  });

  it('renders a tombstone card with Deleted badge for soft-deleted notes', () => {
    const { container } = render(
      <ChatNotes
        notes={[
          makeNote({
            id: 'doc-del',
            title: 'Archived Away',
            content: '',
            display_ordinal: 2,
            source_status: 'deleted',
          }),
        ]}
        query=""
        onShowRelated={vi.fn()}
      />,
    );

    expect(container.querySelector('#context-note-2')).toBeInTheDocument();
    expect(screen.getByText('Deleted')).toBeInTheDocument();
    expect(screen.getByText('Archived Away')).toBeInTheDocument();
    expect(screen.queryByTestId('note-card')).not.toBeInTheDocument();
  });

  it('renders Unavailable placeholder with styling class and preserves Changed badge when excluded', () => {
    const { container } = render(
      <ChatNotes
        notes={[
          makeNote({
            id: 'doc-excl',
            title: 'Excluded Changed Note',
            content: 'Hidden body',
            display_ordinal: 4,
            source_status: 'changed',
            source_unavailable: true,
          }),
        ]}
        query=""
        onShowRelated={vi.fn()}
      />,
    );

    expect(container.querySelector('#context-note-4')).toBeInTheDocument();
    const unavailableBadge = screen.getByText('Unavailable');
    expect(unavailableBadge).toHaveClass('citation-status-unavailable');
    expect(screen.getByText('Changed')).toHaveClass('citation-status-changed');
    expect(screen.queryByText('Hidden body')).not.toBeInTheDocument();
    expect(screen.queryByTestId('note-card')).not.toBeInTheDocument();
  });
});
