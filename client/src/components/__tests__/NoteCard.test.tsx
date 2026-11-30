import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { GalleryProvider } from '@/components/ImageGallery';
import { NoteCard } from '@/components/NoteCard';
import { EMPTY_TAG_FILTER } from '@/tagFilter';
import { Note } from '@/types';

vi.mock('@/components/NoteContent', () => ({
  NoteContent: () => <div data-testid="note-content" />,
}));

const note: Note = {
  id: '1',
  title: 'First',
  content: 'Alpha',
  created: '2025-01-01T00:00:00Z',
  edited: '2025-01-02T00:00:00Z',
  archived: false,
  pinned: false,
  color: 'DEFAULT',
  score: 0,
  tags: ['Work'],
};

describe('NoteCard tag filter controls', () => {
  it('offers include and exclude per tag, reporting the tag to each handler', async () => {
    const user = userEvent.setup();
    const onTagClick = vi.fn();
    const onTagExclude = vi.fn();

    render(
      <NoteCard
        note={note}
        query=""
        onShowRelated={vi.fn()}
        onTagClick={onTagClick}
        onTagExclude={onTagExclude}
        tagFilter={EMPTY_TAG_FILTER}
      />,
    );

    await user.click(screen.getByRole('button', { name: 'Include tag Work' }));
    expect(onTagClick).toHaveBeenCalledWith('Work');

    await user.click(screen.getByRole('button', { name: 'Exclude tag Work' }));
    expect(onTagExclude).toHaveBeenCalledWith('Work');
  });

  it('flips both controls to their "stop" wording once the tag is filtered', () => {
    const { rerender } = render(
      <NoteCard
        note={note}
        query=""
        onShowRelated={vi.fn()}
        onTagClick={vi.fn()}
        onTagExclude={vi.fn()}
        tagFilter={{ included: ['Work'], excluded: [] }}
      />,
    );

    expect(screen.getByRole('button', { name: 'Stop including tag Work' })).toBeInTheDocument();
    expect(document.querySelector('.badge-tag')).toHaveClass('filtering');

    rerender(
      <NoteCard
        note={note}
        query=""
        onShowRelated={vi.fn()}
        onTagClick={vi.fn()}
        onTagExclude={vi.fn()}
        tagFilter={{ included: [], excluded: ['Work'] }}
      />,
    );

    expect(screen.getByRole('button', { name: 'Stop excluding tag Work' })).toBeInTheDocument();
    expect(document.querySelector('.badge-tag')).toHaveClass('excluding');
  });

  it('leaves the chip inert when no filter handlers are given', () => {
    render(<NoteCard note={note} query="" onShowRelated={vi.fn()} />);

    expect(screen.queryByRole('button', { name: /tag Work/ })).not.toBeInTheDocument();
    expect(screen.getByText('Work')).toBeInTheDocument();
  });
});

describe('NoteCard show connections', () => {
  it('reports the note id so the host can focus it in the 3D view', async () => {
    const user = userEvent.setup();
    const onShowConnections = vi.fn();

    render(
      <NoteCard
        note={note}
        query=""
        onShowRelated={vi.fn()}
        onShowConnections={onShowConnections}
      />,
    );

    await user.click(screen.getByRole('button', { name: /show connections/i }));
    expect(onShowConnections).toHaveBeenCalledWith('1');
  });

  it('hides the button where there is no 3D view to switch to', () => {
    // The chat note list renders cards without a visualization behind them.
    render(<NoteCard note={note} query="" onShowRelated={vi.fn()} />);

    expect(screen.queryByRole('button', { name: /show connections/i })).not.toBeInTheDocument();
  });
});

describe('NoteCard attachments and pin toggle', () => {
  it('renders image attachments via opaque /api/attachments/{id} URLs and matches matched_image by ID', () => {
    const noteWithImages: Note = {
      ...note,
      matched_image: 'att-2-opaque-id',
      has_matching_images: true,
      attachments: [
        {
          id: 'att-1-opaque-id',
          originalName: 'sketch.png',
          mimetype: 'image/png',
          filePath: 'legacy/path/sketch.png',
        } as Note['attachments'] extends Array<infer T> ? T : never,
        {
          id: 'att-2-opaque-id',
          originalName: 'diagram.jpg',
          mimetype: 'image/jpeg',
          filePath: 'legacy/path/diagram.jpg',
        } as Note['attachments'] extends Array<infer T> ? T : never,
      ],
    };

    render(
      <GalleryProvider>
        <NoteCard note={noteWithImages} query="diagram" onShowRelated={vi.fn()} />
      </GalleryProvider>,
    );

    const imgs = screen.getAllByRole('img');
    expect(imgs).toHaveLength(2);
    expect(imgs[0]).toHaveAttribute('src', '/api/attachments/att-1-opaque-id');
    expect(imgs[1]).toHaveAttribute('src', '/api/attachments/att-2-opaque-id');
    expect(imgs[0].closest('.gallery-thumbnail')).not.toHaveClass('matching-image');
    expect(imgs[1].closest('.gallery-thumbnail')).toHaveClass('matching-image');
  });

  it('displays the imported pin without offering pin editing', () => {
    render(<NoteCard note={{ ...note, pinned: true }} query="" onShowRelated={vi.fn()} />);

    expect(screen.getByText('Pinned')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /pin note/i })).not.toBeInTheDocument();
  });
});
