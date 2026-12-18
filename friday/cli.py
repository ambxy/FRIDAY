"""FRIDAY CLI entry point."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Optional

from .config import Config
from .orchestrator import FRIDAYOrchestrator, StepVerification


def _get_version():
    from . import __version__
    return __version__


def _print_compilation_info(result) -> None:
    """Print compilation provider info."""
    if result.llm:
        provider_label = result.llm.provider
        if provider_label == "jarvis-daemon":
            print(f"Compilation: JARVIS daemon (via IPC)")
        elif provider_label == "heuristic":
            print(f"Compilation: Heuristic fallback (no LLM available)")
        else:
            print(f"Compilation: {result.llm.provider} ({result.llm.model})")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="friday",
        description="FRIDAY — local AI assistant orchestrator",
    )
    parser.add_argument("prompt", nargs="?", help="Task prompt to compile and optionally execute")
    parser.add_argument("--version", action="version", version=f"friday {_get_version()}")
    parser.add_argument("--config", help="Path to friday_config.toml")
    parser.add_argument("--provider", help="LLM provider: ollama|openai|openrouter")
    parser.add_argument("--model", help="Model name override")
    parser.add_argument("--compile-only", action="store_true",
                        help="Compile IR only; do not execute adapters")
    parser.add_argument("--exec", dest="exec_mode", action="store_true",
                        help="Force execution of planned adapters")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    parser.add_argument("--yes", "-y", action="store_true",
                        help="Auto-approve side-effect actions (use carefully)")
    parser.add_argument("--list-adapters", action="store_true", help="List registered adapters")
    parser.add_argument("--stats", action="store_true", help="Show memory/audit stats")
    parser.add_argument("--daemon", action="store_true",
                        help="Continuous mode: read prompts from stdin")
    parser.add_argument("--continuous", action="store_true",
                        help="Alias for --daemon")
    parser.add_argument("--chat", action="store_true",
                        help="Chat mode: reply conversationally without task planning")
    return parser


def print_result(result, as_json: bool = False) -> None:
    _print_compilation_info(result)
    if as_json:
        payload = {
            "session_id": result.session_id,
            "prompt": result.prompt,
            "ir": result.ir.to_dict(),
            "plan": [
                {
                    "adapter": s.adapter,
                    "args": s.args,
                    "description": s.description,
                    "approval_required": s.approval_required,
                }
                for s in result.plan
            ],
            "step_results": [
                {
                    "adapter": r.adapter,
                    "command": r.command,
                    "returncode": r.returncode,
                    "stdout": r.stdout,
                    "stderr": r.stderr,
                    "success": r.success,
                }
                for r in result.step_results
            ],
            "llm": result.llm.to_dict() if result.llm else None,
            "success": result.success,
            "summary": result.summary,
            "memory_hits": result.memory_hits,
            "verify": result.step_verifications,
        }
        print(json.dumps(payload, indent=2))
        return

    print("=" * 60)
    print("FRIDAY")
    print("=" * 60)
    print(f"Session: {result.session_id}")
    print(f"Prompt:  {result.prompt}")
    print()
    print("Compiled IR")
    print("-" * 60)
    print(f"Goal: {result.ir.goal}")
    if result.ir.scope:
        print(f"Scope: {', '.join(result.ir.scope)}")
    if result.ir.constraints:
        print(f"Constraints:")
        for c in result.ir.constraints:
            print(f"  - {c}")
    if result.ir.verification:
        print(f"Verification:")
        for v in result.ir.verification:
            print(f"  - {v}")
    if result.ir.context:
        print(f"Context:")
        for c in result.ir.context:
            print(f"  - {c}")
    if result.ir.inferred:
        print(f"Inferred:")
        for i in result.ir.inferred:
            print(f"  - {i}")

    if result.llm and not result.llm.success:
        print()
        print(f"LLM note: {result.llm.error} (used heuristic/fallback where needed)")

    if result.plan:
        print()
        print("Plan")
        print("-" * 60)
        for i, step in enumerate(result.plan, 1):
            print(f"{i}. [{step.adapter}] {step.description or step.args}")

    if result.step_results:
        print()
        print("Results")
        print("-" * 60)
        for i, r in enumerate(result.step_results):
            status = "OK" if r.success else f"FAIL ({r.returncode})"
            print(f"[{status}] {r.command}")
            if r.stdout.strip():
                print(r.stdout.rstrip())
            if r.stderr.strip():
                print(r.stderr.rstrip(), file=sys.stderr)
            if i < len(result.step_verifications) and result.step_verifications[i]:
                v = result.step_verifications[i]
                _print_verification(r, v)

    print()
    print("Summary")
    print("-" * 60)
    print(result.summary)


def _print_verification(result, v: StepVerification) -> None:
    """Print verification details for a step result."""
    if v.check_type == "returncode":
        actual = f"returncode={result.returncode}"
        expected = f"returncode={v.pattern}"
        if actual == expected:
            print(f"    verify: PASS ({v.description})")
        else:
            print(f"    verify: FAIL ({v.description}) — expected {expected}, got {actual}")
    elif v.check_type == "stdout_contains":
        matched = v.pattern in result.stdout
        status = "PASS" if matched else "FAIL"
        print(f"    verify: {status} ({v.description}) — pattern '{v.pattern}' in stdout")
    elif v.check_type == "stderr_contains":
        matched = v.pattern in result.stderr
        status = "PASS" if matched else "FAIL"
        print(f"    verify: {status} ({v.description}) — pattern '{v.pattern}' in stderr")
    else:
        print(f"    verify: ({v.description})")


def run_once(orch: FRIDAYOrchestrator, prompt: str, args) -> int:
    lower = prompt.lower().strip()

    # Chat mode: reply conversationally without task planning
    if args.chat:
        llm_response = orch.llm.chat(prompt)
        if llm_response.success and llm_response.text:
            # Handle Windows encoding issues
            text = llm_response.text
            try:
                print(text)
            except UnicodeEncodeError:
                # Fallback: replace non-encodable characters
                print(text.encode('ascii', 'replace').decode('ascii'))
            return 0
        else:
            print(f"Chat error: {llm_response.error}", file=sys.stderr)
            return 1

    if any(k in lower for k in ("list adapters", "available adapters", "show adapters")):
        adapters = orch.list_adapters()
        if args.json:
            print(json.dumps({"adapters": adapters}, indent=2))
        else:
            print("Registered adapters:")
            for line in adapters:
                print(f"  - {line}")
        return 0

    execute = not args.compile_only
    if args.exec_mode:
        execute = True

    result = orch.run(
        prompt=prompt,
        provider=args.provider,
        model=args.model,
        execute=execute,
    )
    print_result(result, as_json=args.json)
    return 0 if result.success else 1


def run_daemon(orch: FRIDAYOrchestrator, args) -> int:
    print("FRIDAY daemon mode. Enter prompts (empty line or Ctrl+C to exit).")
    while True:
        try:
            print("\nfriday> ", end="", flush=True)
            line = sys.stdin.readline()
            if not line:
                break
            prompt = line.strip()
            if not prompt:
                break
            if prompt in {"exit", "quit", ":q"}:
                break
            code = run_once(orch, prompt, args)
            if code != 0:
                print(f"(exit code {code})", file=sys.stderr)
        except KeyboardInterrupt:
            print("\nShutting down.")
            break
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = Config(config_path=args.config)
        orch = FRIDAYOrchestrator(config=config, auto_approve=args.yes)
    except Exception as e:
        print(f"Error initializing FRIDAY: {e}", file=sys.stderr)
        return 1

    if args.list_adapters:
        for line in orch.list_adapters():
            print(line)
        return 0

    if args.stats:
        stats = orch.memory.stats()
        if args.json:
            print(json.dumps(stats, indent=2))
        else:
            print("FRIDAY memory stats")
            for k, v in stats.items():
                print(f"  {k}: {v}")
        return 0

    if args.daemon or args.continuous:
        return run_daemon(orch, args)

    if not args.prompt:
        parser.print_help()
        return 2

    return run_once(orch, args.prompt, args)


if __name__ == "__main__":
    raise SystemExit(main())