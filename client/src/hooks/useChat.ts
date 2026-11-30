import { useState, useEffect, useCallback, useRef } from 'react';

import { API_ROUTES } from '@/const';
import {
  AgentStep,
  Citation,
  ChatSessionSummary,
  ConflictInfo,
  GroundingResult,
  Note,
  TagsResponse,
} from '@/types';

import { QUERY_KEYS, readQuery } from './dataLayer';
import { useCachedQuery } from './useCachedQuery';

export interface ChatMessage {
  role: 'user' | 'assistant';
  content: string;
  timestamp?: number;
  citations?: Citation[];
}

interface RawSessionCitation {
  note_number: number;
  display_ordinal?: number;
  note_id: string;
  doc_id?: string;
  note_title?: string;
  cited_content_hash?: string;
  chunk_locator?: string | null;
  source_status?: Citation['source_status'];
  verification?: Citation['verification'];
  claim?: string;
  support_score?: number;
  contradiction_score?: number;
  verdict?: Citation['verdict'];
}

interface RawContextNote {
  id: string;
  title?: string;
  content?: string;
  created?: string;
  edited?: string;
  archived?: boolean;
  pinned?: boolean;
  color?: Note['color'];
  tags?: string[];
  display_ordinal?: number;
  source_status?: Note['source_status'];
  cited_content_hash?: string;
}

const normalizeCitation = (raw: RawSessionCitation): Citation => {
  const ver = raw.verification ?? undefined;
  return {
    note_number: raw.display_ordinal || raw.note_number,
    display_ordinal: raw.display_ordinal ?? raw.note_number,
    note_id: raw.note_id,
    doc_id: raw.doc_id ?? raw.note_id,
    note_title: raw.note_title ?? '',
    cited_content_hash: raw.cited_content_hash,
    chunk_locator: raw.chunk_locator ?? null,
    source_status: raw.source_status ?? 'current',
    verification: raw.verification ?? null,
    claim: raw.claim ?? ver?.claim,
    support_score: raw.support_score ?? ver?.support_score,
    contradiction_score: raw.contradiction_score ?? ver?.contradiction_score,
    verdict: raw.verdict ?? ver?.verdict,
  };
};

const contextNoteToNote = (raw: RawContextNote): Note => ({
  id: raw.id,
  title: raw.title ?? '',
  content: raw.content ?? '',
  created: raw.created ?? '',
  edited: raw.edited ?? '',
  archived: Boolean(raw.archived),
  pinned: Boolean(raw.pinned),
  color: raw.color ?? 'DEFAULT',
  tags: raw.tags ?? [],
  display_ordinal: raw.display_ordinal,
  source_status: raw.source_status ?? 'current',
  cited_content_hash: raw.cited_content_hash,
});

// New incremental streaming protocol types
interface StreamContextMessage {
  type: 'context';
  notes: Note[];
  conflicts?: ConflictInfo[];
  session_id: string;
}

interface StreamDeltaMessage {
  type: 'delta';
  content: string;
}

interface StreamDoneMessage {
  type: 'done';
  citations: Citation[];
  full_response: string;
}

interface StreamErrorMessage {
  type: 'error';
  error: string;
}

interface StreamVerificationMessage {
  type: 'verification';
  citations: Citation[];
}

interface StreamPhaseMessage {
  type: 'phase';
  phase: string;
  detail?: string;
}

interface StreamSuggestionsMessage {
  type: 'suggestions';
  questions: string[];
}

interface StreamAgentStepMessage {
  type: 'agent_step';
  step_number: number;
  action: string;
  params: Record<string, unknown>;
  result_summary: string;
  notes_found: number;
  reasoning: string;
}

interface StreamGroundingMessage {
  type: 'grounding';
  claims: GroundingResult['claims'];
  overall_score: number;
  grounded_count: number;
  total_claims: number;
}

type StreamMessage =
  | StreamContextMessage
  | StreamDeltaMessage
  | StreamDoneMessage
  | StreamErrorMessage
  | StreamVerificationMessage
  | StreamPhaseMessage
  | StreamSuggestionsMessage
  | StreamAgentStepMessage
  | StreamGroundingMessage;

export interface ChatModelInfo {
  model: string;
  max_input_tokens: number;
  max_output_tokens: number;
  chat_context_notes: number;
  chat_max_recent_messages: number;
  chat_summarization_threshold: number;
  agent_max_steps: number;
}

export const useChat = () => {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [relevantNotes, setRelevantNotes] = useState<Note[]>([]);
  const [conflicts, setConflicts] = useState<ConflictInfo[]>([]);
  const [modelName, setModelName] = useState<string | null>(null);
  const [modelInfo, setModelInfo] = useState<ChatModelInfo | null>(null);
  const [useNotesContext, setUseNotesContext] = useState<boolean>(true);
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [dateRange, setDateRange] = useState<{ start?: string; end?: string }>({});
  const tagsQuery = useCachedQuery<TagsResponse>(API_ROUTES.TAGS);
  const availableTags = tagsQuery.data?.tags ?? [];
  const [currentPhase, setCurrentPhase] = useState<string | null>(null);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [agentSteps, setAgentSteps] = useState<AgentStep[]>([]);
  const [groundingResult, setGroundingResult] = useState<GroundingResult | null>(null);

  // Session state
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [sessions, setSessions] = useState<ChatSessionSummary[]>([]);

  const abortControllerRef = useRef<AbortController | null>(null);
  const streamingContentRef = useRef<string>('');
  const rafIdRef = useRef<number | null>(null);
  const lastSeqRef = useRef<number | null>(null);
  const mountedRef = useRef(true);
  const sessionEpochRef = useRef(0);
  const sessionIdRef = useRef<string | null>(null);

  // Fetch the model info on mount
  useEffect(() => {
    let cancelled = false;
    const fetchModelInfo = async () => {
      try {
        const response = await fetch(API_ROUTES.CHAT_MODEL);
        if (!response.ok || cancelled) {
          return;
        }
        const data = await response.json();
        if (cancelled) {
          return;
        }
        setModelName(data.model);
        setModelInfo({
          model: data.model || '',
          max_input_tokens: data.max_input_tokens || 8192,
          max_output_tokens: data.max_output_tokens || 2048,
          chat_context_notes: data.chat_context_notes || 10,
          chat_max_recent_messages: data.chat_max_recent_messages || 6,
          chat_summarization_threshold: data.chat_summarization_threshold || 12,
          agent_max_steps: data.agent_max_steps || 5,
        });
      } catch (err) {
        // eslint-disable-next-line no-console
        console.error('Error fetching model info:', err);
      }
    };

    void fetchModelInfo();
    return () => {
      cancelled = true;
    };
  }, []);

  const fetchSessions = useCallback(async () => {
    try {
      const response = await fetch(API_ROUTES.CHAT_SESSIONS);
      if (!response.ok || !mountedRef.current) {
        return;
      }
      const data = await response.json();
      if (mountedRef.current) {
        setSessions(data.sessions || []);
      }
    } catch (err) {
      // eslint-disable-next-line no-console
      console.error('Error fetching sessions:', err);
    }
  }, []);

  // Load sessions on mount
  useEffect(() => {
    void fetchSessions();
  }, [fetchSessions]);

  const stopGenerating = useCallback(() => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    if (rafIdRef.current !== null) {
      cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
    if (mountedRef.current) {
      setIsLoading(false);
      setCurrentPhase(null);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stopGenerating();
    };
  }, [stopGenerating]);

  const createSession = useCallback(async (): Promise<string | null> => {
    const epoch = sessionEpochRef.current;
    try {
      const response = await fetch(API_ROUTES.CHAT_SESSIONS, { method: 'POST' });
      if (!response.ok || !mountedRef.current || epoch !== sessionEpochRef.current) {
        return null;
      }
      const data = await response.json();
      if (!mountedRef.current || epoch !== sessionEpochRef.current || !data?.id) {
        return null;
      }
      sessionIdRef.current = data.id;
      setSessionId(data.id);
      await fetchSessions();
      return data.id;
    } catch (err) {
      // eslint-disable-next-line no-console
      console.error('Error creating session:', err);
      return null;
    }
  }, [fetchSessions]);

  const loadSession = useCallback(
    async (id: string) => {
      stopGenerating();
      const epoch = ++sessionEpochRef.current;
      try {
        const response = await fetch(`${API_ROUTES.CHAT_SESSIONS}/${encodeURIComponent(id)}`);
        if (!response.ok || !mountedRef.current || epoch !== sessionEpochRef.current) {
          return;
        }
        const data = await response.json();
        if (!mountedRef.current || epoch !== sessionEpochRef.current) {
          return;
        }
        sessionIdRef.current = data.id;
        setSessionId(data.id);
        setMessages(
          (data.messages || []).map(
            (m: { role: string; content: string; citations?: RawSessionCitation[] }) => ({
              role: m.role as 'user' | 'assistant',
              content: m.content,
              citations: (m.citations || []).map(normalizeCitation),
            }),
          ),
        );
        setRelevantNotes((data.context_notes || []).map(contextNoteToNote));
        setConflicts([]);
        setCurrentPhase(null);
        setSuggestions([]);
        setAgentSteps([]);
        setGroundingResult(null);
        setError(null);
      } catch (err) {
        // eslint-disable-next-line no-console
        console.error('Error loading session:', err);
      }
    },
    [stopGenerating],
  );

  const resetActiveSessionState = useCallback(() => {
    sessionEpochRef.current += 1;
    stopGenerating();
    sessionIdRef.current = null;
    setSessionId(null);
    setMessages([]);
    setRelevantNotes([]);
    setConflicts([]);
    setCurrentPhase(null);
    setSuggestions([]);
    setAgentSteps([]);
    setGroundingResult(null);
    setError(null);
  }, [stopGenerating]);

  const loadCitationNote = useCallback(async (citation: Citation): Promise<Note | null> => {
    const noteId = citation.doc_id || citation.note_id;
    const ordinal = citation.display_ordinal || citation.note_number;
    if (citation.source_status === 'deleted') {
      return {
        ...contextNoteToNote({ id: noteId, title: citation.note_title }),
        display_ordinal: ordinal,
        source_status: 'deleted',
        source_unavailable: false,
        cited_content_hash: citation.cited_content_hash,
      };
    }

    const epoch = sessionEpochRef.current;
    try {
      const { notes } = await readQuery<{ notes: Note[] }>(QUERY_KEYS.ALL_NOTES).promise;
      if (!mountedRef.current || epoch !== sessionEpochRef.current) {
        return null;
      }
      const note = notes.find((candidate) => candidate.id === noteId);
      return {
        ...(note ?? contextNoteToNote({ id: noteId, title: citation.note_title })),
        display_ordinal: ordinal,
        source_status: citation.source_status ?? 'current',
        source_unavailable: !note,
        cited_content_hash: citation.cited_content_hash,
      };
    } catch {
      return null;
    }
  }, []);

  const deleteSession = useCallback(
    async (id: string) => {
      try {
        const response = await fetch(`${API_ROUTES.CHAT_SESSIONS}/${encodeURIComponent(id)}`, {
          method: 'DELETE',
        });
        if (!response.ok || !mountedRef.current) {
          return;
        }
        if (sessionIdRef.current === id) {
          resetActiveSessionState();
        }
        await fetchSessions();
      } catch (err) {
        // eslint-disable-next-line no-console
        console.error('Error deleting session:', err);
      }
    },
    [fetchSessions, resetActiveSessionState],
  );

  const renameSession = useCallback(
    async (id: string, title: string) => {
      try {
        const response = await fetch(`${API_ROUTES.CHAT_SESSIONS}/${encodeURIComponent(id)}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title }),
        });
        if (!response.ok || !mountedRef.current) {
          return;
        }
        await fetchSessions();
      } catch (err) {
        // eslint-disable-next-line no-console
        console.error('Error renaming session:', err);
      }
    },
    [fetchSessions],
  );

  const sendMessage = useCallback(
    async (content: string) => {
      if (!content.trim()) {
        return;
      }

      const epoch = ++sessionEpochRef.current;

      // Stop any existing stream before starting a new turn.
      stopGenerating();

      // Auto-create session if none exists
      let currentSessionId = sessionId;
      if (!currentSessionId) {
        currentSessionId = await createSession();
        if (!mountedRef.current || epoch !== sessionEpochRef.current) {
          return;
        }
      }

      // Add user message
      const userMessage: ChatMessage = {
        role: 'user',
        content,
        timestamp: Date.now(),
      };

      setMessages((prev) => [...prev, userMessage]);
      setIsLoading(true);
      setError(null);
      setCurrentPhase(null);
      setSuggestions([]);
      setAgentSteps([]);
      setGroundingResult(null);
      lastSeqRef.current = null;

      // Create a placeholder for the assistant's response
      const assistantMessageId = Date.now() + 1;
      const assistantMessage: ChatMessage = {
        role: 'assistant',
        content: '',
        timestamp: assistantMessageId,
      };

      setMessages((prev) => [...prev, assistantMessage]);

      // Prepare request data
      // Scope: omit both keys entirely when unset, so an empty chip row is not
      // sent as an empty filter the backend would have to special-case.
      const scopedDates = dateRange.start || dateRange.end ? dateRange : undefined;
      const payload = {
        messages: [...messages, userMessage].map(({ role, content }) => ({ role, content })),
        stream: true,
        useNotesContext,
        session_id: currentSessionId || undefined,
        tags: selectedTags.length > 0 ? selectedTags : undefined,
        date_range: scopedDates,
      };

      const controller = new AbortController();
      abortControllerRef.current = controller;

      try {
        const response = await fetch(API_ROUTES.CHAT, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
          signal: abortControllerRef.current.signal,
        });

        if (!response.ok) {
          throw new Error(`HTTP error ${response.status}`);
        }

        const reader = response.body?.getReader();
        if (!reader) {
          throw new Error('ReadableStream not supported');
        }

        let accumulatedContent = '';
        let sawDone = false;
        const decoder = new TextDecoder();
        let buffer = '';
        streamingContentRef.current = '';

        const flushStreamContent = () => {
          const content = streamingContentRef.current;
          setMessages((prevMessages) =>
            prevMessages.map((msg) =>
              msg.timestamp === assistantMessageId && msg.role === 'assistant'
                ? { ...msg, content }
                : msg,
            ),
          );
          rafIdRef.current = null;
        };

        const scheduleFlush = () => {
          if (rafIdRef.current === null) {
            rafIdRef.current = requestAnimationFrame(flushStreamContent);
          }
        };

        // Process the stream with new protocol
        const processLines = (lines: string[]) => {
          for (const line of lines) {
            const trimmed = line.trim();
            if (!trimmed) {
              continue;
            }
            if (!mountedRef.current || abortControllerRef.current !== controller) {
              return;
            }

            try {
              const data: StreamMessage & { seq?: number } = JSON.parse(trimmed);

              if (typeof data.seq === 'number') {
                if (lastSeqRef.current !== null && data.seq !== lastSeqRef.current + 1) {
                  // eslint-disable-next-line no-console
                  console.warn(
                    `Stream sequence gap detected: expected ${lastSeqRef.current + 1}, got ${
                      data.seq
                    }`,
                  );
                }
                lastSeqRef.current = data.seq;
              }

              switch (data.type) {
                case 'context':
                  // Notes arrive once at the start
                  if (data.notes && data.notes.length > 0) {
                    setRelevantNotes(data.notes);
                  }
                  if (data.conflicts && data.conflicts.length > 0) {
                    setConflicts(data.conflicts);
                  } else {
                    setConflicts([]);
                  }
                  break;

                case 'delta':
                  // Incremental content token — batch updates via RAF
                  accumulatedContent += data.content;
                  streamingContentRef.current = accumulatedContent;
                  scheduleFlush();
                  break;

                case 'done': {
                  // Cancel pending RAF — final state takes over
                  if (rafIdRef.current !== null) {
                    cancelAnimationFrame(rafIdRef.current);
                    rafIdRef.current = null;
                  }
                  sawDone = true;
                  setCurrentPhase(null);
                  const resolvedContent = data.full_response || accumulatedContent;
                  const normalizedCitations = (data.citations || []).map(normalizeCitation);
                  // Final message with citations
                  setMessages((prevMessages) =>
                    prevMessages.map((msg) =>
                      msg.timestamp === assistantMessageId && msg.role === 'assistant'
                        ? {
                            ...msg,
                            content: resolvedContent,
                            citations: normalizedCitations,
                          }
                        : msg,
                    ),
                  );
                  break;
                }

                case 'error':
                  setError(data.error);
                  setCurrentPhase(null);
                  break;

                case 'verification': {
                  const normalizedCitations = (data.citations || []).map(normalizeCitation);
                  // Update citations with verification results
                  setMessages((prevMessages) =>
                    prevMessages.map((msg) =>
                      msg.timestamp === assistantMessageId && msg.role === 'assistant'
                        ? { ...msg, citations: normalizedCitations }
                        : msg,
                    ),
                  );
                  break;
                }

                case 'phase':
                  setCurrentPhase(data.phase);
                  break;

                case 'suggestions':
                  setSuggestions(data.questions || []);
                  break;

                case 'agent_step':
                  setAgentSteps((prev) => [
                    ...prev,
                    {
                      step_number: data.step_number,
                      action: data.action,
                      params: data.params,
                      result_summary: data.result_summary,
                      notes_found: data.notes_found,
                      reasoning: data.reasoning,
                    },
                  ]);
                  break;

                case 'grounding':
                  setGroundingResult({
                    claims: data.claims,
                    overall_score: data.overall_score,
                    grounded_count: data.grounded_count,
                    total_claims: data.total_claims,
                  });
                  break;
              }
            } catch {
              // eslint-disable-next-line no-console
              console.error('Error parsing stream chunk:', trimmed);
            }
          }
        };

        while (true) {
          const { done, value } = await reader.read();

          if (!mountedRef.current || abortControllerRef.current !== controller) {
            break;
          }

          if (done) {
            buffer += decoder.decode();
            if (buffer.trim()) {
              processLines([buffer]);
            }
            break;
          }

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          // Keep the last (potentially incomplete) line in the buffer
          buffer = lines.pop() || '';
          processLines(lines);
        }

        if (currentSessionId && sawDone && mountedRef.current) {
          await fetchSessions();
        }
      } catch (err) {
        if (
          mountedRef.current &&
          abortControllerRef.current === controller &&
          (err as Error).name !== 'AbortError'
        ) {
          setError(`Error: ${(err as Error).message}`);
          setCurrentPhase(null);
          // eslint-disable-next-line no-console
          console.error('Chat error:', err);
        }
      } finally {
        if (abortControllerRef.current === controller) {
          abortControllerRef.current = null;
          if (mountedRef.current) {
            setIsLoading(false);
          }
        }
      }
    },
    [
      messages,
      stopGenerating,
      useNotesContext,
      selectedTags,
      dateRange,
      sessionId,
      createSession,
      fetchSessions,
    ],
  );

  const newChat = resetActiveSessionState;

  const clearChat = newChat;

  const toggleNotesContext = useCallback(() => {
    setUseNotesContext((prev) => !prev);
  }, []);

  return {
    messages,
    isLoading,
    error,
    relevantNotes,
    conflicts,
    modelName,
    modelInfo,
    useNotesContext,
    selectedTags,
    setSelectedTags,
    dateRange,
    setDateRange,
    availableTags,
    currentPhase,
    suggestions,
    agentSteps,
    groundingResult,
    sendMessage,
    clearChat,
    stopGenerating,
    toggleNotesContext,
    // Session management
    sessionId,
    sessions,
    newChat,
    loadSession,
    loadCitationNote,
    deleteSession,
    renameSession,
    fetchSessions,
  };
};
