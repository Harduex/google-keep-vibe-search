export const UI_ELEMENTS = {
  NOTE_MAX_HEIGHT: 150,
  ANIMATION_DURATION: 300,
  DEFAULT_SCROLL_BEHAVIOR: 'smooth' as const,
  SEARCH_OFFSET: 20,
};

export const API_ROUTES = {
  STATS: '/api/stats',
  SEARCH: '/api/search',
  SEARCH_BY_IMAGE: '/api/search/image',
  ATTACHMENTS: '/api/attachments',
  PREFERENCES: '/api/preferences',
  LIBRARY_STATUS: '/api/library/status',
  LIBRARY_IMPORT: '/api/library/import',
  LIBRARY_BACKUP: '/api/library/backup',
  LIBRARY_RESTORE: '/api/library/restore',
  IMPORT_CONFLICTS: '/api/imports/conflicts',
  EMBEDDINGS: '/api/embeddings',
  ALL_NOTES: '/api/all-notes',
  CHAT: '/api/chat',
  CHAT_MODEL: '/api/chat/model',
  CHAT_SESSIONS: '/api/chat/sessions',
  TAGS: '/api/tags',
  TAG_NOTES: '/api/notes/tag',
  TAG_SAMPLE_NOTES: '/api/tags/sample-notes',
  TAG_COVERAGE: '/api/tags/coverage',
  EXCLUDED_TAGS: '/api/tags/excluded',
  REMOVE_TAG: '/api/notes',
  NOTE_CONNECTIONS: '/api/notes', // + `/${id}/connections`
  REMOVE_TAG_FROM_ALL: '/api/tags/remove',
  RENAME_TAG: '/api/tags/rename',
  REMOVE_ALL_TAGS: '/api/tags/all',
  READY: '/api/ready',
  ORGANIZE_CATEGORIZE: '/api/organize/categorize',
  ORGANIZE_APPLY: '/api/organize/apply',
  ORGANIZE_PENDING: '/api/organize/pending',
};

export const VIEW_MODES = {
  LIST: 'list',
  VISUALIZATION: '3d',
} as const;

export const NOTE_COLORS = {
  RED: 'RED',
  ORANGE: 'ORANGE',
  YELLOW: 'YELLOW',
  GREEN: 'GREEN',
  TEAL: 'TEAL',
  BLUE: 'BLUE',
  PURPLE: 'PURPLE',
  BROWN: 'BROWN',
  GRAY: 'GRAY',
  DEFAULT: 'DEFAULT',
} as const;
