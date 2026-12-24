---
type: Technical Reference
title: Security Model
description: Security model, secret-handling rules, and the pre-merge security review checklist.
resource: security.md
tags: [docs, security]
timestamp: 2026-06-16T00:00:00Z
okf_version: 0.1
---

# Security

## Secrets

- Secrets live in `secrets.json` / `.env` (git-ignored), never in committed config or code.
- Use `.env.example` for non-secret defaults.
- Secrets never appear in logs, tool output, audit logs, or external-review payloads.


## Agent permission model

- **Default read-only mode:** the scaffolded `.claude/settings.json` allowlist permits only repository inspection (`Bash(git status)`, `Bash(git diff:*)`, `Bash(git log:*)`) and `WebSearch`.
- **Opt-in local writes:** maintainers can opt into local repository writes by copying or merging `.claude/settings.write.example.json` into the active Claude settings. Treat `git add` and `git commit` as local write permissions and enable only for tasks that need them.
- **Remote writes are distinct:** `gh pr`, `gh issue`, and `gh project` mutate remote GitHub state, can notify collaborators, and can trigger automations. They require explicit task intent and target verification; local-write approval alone is insufficient.
- **External export requires explicit approval:** before sending code, prompts, logs, artifacts, generated reports, or review bundles to external providers, obtain explicit approval and verify no secrets or proprietary material are included.
- **Seeded-project default:** projects bootstrapped from this framework inherit the safer read-only `.claude/settings.json` unless a maintainer deliberately opts into write-capable settings.

## HTTP mode

One process answers several local clients, so it checks every request itself, before it reads the body:

- It listens on `127.0.0.1` only, and does not start without a bearer.
- The `Host` header must name this computer and the port (otherwise 421). An `Origin` header must be
  `http://localhost` or `http://127.0.0.1` with a port (403).
- Every path except `/healthCheck` needs the bearer (401), compared in constant time.
- No `.env` file can turn the mode on, choose the port or bearer, or open a media folder.
- It keeps no sessions and nothing between two calls.

Every client that has the bearer uses the same Everypixel account and the same media folders.

## Hard rules

- Validate every external input against a schema; reject malformed payloads (fail-closed).
- Write/side-effecting operations require explicit confirmation and an allowlist.
- No raw shell / arbitrary-code tools without an approval policy.
- Never modify `.git/config` (see [`../.agent/SAFETY.md`](../.agent/SAFETY.md)).

## Review checklist (pre-merge)

- [ ] No secrets, tokens, or credentials in the diff.
- [ ] New inputs validated; injection/path-traversal considered.
- [ ] No new undocumented network calls or secret-storage locations.
- [ ] Side-effecting actions gated behind confirmation/approval.
- [ ] Logs/outputs redact sensitive values.

For new features touching MCP/tools/hooks/remote surfaces, run the
[`threat-modeling-agentic-tools`](../.claude/skills/threat-modeling-agentic-tools/SKILL.md) skill.
