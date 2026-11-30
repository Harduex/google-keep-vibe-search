import { memo, useCallback, useRef, useState } from 'react';

import ImageGallery from '@/components/ImageGallery';
import { NoteContent } from '@/components/NoteContent';
import { calculateScorePercentage, getAttachmentUrl, highlightMatches } from '@/helpers';
import { TagFilterState, tagFilterMode } from '@/tagFilter';
import { Note } from '@/types/index';

interface NoteCardProps {
  note: Note;
  query: string;
  refinementKeywords?: string;
  isSelectable?: boolean;
  isSelected?: boolean;
  onShowRelated: (content: string) => void;
  /** Open the 3D view focused on this note. Omitted where there is no 3D view to
   *  switch to (the chat note list), in which case the button is not rendered. */
  onShowConnections?: (noteId: string) => void;
  onSelectNote?: (noteId: string, isSelected: boolean) => void;
  onRemoveTag?: (noteId: string, tagName: string) => void;
  onRenameTag?: (oldTagName: string, newTagName: string) => void;
  /** Toggle this tag in the notes-list include filter. Omitted where filtering makes no
   *  sense, in which case the chip stays plain text. */
  onTagClick?: (tagName: string) => void;
  /** Toggle this tag in the notes-list exclude filter. Only passed alongside `onTagClick`;
   *  without it the chip offers include only. */
  onTagExclude?: (tagName: string) => void;
  /** The notes-list filter, read only to colour the chips: green for a shown tag, red and
   *  struck through for a hidden one, so a chip states what a click will undo. */
  tagFilter?: TagFilterState;
}

export const NoteCard = memo(
  ({
    note,
    query,
    refinementKeywords,
    isSelectable = false,
    isSelected = false,
    onShowRelated,
    onShowConnections,
    onSelectNote,
    onRemoveTag,
    onRenameTag,
    onTagClick,
    onTagExclude,
    tagFilter,
  }: NoteCardProps) => {
    const scorePercentage = calculateScorePercentage(note.score);
    const highlightedTitle = highlightMatches(note.title, query, refinementKeywords);

    const [editingTag, setEditingTag] = useState<string | null>(null);
    const [editValue, setEditValue] = useState('');
    const editInputRef = useRef<HTMLInputElement>(null);
    const editCommittedRef = useRef(false);

    const handleRelatedClick = useCallback(() => {
      const noteContent = `${note.title} ${note.content}`;
      onShowRelated(noteContent);
    }, [note.title, note.content, onShowRelated]);

    const handleConnectionsClick = useCallback(() => {
      onShowConnections?.(note.id);
    }, [note.id, onShowConnections]);

    const handleSelectClick = useCallback(
      (e: React.MouseEvent) => {
        e.stopPropagation();
        if (onSelectNote) {
          onSelectNote(note.id, !isSelected);
        }
      },
      [note.id, isSelected, onSelectNote],
    );

    const handleTagClick = useCallback(
      (e: React.MouseEvent, tagName: string) => {
        // Without this the click bubbles to the card, which toggles note selection.
        e.stopPropagation();
        onTagClick?.(tagName);
      },
      [onTagClick],
    );

    const handleTagExclude = useCallback(
      (e: React.MouseEvent, tagName: string) => {
        e.stopPropagation();
        onTagExclude?.(tagName);
      },
      [onTagExclude],
    );

    const handleRemoveTag = useCallback(
      (e: React.MouseEvent, tagName: string) => {
        e.stopPropagation();
        if (onRemoveTag) {
          if (window.confirm(`Remove tag "${tagName}" from this note?`)) {
            onRemoveTag(note.id, tagName);
          }
        }
      },
      [note.id, onRemoveTag],
    );

    const handleStartEditTag = useCallback((e: React.MouseEvent, tagName: string) => {
      e.stopPropagation();
      editCommittedRef.current = false;
      setEditingTag(tagName);
      setEditValue(tagName);
      setTimeout(() => editInputRef.current?.focus(), 0);
    }, []);

    const handleEditKeyDown = useCallback(
      (e: React.KeyboardEvent, oldName: string) => {
        if (e.key === 'Enter') {
          const trimmed = editValue.trim();
          if (trimmed && trimmed !== oldName && onRenameTag && !editCommittedRef.current) {
            editCommittedRef.current = true;
            onRenameTag(oldName, trimmed);
          } else {
            editCommittedRef.current = true;
          }
          setEditingTag(null);
        } else if (e.key === 'Escape') {
          editCommittedRef.current = true;
          setEditingTag(null);
        }
      },
      [editValue, onRenameTag],
    );

    const handleEditBlur = useCallback(
      (oldName: string) => {
        if (!editCommittedRef.current) {
          const trimmed = editValue.trim();
          if (trimmed && trimmed !== oldName && onRenameTag) {
            onRenameTag(oldName, trimmed);
          }
        }
        setEditingTag(null);
      },
      [editValue, onRenameTag],
    );

    const handleCardClick = useCallback(() => {
      if (isSelectable && onSelectNote) {
        onSelectNote(note.id, !isSelected);
      }
    }, [isSelectable, note.id, isSelected, onSelectNote]);

    // Create image gallery data strictly from opaque attachment IDs.
    const galleryImages =
      note.attachments
        ?.filter((attachment) => attachment.mimetype?.startsWith('image/'))
        .flatMap((attachment) => {
          const url = getAttachmentUrl(attachment);
          if (!url) {
            return [];
          }
          return [
            {
              src: url,
              alt: attachment.originalName || 'Note attachment',
              isMatching: Boolean(note.matched_image && note.matched_image === attachment.id),
            },
          ];
        }) || [];

    // Check if any images match the search query
    const hasMatchingImages = note.has_matching_images === true;
    const matchedImage = note.matched_image;

    return (
      <div
        className={`note-card ${note.color !== 'DEFAULT' ? `color-${note.color}` : ''} ${
          isSelectable ? 'selectable' : ''
        } ${isSelected ? 'selected' : ''}`}
        onClick={handleCardClick}
      >
        {isSelectable && (
          <div className="note-select-checkbox" onClick={handleSelectClick}>
            <span className={`material-icons ${isSelected ? 'selected' : ''}`}>
              {isSelected ? 'check_box' : 'check_box_outline_blank'}
            </span>
          </div>
        )}

        <div className="note-header">
          {/* Title */}
          {note.title && (
            <div className="note-title" dangerouslySetInnerHTML={{ __html: highlightedTitle }} />
          )}

          {/* Badges */}
          <div className="note-badges">
            {note.pinned && <span className="note-badge badge-pinned">Pinned</span>}
            {note.archived && <span className="note-badge badge-archived">Archived</span>}
            {note.tags?.map((tagName) => {
              const mode = tagFilter ? tagFilterMode(tagFilter, tagName) : 'neutral';
              const isIncluded = mode === 'included';
              const isExcluded = mode === 'excluded';
              return (
                <span
                  key={tagName}
                  className={`note-badge badge-tag${editingTag === tagName ? ' editing' : ''}${
                    isIncluded ? ' filtering' : ''
                  }${isExcluded ? ' excluding' : ''}`}
                  title={`Tagged: ${tagName}`}
                >
                  {editingTag === tagName ? (
                    <>
                      <input
                        ref={editInputRef}
                        className="tag-edit-input"
                        value={editValue}
                        onChange={(e) => setEditValue(e.target.value)}
                        onKeyDown={(e) => handleEditKeyDown(e, tagName)}
                        onBlur={() => handleEditBlur(tagName)}
                        onClick={(e) => e.stopPropagation()}
                      />
                    </>
                  ) : (
                    <>
                      {onTagClick ? (
                        <button
                          className="tag-filter-button"
                          onClick={(e) => handleTagClick(e, tagName)}
                          title={
                            isIncluded
                              ? `Stop showing only "${tagName}"`
                              : `Show only notes tagged "${tagName}"`
                          }
                          aria-label={
                            isIncluded
                              ? `Stop filtering by tag ${tagName}`
                              : `Filter notes by tag ${tagName}`
                          }
                        >
                          <span className="material-icons">label</span>
                          {tagName}
                        </button>
                      ) : (
                        <>
                          <span className="material-icons">label</span>
                          {tagName}
                        </>
                      )}
                      {/* Every control on a chip lives in one hover-revealed group: filter,
                          rename, remove. The eye pair mirrors the filter panel's segmented
                          control, so the same gesture means the same thing in both places —
                          and neither is a cross, which on a chip already means "remove this
                          tag from the note". */}
                      <span className="tag-chip-actions">
                        {onTagClick && onTagExclude && (
                          <>
                            <button
                              className={`tag-include-button${isIncluded ? ' active' : ''}`}
                              onClick={(e) => handleTagClick(e, tagName)}
                              title={
                                isIncluded
                                  ? `Stop showing only "${tagName}"`
                                  : `Show only notes tagged "${tagName}"`
                              }
                              aria-label={
                                isIncluded
                                  ? `Stop including tag ${tagName}`
                                  : `Include tag ${tagName}`
                              }
                            >
                              <span className="material-icons">visibility</span>
                            </button>
                            <button
                              className={`tag-exclude-button${isExcluded ? ' active' : ''}`}
                              onClick={(e) => handleTagExclude(e, tagName)}
                              title={
                                isExcluded
                                  ? `Stop hiding "${tagName}"`
                                  : `Hide notes tagged "${tagName}"`
                              }
                              aria-label={
                                isExcluded
                                  ? `Stop excluding tag ${tagName}`
                                  : `Exclude tag ${tagName}`
                              }
                            >
                              <span className="material-icons">visibility_off</span>
                            </button>
                          </>
                        )}
                        {onRenameTag && (
                          <button
                            className="tag-edit-button"
                            onClick={(e) => handleStartEditTag(e, tagName)}
                            title="Rename tag"
                            aria-label={`Rename tag ${tagName}`}
                          >
                            <span className="material-icons">edit</span>
                          </button>
                        )}
                        {onRemoveTag && (
                          <button
                            className="tag-remove-button"
                            onClick={(e) => handleRemoveTag(e, tagName)}
                            title="Remove tag"
                            aria-label={`Remove tag ${tagName}`}
                          >
                            <span className="material-icons">close</span>
                          </button>
                        )}
                      </span>
                    </>
                  )}
                </span>
              );
            })}
            {scorePercentage !== null && (
              <span className="note-badge badge-score">{scorePercentage}% match</span>
            )}
            {hasMatchingImages && (
              <span className="note-badge badge-image-match">
                <span className="material-icons">image_search</span> Image match
              </span>
            )}
          </div>
        </div>

        {/* Content */}
        <NoteContent content={note.content} query={query} refinementKeywords={refinementKeywords} />

        {/* Image Gallery - with possible match highlight */}
        {galleryImages.length > 0 && (
          <div className="note-images-container">
            <ImageGallery images={galleryImages} />
            {hasMatchingImages && matchedImage && (
              <div className="image-match-indicator">
                <span className="material-icons">image_search</span>
                Image content matches your search query
              </div>
            )}
          </div>
        )}

        {/* Annotations */}
        {renderAnnotations(note)}

        {/* Metadata */}
        <div className="note-meta">
          <span>Created: {note.created}</span>
          <span>Last edited: {note.edited}</span>
        </div>

        {/* Actions */}
        <div className="note-actions">
          <button className="show-related-button" onClick={handleRelatedClick}>
            <span className="material-icons">layers</span> Show related
          </button>
          {onShowConnections && (
            <button className="show-connections-button" onClick={handleConnectionsClick}>
              <span className="material-icons">hub</span> Show connections
            </button>
          )}
        </div>
      </div>
    );
  },
);

const renderAnnotations = (note: Note) => {
  if (!note.annotations?.length) {
    return null;
  }

  const links = note.annotations.filter((annotation) => !!annotation.url);

  if (!links.length) {
    return null;
  }

  return (
    <div className="note-annotations">
      {links.map((annotation, i) => (
        <span key={i} className="annotation">
          <a href={annotation.url} target="_blank" rel="noreferrer">
            {annotation.title || annotation.url}
          </a>
        </span>
      ))}
    </div>
  );
};
