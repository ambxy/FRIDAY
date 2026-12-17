# FRIDAY: Local AI Assistant Orchestrator

**FRIDAY** is a local process that compiles natural-language prompts into structured IR, plans tool steps through an adapter registry, requests approval for side effects, executes actions, and persists audit + session memory. It can optionally consume compiled prompts from a JARVIS daemon over IPC, but it does **not** require JARVIS to run — local Stage-1 compilation (Ollama or heuristic fallback) is enough.

## 1. Architecture Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                         FRIDAY PROCESS                          │
│                                                                 │
│  CLI / stdin  →  Orchestrator                                   │
│       │                                                         │
│       ├─ Memory recall (vector + recent sessions)               │
│       ├─ Compile IR (JARVIS IPC → Ollama → heuristic)           │
│       ├─ Plan steps (adapter selection + args)                  │
│       ├─ Approve side effects                                   │
│       ├─ Execute adapters (core + plugins)                      │
│       └─ Verify / audit / store memory                          │
│                                                                 │
└───────────────┬───────────────────────────────┬─────────────────┘
                │                               │
        Adapter Registry                 Optional IPC
        (core + ./adapters)              \\.\pipe\jarvis
                                         or /tmp/jarvis
                │                               │
                ▼                               ▼
        subprocess tools                   JARVIS daemon
        (read/write/shell)                 (compile IR)
```

## 2. Core Pipeline

```
PARSING → COMPILE → PLAN → APPROVE → EXECUTE → VERIFY → FEEDBACK
```

| Phase | Responsibility |
|---|---|
| **Compile** | Produce IR: `goal`, `scope`, `constraints`, `verification`, `context`, `inferred` |
| **Plan** | Map IR/prompt into `PlanStep`s (`adapter`, `args`, `approval_required`) |
| **Approve** | Prompt user before side effects (`always`/`prompt`/`never`, or `--yes`) |
| **Execute** | Run adapters via sandboxed subprocess |
| **Verify / Feedback** | Capture stdout/stderr/returncode; write audit + memory |

**Modes**
- Single-task (default): one prompt, then exit
- Continuous (`--daemon` / `--continuous`): read prompts from stdin
- Compile-only (`--compile-only`): print IR, skip execution

## 3. Compilation Strategy (local-first)

Order of attempts:

1. **JARVIS daemon IPC** (optional) — if pipe/socket answers `ping`
2. **Ollama** (primary local provider) — JSON IR via `/api/generate`
3. **OpenAI-compatible fallback** — only if API key configured
4. **Heuristic IR** — deterministic parse for common intents (`read`, `run`, `powershell`, …)

FRIDAY remains useful offline. Missing Stage-2 / daemon is not a hard failure.

### IR schema

```json
{
  "goal": "string",
  "scope": ["string"],
  "constraints": ["string"],
  "verification": ["string"],
  "context": ["string"],
  "inferred": ["string"]
}
```

## 4. Tool Adapters

### Core adapters

| Adapter | Template | Approval |
|---|---|---|
| `read_file` | `type {path}` | No |
| `write_file` | `echo {content} > {path}` | Yes |
| `terminal` | `cmd /c {command}` | Yes |
| `powershell` | `powershell -Command "{command}"` | Yes |

### Plugin adapters

Modules in `./adapters/` or paths listed under `[adapters].paths` that export:

```python
def get_adapter_info() -> AdapterInfo: ...
```

Example: `adapters/git_status.py` → `git status --short`.

Broken plugins are skipped with a warning; they do not crash FRIDAY.

## 5. Memory & Audit

- **SQLite** (`~/.config/friday/memory/memory.db` by default)
  - `audit_log`: prompt, IR, adapter, command, result, approvals, duration
  - `sessions`: session lifecycle + outcome
- **Optional ChromaDB** vector collection `friday_memory`
  - Queried before compile to enrich prompts with prior context
  - Degrades gracefully if `chromadb` is not installed

## 6. Configuration (`friday_config.toml`)

Searched in order: `./friday_config.toml`, then `~/.config/friday/friday_config.toml`.

Key sections: `[daemon]`, `[ollama]`, `[providers.*]`, `[memory]`, `[approval]`, `[adapters]`.

## 7. CLI

```bash
friday "read C:\projects\README.md"
friday --compile-only "fix the auth bug"
friday --list-adapters
friday --stats
friday --daemon
friday --yes "run: echo hello"   # auto-approve (careful)
friday --json "list adapters"
```

Package entry point: `friday = friday.cli:main` (see `pyproject.toml`).

## 8. Safety & Governance

- Local-first; no cloud calls without configured keys
- Explicit approval for side effects
- Adapter whitelist via registry (only registered tools run)
- Full audit trail
- Fail-soft: LLM / vector / daemon failures fall back instead of aborting the process
- No credential vault — provider keys stay in local config if you set them

## 9. Implementation Map

| Module | Role |
|---|---|
| `friday/cli.py` | Argument parsing, daemon loop, output formatting |
| `friday/orchestrator.py` | Compile → plan → execute → summarize |
| `friday/llm.py` | Multi-provider LLM wrapper |
| `friday/adapters.py` | Registry, discovery, execution + approval hook |
| `friday/memory.py` | SQLite audit + optional vector memory |
| `friday/config.py` | TOML config load/create |
| `friday/ipc.py` | Optional JARVIS daemon client |

## 10. Roadmap vs Status

| Phase | Status |
|---|---|
| Phase 1 MVP (CLI, compile, read_file, config, audit) | Implemented |
| Phase 2 Extensibility (plugins, terminal/powershell, memory, multi-provider) | Implemented |
| Phase 3 Rich planning (multi-step decompose, verify/retry) | Partial — heuristic planner + sequential execution |
| Phase 4 Polish (IPC client, daemon mode, UX) | Implemented (IPC optional; richer planning still evolving) |

## Getting Started

1. `pip install -e ".[dev]"`
2. Optionally start Ollama with your model
3. Run `friday "read ./README.md"`
4. Add plugins under `./adapters/`

**Key insight:** FRIDAY is useful without JARVIS. The daemon is an acceleration path for compilation; SQLite + local LLM + adapters are the durable core.
