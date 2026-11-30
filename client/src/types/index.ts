import { NOTE_COLORS } from '@/const';

export type NoteColor = keyof typeof NOTE_COLORS;

interface Annotation {
  url?: string;
  title?: string;
}

export interface Attachment {
  id: string;
  originalName?: string;
  url?: string;
  mimetype: string;
  filePath?: string;
}

export type CitationSourceStatus = 'current' | 'changed' | 'deleted';

export interface Note {
  id: string;
  title: string;
  content: string;
  created: string;
  edited: string;
  archived: boolean;
  pinned: boolean;
  color: NoteColor;
  score?: number;
  annotations?: Annotation[];
  attachments?: Attachment[];
  has_matching_images?: boolean;
  matched_image?: string;
  tags: string[];
  display_ordinal?: number;
  source_status?: CitationSourceStatus;
  source_unavailable?: boolean;
  cited_content_hash?: string;
}

export type ViewMode = 'list' | '3d';

export interface Tag {
  name: string;
  count: number;
}

/** Corpus-level tagging counts from /api/tags/coverage. */
export interface TagCoverage {
  total_notes: number;
  tagged_notes: number;
  untagged_notes: number;
  distinct_tags: number;
  assignments: number;
  excluded_tags: number;
  avg_tags_per_tagged_note: number;
  tagged_pct: number;
}

export interface TagsResponse {
  tags: Tag[];
}

export interface ExcludedTagsResponse {
  excluded_tags: string[];
}

export interface CitationVerification {
  claim?: string;
  support_score?: number;
  contradiction_score?: number;
  verdict?: 'supported' | 'contradicted' | 'neutral' | 'unknown';
}

export interface Citation {
  note_number: number;
  display_ordinal?: number;
  note_id: string;
  doc_id?: string;
  note_title: string;
  cited_content_hash?: string;
  chunk_locator?: string | null;
  source_status?: CitationSourceStatus;
  verification?: CitationVerification | null;
  // Verification fields (populated after NLI check)
  claim?: string;
  support_score?: number;
  contradiction_score?: number;
  verdict?: 'supported' | 'contradicted' | 'neutral' | 'unknown';
}

export interface LibraryLatestImport {
  id: number;
  status: string;
  added: number;
  updated: number;
  removed: number;
  unchanged: number;
  ambiguous: number;
  finished_at: string | null;
}

export interface LibraryStatus {
  initialized: boolean;
  ready: boolean;
  schema_version: number;
  corpus_generation: number;
  document_count: number;
  source_configured: boolean;
  source_available: boolean;
  background_check: 'idle' | 'running' | 'completed' | 'failed' | 'cancelled' | string;
  checks_scheduled: number;
  last_checked_at: string | null;
  last_error: string | null;
  pending_conflicts: number;
  latest_import: LibraryLatestImport | null;
}

export interface ImportConflict {
  id: string;
  import_id: number;
  source_key: string;
  status: string;
  incoming_external_id: string;
  candidate_doc_ids: string[];
  reason: string;
  resolved_doc_id?: string | null;
  created_at: string;
  resolved_at?: string | null;
}

export type ConflictResolutionAction = 'resolve_match' | 'resolve_new' | 'dismiss';

export interface LibraryImportResult {
  source_key: string;
  importer: string;
  dry_run: boolean;
  import_id: number | null;
  document_count: number;
  counts: {
    added: number;
    updated: number;
    removed: number;
    unchanged: number;
    metadata_updated: number;
    attachments_updated: number;
    ambiguous: number;
  };
}

export interface LibraryBackupResult {
  destination_path: string;
  byte_size: number;
  schema_version?: number;
}

export interface LibraryRestoreResult {
  restored: boolean;
  byte_size?: number;
  schema_version?: number;
  recovery_retained?: boolean;
}

export interface ConflictInfo {
  note_a_index: number;
  note_b_index: number;
  note_a_title: string;
  note_b_title: string;
  note_a_edited: string;
  note_b_edited: string;
  contradiction_score: number;
  similarity: number;
}

export interface ChatSessionSummary {
  id: string;
  title: string;
  message_count: number;
  updated_at: string;
}

export interface NoteSample {
  id: string;
  title: string;
  content: string;
}

/**
 * A dashboard proposal. The categorize stream emits four shapes over one list:
 * - classic cluster tag (no `type`): tag_name/note_ids/note_count/sample_notes/confidence
 * - `type: "info"`: read-only auto-merge notice (message only)
 * - `type: "proposal", action: "merge_tags"`: gray-zone merge (source_tag/target_tag)
 * - `type: "proposal", action: "assign_tag"`: review-queue assignment (note_id/tag)
 */
export interface TagProposal {
  type?: 'proposal' | 'info';
  action?: 'merge_tags' | 'assign_tag';
  // Unique per-card identity for this run, added so duplicate tag names (e.g. two clusters
  // independently named "Topic") don't collapse into the same review-decision target.
  // Optional because pending sets persisted before this field existed lack it — those fall
  // back to tag-name matching.
  proposal_id?: string;
  // Classic cluster tag proposal.
  tag_name?: string;
  note_ids?: string[];
  note_count?: number;
  sample_notes?: NoteSample[];
  confidence?: number;
  // Gray-zone merge proposal.
  source_tag?: string;
  target_tag?: string;
  // Review-queue assignment proposal.
  note_id?: string;
  tag?: string;
  note_title?: string;
  // Message shared by info + actionable proposals.
  message?: string;
}

export const isInfoProposal = (p: TagProposal): boolean => p.type === 'info';

export const isMergeProposal = (p: TagProposal): boolean =>
  p.type === 'proposal' && p.action === 'merge_tags';

export const isAssignProposal = (p: TagProposal): boolean =>
  p.type === 'proposal' && p.action === 'assign_tag';

/** Classic cluster tag proposal (the original approve/rename/merge card). */
export const isClassicProposal = (p: TagProposal): boolean =>
  !p.type && !p.action && p.tag_name !== undefined;

export type ProposalAction = 'approve' | 'reject' | 'rename' | 'merge' | 'pending';

export interface ProposalState {
  proposal: TagProposal;
  action: ProposalAction;
  newName?: string;
  mergeTarget?: string;
}

export type Granularity = 'broad' | 'specific';

export interface CategorizationProgress {
  stage: string;
  message: string;
  progress: number;
  current?: number;
  total?: number;
}

export interface AgentStep {
  step_number: number;
  action: string;
  params: Record<string, unknown>;
  result_summary: string;
  notes_found: number;
  reasoning: string;
}

export interface GroundingClaim {
  text: string;
  score: number;
  verdict: 'supported' | 'contradicted' | 'neutral' | 'unsupported';
  cited_note: number | null;
}

export interface GroundingResult {
  claims: GroundingClaim[];
  overall_score: number;
  grounded_count: number;
  total_claims: number;
}
