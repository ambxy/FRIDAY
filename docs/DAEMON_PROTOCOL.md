# JARVIS Daemon Protocol

FRIDAY can optionally send its Stage 1 compilation step to an external
**JARVIS daemon** over IPC instead of using a local LLM. This document
describes the wire protocol so you can build a daemon that FRIDAY talks to.

## Transport

| Platform | Default address | Notes |
|---|---|---|
| Windows | `\\.\pipe\jarvis` | Named pipe. Requires `pywin32` (`pip install friday-orchestrator[win32]`). |
| Unix/Linux | `/tmp/jarvis` | Unix domain socket. |
| Any (testing) | `tcp://127.0.0.1:9876` | TCP loopback. Used by `friday-mock-daemon --tcp`. |
| Any | configured in `friday_config.toml` | `[daemon] pipe_address = "..."` |

Set the address explicitly so both sides agree:

```toml
# friday_config.toml
[daemon]
enabled = true
pipe_address = "\\\\.\\pipe\\jarvis"   # or "/tmp/jarvis"
```

FRIDAY checks the daemon **first**, then falls back to Ollama, then to the
heuristic compiler. A daemon that is down is not an error — it is a fallback.

## Framing

One JSON request per **newline-terminated** message:

```
{"cmd": "ping"}\n
{"cmd": "compile", "raw": "read ./README.md", "profile": "cli-agent"}\n
{"cmd": "shutdown"}\n
```

The reply is likewise one newline-terminated JSON object.

On Windows named pipes, FRIDAY writes the request with `win32file.WriteFile`
and reads the reply with `win32file.ReadFile` (up to 65536 bytes). With
`PIPE_TYPE_MESSAGE` framing the pipe preserves the request boundary; with byte
framing, the `\n` terminator is what delimits the request.

## Requests

### `ping`

Liveness check. The reply **must** contain `alive: true`.

```json
{"cmd": "ping"}
```
```json
{"alive": true, "daemon": "your-daemon-name"}
```

### `compile`

Compile a natural-language prompt into an IR object.

| Field | Type | Required | Notes |
|---|---|---|---|
| `cmd` | str | yes | `"compile"` |
| `raw` | str | yes | The user's prompt. |
| `profile` | str | no | Compilation profile, default `"cli-agent"`. |
| `model` | str | no | Model hint, if you route per-model. |
| ... | ... | no | Any extra keys are ignored by FRIDAY. |

Reply:

```json
{
  "ok": true,
  "ir": {
    "goal": "Read file ./README.md",
    "scope": ["./README.md"],
    "constraints": ["Ask for approval before side effects"],
    "verification": ["Report stdout/stderr and exit code"],
    "context": ["profile=cli-agent"],
    "inferred": ["Likely read_file adapter"]
  }
}
```

The `ir` object accepts these fields, each a string or a list of strings
(FRIDAY coerces scalars to one-element lists):

- `goal` — what the user wants accomplished. FRIDAY treats a missing or empty
  goal as a failed compilation and falls through to the next provider.
- `scope` — paths, hosts, or URLs the task is bounded by.
- `constraints` — rules the execution must respect.
- `verification` — commands or checks that decide success.
- `context` — free-form facts the executor may need.
- `inferred` — your own hints (adapter guesses, ambiguity notes, etc.). The
  heuristic planner looks for `read_file` / `terminal` / `powershell` hints here.

FRIDAY consumes the daemon reply through `CompiledIR.from_dict`, so a daemon
that returns `{"ir": {...}}` is enough — the LLM layer is bypassed entirely.

### `shutdown`

Ask the daemon to exit. Reply:

```json
{"ok": true, "shutdown": true}
```

FRIDAY does not send this automatically in the CLI path today; it exists so
tooling can stop the daemon over the same IPC channel.

### Unknown commands

Reply with `ok: false` and an `error` string. FRIDAY ignores the body on the
paths it uses, but a clear error helps debugging.

```json
{"ok": false, "error": "unknown cmd: frobnicate"}
```

## Error handling

- The daemon sets a socket/pipe **timeout** on FRIDAY's side (`2.0s` for
  `ping`/`compile`). Slow daemons should complete `compile` well inside that.
- Any exception — refused connection, malformed JSON, timeout — makes
  `try_daemon_compile` return `None`, and the orchestrator silently proceeds
  to Ollama. There is no retry storm.
- `ping` is a separate request inside `try_daemon_compile`. A daemon must
  answer `ping` before `compile` is attempted, so the socket open does not
  cost a full compile round-trip when the daemon is dead.

## Testing with the mock daemon

FRIDAY ships a protocol-conformant mock daemon:

```bash
# Portable (recommended on Windows without pywin32)
friday-mock-daemon --tcp

# Named pipe (needs pywin32)
friday-mock-daemon --address \\.\pipe\jarvis

# Unix socket
friday-mock-daemon --address /tmp/jarvis
friday-mock-daemon --socket-file
```

Point `friday_config.toml` at the same address and run:

```toml
[daemon]
enabled = true
pipe_address = "tcp://127.0.0.1:9876"
```

```bash
friday "read ./README.md" --compile-only
# → Compilation: JARVIS daemon (via IPC)
```

The mock has no LLM: `compile` returns a deterministic IR built from a small
keyword heuristic (see `build_ir` in `friday/mock_daemon.py`), which is enough
to exercise the full IPC path.

## Minimal daemon example (Unix socket, stdlib only)

```python
import json, socket, threading

IR_SCHEMA = {"goal": "", "scope": [], "constraints": [], "verification": [],
             "context": [], "inferred": []}

def compile_ir(raw: str) -> dict:
    ir = dict(IR_SCHEMA)
    ir["goal"] = f"Compiled: {raw}"
    return ir

def handle(conn):
    conn.settimeout(2.0)
    data = b""
    while b"\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            break
        data += chunk
    payload = json.loads(data.decode().strip() or "{}")
    cmd = payload.get("cmd")
    if cmd == "ping":
        reply = {"alive": True}
    elif cmd == "compile":
        reply = {"ok": True, "ir": compile_ir(payload.get("raw", ""))}
    elif cmd == "shutdown":
        reply = {"ok": True, "shutdown": True}
    else:
        reply = {"ok": False, "error": f"unknown cmd: {cmd}"}
    conn.sendall((json.dumps(reply) + "\n").encode())
    conn.close()

server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind("/tmp/jarvis")
server.listen(5)
while True:
    conn, _ = server.accept()
    threading.Thread(target=handle, args=(conn,), daemon=True).start()
```

A Windows named-pipe version is the same shape, with
`win32pipe.CreateNamedPipe` / `win32file.ReadFile` / `win32file.WriteFile`
replacing the socket calls — see `MockJarvisDaemon._serve_named_pipe` for a
working implementation.

## Notes on the current FRIDAY daemon flags

`friday --daemon` and `friday --continuous` launch FRIDAY's own stdin loop
(reading prompts from your terminal), which is separate from talking to an
external JARVIS daemon. The external daemon path is what this document
describes; the `--daemon` flag is FRIDAY acting as the long-running process
consuming prompts locally.