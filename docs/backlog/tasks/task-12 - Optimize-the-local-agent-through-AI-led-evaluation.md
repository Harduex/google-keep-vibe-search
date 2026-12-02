---
id: TASK-12
title: "Optimize the local agent through AI-led evaluation"
status: Backlog
labels: [research, agent, chat]
dependencies: []
ordinal: 8000
created_date: "2026-12-02 23:09"
---

## Description

Use Codex or another AI agent to systematically evaluate and improve the local agent. Establish how it performs today, identify failures, and iteratively optimize prompts, tool use, context selection and budgets, and stopping behavior. Evaluate against the current baseline rather than assuming a change helps.

Use isolated synthetic notes and local-model experiments, including LM Studio where appropriate. Keep the experiment record in docs/research/; never inspect personal notes or log note contents or prompts.

## Acceptance Criteria

- [ ] Establish a reproducible baseline covering task completion, answer and citation quality, tool-use reliability, and latency.
- [ ] Use an AI agent to run evaluation and improvement cycles against representative synthetic scenarios.
- [ ] Compare the final candidate with the original baseline on held-out scenarios and record gains, regressions, and trade-offs.
- [ ] Retain changes supported by measured improvement and record remaining limitations and follow-up opportunities.
