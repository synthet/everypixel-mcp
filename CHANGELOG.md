# Changelog — Everypixel MCP

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] - 2026-12-23

### Added

- HTTP mode: with `EVERYPIXEL_MCP_TRANSPORT=http` one process serves many local clients. It listens on
  `127.0.0.1` only and needs a bearer. stdio stays the default.
- The server has an icon in its server info.

### Changed

- Failed tool calls have `isError: true`. Their content is the same as before.
- A `.env` file may start with a byte order mark.
- CI installs the test tools, checks `src` and `tests`, and tests the HTTP mode on Windows.

## [0.1.0] - 2026-10-18

### Added

- Project seeded from `synthet-code-framework`.
- Implemented `everypixel-mcp` (`0.1.0`) exposing all 22 Everypixel Labs v1 endpoints via 8 domain tools (`everypixel_status`, `everypixel_analyze`, `everypixel_image`, `everypixel_video`, `everypixel_lipsync`, `everypixel_tts`, `everypixel_transcribe`, `everypixel_chat`) and 2 static catalog resources (`everypixel://catalog/endpoints`, `everypixel://catalog/models`).
- Added `EVERYPIXEL_MEDIA_ROOTS` + `allow_local_files=True` local path confinement, automatic Data URI encoding for lip-sync, and `confirmed=True` guard on destructive voice deletion.
- Added `everypixel-mcp doctor` CLI diagnostics, `scripts/run_everypixel_mcp.py`, `scripts/install_everypixel_mcp_workstation.py`, and `.claude/skills/everypixel-mcp/SKILL.md`.
