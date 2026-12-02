---
id: TASK-6
title: "Reset mounted chat state after restoring a replacement library"
status: Backlog
labels: [chat, library]
dependencies: []
ordinal: 3000
created_date: "2026-12-02 18:57"
---

## Description

Ensure restoring a replacement SQLite library clears any active mounted chat session state (messages, active session ID, relevant notes, and streaming state) via the existing `resetActiveSessionState` helper in `client/src/hooks/useChat.ts`.
