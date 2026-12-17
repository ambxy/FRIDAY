# FRIDAY

**FRIDAY** is a local AI assistant orchestrator. It compiles natural-language prompts into structured IR (intermediate representation), plans tool steps, asks for approval before side effects, executes adapters, and remembers past sessions.

It works standalone with a local LLM (Ollama) and can optionally talk to a JARVIS daemon over IPC when one is available.

## Features

- **CLI-first**: `friday "read this file and summarize"`
- **Multi-provider LLM**: Ollama primary; OpenAI / OpenRouter optional fallback
- **Tool adapters**: built-in `read_file`, `write_file`, `terminal`, `powershell` + plugin discovery
- **Approval flow**: side effects require explicit yes
- **Session memory**: SQLite audit log + optional ChromaDB vector memory
- **Heuristic fallback**: still plans/executes common tasks when the LLM is offline
- **Optional JARVIS IPC**: named pipe / Unix socket compile path

## Quick start

```bash
# From the repo root
pip install -e ".[dev]"

# Optional: vector memory
pip install -e ".[memory]"

# Optional: Windows named pipe support for JARVIS daemon IPC
pip install -e ".[win32]"

# Optional: local LLM
# Install Ollama, then: ollama pull gemma2:2b   (or your preferred model)

# Compile only (no adapter execution)
friday "summarize the auth flow" --compile-only

# Read a file (read-only, no approval prompt)
friday "read ./README.md"

# List adapters
friday --list-adapters

# Memory / audit stats
friday --stats

# Continuous mode (FRIDAY reads prompts from stdin)
friday --daemon
```

## Configuration

`friday_config.toml` (cwd) or `~/.config/friday/friday_config.toml`:

```toml
[ollama]
model = "gemma4:e4b"
endpoint = "http://localhost:11434"

[approval]
default_policy = "always"

[adapters]
paths = ["./adapters"]
```

## Plugin adapters

Drop a Python file in `./adapters/` that exports `get_adapter_info()`:

```python
from friday.adapters import AdapterInfo

def get_adapter_info() -> AdapterInfo:
    return AdapterInfo(
        name="git_status",
        command_template="git status --short",
        approval_required=False,
        description="Show short git status",
    )
```

See `adapters/git_status.py` for a working example.

## JARVIS daemon IPC

FRIDAY can compile prompts via an external JARVIS daemon. Install Windows named-pipe support with `pip install -e ".[win32]"`, or use the portable TCP mock for testing:

```bash
# Terminal 1 — mock daemon (TCP works without pywin32)
friday-mock-daemon --tcp

# Terminal 2 — point FRIDAY at it
# friday_config.toml:
#   [daemon]
#   enabled = true
#   pipe_address = "tcp://127.0.0.1:9876"
friday "read ./README.md" --compile-only
# → Compilation: JARVIS daemon (via IPC)
```

Wire protocol (ping / compile / shutdown), IR schema, and a minimal daemon example: [docs/DAEMON_PROTOCOL.md](./docs/DAEMON_PROTOCOL.md).

## Architecture

See [FRIDAY_ARCHITECTURE.md](./FRIDAY_ARCHITECTURE.md) for the full redesign: compile → plan → execute → verify, adapter registry, memory, and IPC.

## Safety

- No automatic cloud calls unless you configure API keys
- Side-effect adapters require approval (unless `--yes` / policy `never`)
- Audit log records prompts, IR, commands, approvals, and outcomes
- FRIDAY does not store credentials beyond optional provider API keys in your local config

## Development

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT
