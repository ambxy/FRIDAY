"""FRIDAY Orchestrator

Main loop: compile → plan → execute → verify → feedback.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .adapters import AdapterRegistry, AdapterResult
from .config import Config
from .ipc import try_daemon_compile
from .llm import LLM, LLMResponse
from .memory import MemoryStore


@dataclass
class CompiledIR:
    """Intermediate Representation produced by Stage 1 compilation."""

    goal: str = ""
    scope: List[str] = field(default_factory=list)
    constraints: List[str] = field(default_factory=list)
    verification: List[str] = field(default_factory=list)
    context: List[str] = field(default_factory=list)
    inferred: List[str] = field(default_factory=list)
    raw_text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal": self.goal,
            "scope": self.scope,
            "constraints": self.constraints,
            "verification": self.verification,
            "context": self.context,
            "inferred": self.inferred,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], raw_text: str = "") -> "CompiledIR":
        def as_list(value: Any) -> List[str]:
            if value is None:
                return []
            if isinstance(value, list):
                return [str(v) for v in value]
            return [str(value)]

        return cls(
            goal=str(data.get("goal", "")),
            scope=as_list(data.get("scope")),
            constraints=as_list(data.get("constraints")),
            verification=as_list(data.get("verification")),
            context=as_list(data.get("context")),
            inferred=as_list(data.get("inferred")),
            raw_text=raw_text,
        )

    @classmethod
    def from_llm_text(cls, text: str) -> "CompiledIR":
        """Parse IR JSON from LLM output, with resilient fallback."""
        cleaned = text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned)

        try:
            data = json.loads(cleaned)
            if isinstance(data, dict):
                return cls.from_dict(data, raw_text=text)
        except json.JSONDecodeError:
            pass

        # Extract first JSON object if model wrapped extra prose
        match = re.search(r"\{[\s\S]*\}", cleaned)
        if match:
            try:
                data = json.loads(match.group(0))
                if isinstance(data, dict):
                    return cls.from_dict(data, raw_text=text)
            except json.JSONDecodeError:
                pass

        # Fallback: treat whole response as goal
        return cls(goal=cleaned or text, raw_text=text)


@dataclass
class PlanStep:
    """A single executable step in a task plan."""

    adapter: str
    args: Dict[str, Any]
    description: str = ""
    approval_required: bool = True


@dataclass
class StepVerification:
    """Verification check for a step's output."""

    check_type: str  # "stdout_contains", "stderr_contains", "returncode", "custom"
    pattern: str
    description: str = ""
    pass_criteria: str = "pass"  # "pass" or "fail" on match


@dataclass
class ExecutionResult:
    """Result of a full FRIDAY run."""

    session_id: str
    prompt: str
    ir: CompiledIR
    plan: List[PlanStep]
    step_results: List[AdapterResult]
    llm: Optional[LLMResponse]
    success: bool
    summary: str
    memory_hits: List[Dict[str, Any]] = field(default_factory=list)
    step_verifications: List[Optional[StepVerification]] = field(
        default_factory=list
    )


class FRIDAYOrchestrator:
    """Compile → plan → execute → verify orchestration loop.

    Supports optional JARVIS daemon integration via IPC (Windows named pipes
    or Unix domain sockets). Falls back to local LLM if daemon is unavailable.
    """

    def __init__(self, config: Optional[Config] = None, auto_approve: bool = False):
        self.config = config or Config()
        self.llm = LLM(self.config)
        self.adapters = AdapterRegistry(self.config)
        self.memory = MemoryStore(self.config)
        self.auto_approve = auto_approve
        approval_cfg = self.config.get_approval_config()
        self.default_policy = approval_cfg.get("default_policy", "always")
        self._daemon_used = False

    @property
    def daemon_used(self) -> bool:
        """Check if JARVIS daemon was used for compilation in last run."""
        return self._daemon_used

    def run(self, prompt: str, provider: Optional[str] = None,
            model: Optional[str] = None, execute: bool = True) -> ExecutionResult:
        """Run a full FRIDAY cycle for a user prompt.

        Compilation order:
        1. Try JARVIS daemon (if configured and running)
        2. Try Ollama LLM (local-first default)
        3. Fall back to heuristic IR when all else fails
        """
        session_id = self.memory.start_session(goal=prompt, provider=provider, model=model)
        started = time.time()

        memory_hits = self.memory.search_memory(prompt, n_results=5)
        enriched = self._enrich_prompt(prompt, memory_hits)

        # Stage 1: Try JARVIS daemon first, then local LLM, then heuristic
        ir, llm_response = self._compile_stage(enriched, provider, model)

        plan = self._plan(ir, prompt)
        step_results: List[AdapterResult] = []
        step_verifications: List[Optional[StepVerification]] = []

        if execute and plan:
            for step in plan:
                result = self._execute_step(session_id, prompt, ir, step)
                if result is None:
                    # User declined
                    self.memory.end_session(session_id, success=False, notes="User declined action")
                    return ExecutionResult(
                        session_id=session_id,
                        prompt=prompt,
                        ir=ir,
                        plan=plan,
                        step_results=step_results,
                        llm=llm_response,
                        success=False,
                        summary="Action declined by user.",
                        memory_hits=memory_hits,
                        step_verifications=step_verifications,
                    )
                step_results.append(result)
                # Collect verification for this step
                verif = self._derive_verification(step, result)
                step_verifications.append(verif)
                if not result.success:
                    break

        success = bool(step_results) and all(r.success for r in step_results) if execute and plan else llm_response.success
        if not execute:
            success = True

        summary = self._summarize(ir, plan, step_results, execute, step_verifications)
        duration_ms = (time.time() - started) * 1000

        self.memory.log_action(
            session_id=session_id,
            prompt=prompt,
            ir=ir.to_dict(),
            duration_ms=duration_ms,
            error=None if success else summary,
        )
        self.memory.store_memory(
            content=f"Prompt: {prompt}\nGoal: {ir.goal}\nSummary: {summary}",
            metadata={"session_id": session_id, "success": success},
            doc_id=f"session_{session_id}",
        )
        self.memory.end_session(session_id, success=success, notes=summary)

        return ExecutionResult(
            session_id=session_id,
            prompt=prompt,
            ir=ir,
            plan=plan,
            step_results=step_results,
            llm=llm_response,
            success=success,
            summary=summary,
            memory_hits=memory_hits,
            step_verifications=step_verifications,
        )

    def _compile_stage(self, prompt: str, provider: Optional[str] = None,
                       model: Optional[str] = None) -> tuple:
        """Stage 1 compilation with fallback chain.

        Returns:
            Tuple of (CompiledIR, LLMResponse)
        """
        # Try JARVIS daemon first (if configured)
        daemon_cfg = self.config.get_daemon_config()
        daemon_enabled = daemon_cfg.get("enabled", True)  # Default enabled
        pipe_address = daemon_cfg.get("pipe_address")

        if daemon_enabled and pipe_address:
            daemon_result = try_daemon_compile(self.config, prompt)
            if daemon_result:
                self._daemon_used = True
                text = daemon_result.get("ir", {})
                if isinstance(text, dict):
                    ir = CompiledIR.from_dict(text, raw_text=text)
                else:
                    ir = CompiledIR.from_dict({}, raw_text=str(text))
                # Daemon doesn't provide LLM response, create a stub
                llm_response = LLMResponse(
                    text=str(text),
                    provider="jarvis-daemon",
                    model="daemon",
                    success=True,
                )
                return ir, llm_response

        # Try Ollama LLM (local-first default)
        llm_response = self.llm.compile_prompt(prompt, provider=provider, model=model)
        ir = CompiledIR.from_llm_text(llm_response.text if llm_response.success else "")

        if llm_response.success and ir.goal:
            return ir, llm_response

        # Ultimate fallback: heuristic IR
        ir = self._heuristic_ir(prompt)
        error_msg = llm_response.error if not llm_response.success else None
        llm_response = LLMResponse(
            text="",
            provider="heuristic",
            model="",
            success=False,
            error=error_msg or "Used heuristic fallback",
        )
        return ir, llm_response

    def list_adapters(self) -> List[str]:
        return [f"{a.name}: {a.description}" for a in self.adapters.list()]

    def _enrich_prompt(self, prompt: str, memory_hits: List[Dict[str, Any]]) -> str:
        if not memory_hits:
            return prompt
        snippets = []
        for hit in memory_hits[:3]:
            content = hit.get("content", "")
            snippets.append(content[:300])
        joined = "\n---\n".join(snippets)
        return (
            f"{prompt}\n\n"
            f"[Relevant past FRIDAY memory]\n{joined}"
        )

    def _heuristic_ir(self, prompt: str) -> CompiledIR:
        """Deterministic Stage-1 fallback when LLM is unavailable."""
        lower = prompt.lower()
        goal = prompt.strip()
        scope: List[str] = []
        constraints = ["Ask for approval before side effects"]
        verification = ["Report stdout/stderr and exit code"]
        context: List[str] = []
        inferred: List[str] = []

        path_match = re.search(r'[A-Za-z]:\\[^\s"]+|/[^\s"]+', prompt)
        if "read" in lower and path_match:
            inferred.append("Likely read_file adapter")
            scope.append(path_match.group(0))
        elif any(k in lower for k in ("list adapters", "available adapters", "show adapters")):
            inferred.append("List adapters request")
        elif any(k in lower for k in ("powershell", "ps1")):
            inferred.append("Likely powershell adapter")
        elif any(k in lower for k in ("run ", "execute ", "cmd ", "terminal", "command")):
            inferred.append("Likely terminal adapter")
        else:
            inferred.append("Compile-only or planning request")

        return CompiledIR(
            goal=goal,
            scope=scope,
            constraints=constraints,
            verification=verification,
            context=context,
            inferred=inferred,
            raw_text="(heuristic fallback)",
        )

    def _derive_verification(self, step: PlanStep, result: AdapterResult) -> Optional[StepVerification]:
        """Derive a verification check from the step and its result."""
        # For read_file: verify file exists and has content
        if step.adapter == "read_file" and result.success:
            path = step.args.get("path", "")
            return StepVerification(
                check_type="returncode",
                pattern="0",
                description=f"Read file verification: {path}",
                pass_criteria="pass",
            )
        # For write_file: verify returncode 0
        if step.adapter == "write_file":
            return StepVerification(
                check_type="returncode",
                pattern="0",
                description="Write file verification: returncode should be 0",
                pass_criteria="pass",
            )
        # For terminal/powershell: check returncode is 0
        if step.adapter in ("terminal", "powershell"):
            return StepVerification(
                check_type="returncode",
                pattern="0",
                description=f"{step.adapter} verification: command exit code should be 0",
                pass_criteria="pass",
            )
        return None

    def _plan(self, ir: CompiledIR, prompt: str) -> List[PlanStep]:
        """Decompose IR into executable adapter steps."""
        lower = prompt.lower()
        steps: List[PlanStep] = []

        if any(k in lower for k in ("list adapters", "available adapters", "show adapters")):
            return []  # handled by CLI

        # Explicit read requests
        path_match = re.search(r'[A-Za-z]:\\[^\s"]+|/[^\s"]+|\./[^\s"]+|[\w./\\-]+\.\w+', prompt)
        if re.search(r"\bread\b", lower) and path_match:
            path = path_match.group(0).strip("\"'")
            steps.append(PlanStep(
                adapter="read_file",
                args={"path": path},
                description=f"Read file {path}",
                approval_required=False,
            ))
            return steps

        # Write file: write ... to PATH / create file PATH with ...
        write_match = re.search(
            r'(?:write|create)\s+(?:file\s+)?(?P<path>[^\s]+)\s+(?:with|containing|:)\s+(?P<content>.+)$',
            prompt,
            re.IGNORECASE,
        )
        if write_match:
            steps.append(PlanStep(
                adapter="write_file",
                args={
                    "path": write_match.group("path"),
                    "content": write_match.group("content").strip("\"'"),
                },
                description=f"Write file {write_match.group('path')}",
                approval_required=True,
            ))
            return steps

        # PowerShell
        ps_match = re.search(r'(?:powershell|ps)\s*[:\-]\s*(.+)$', prompt, re.IGNORECASE)
        if ps_match:
            steps.append(PlanStep(
                adapter="powershell",
                args={"command": ps_match.group(1).strip()},
                description="Run PowerShell command",
                approval_required=True,
            ))
            return steps

        # Terminal / run
        run_match = re.search(r'(?:run|execute|terminal|cmd)\s*[:\-]?\s*(.+)$', prompt, re.IGNORECASE)
        if run_match and not re.search(r"\bread\b", lower):
            steps.append(PlanStep(
                adapter="terminal",
                args={"command": run_match.group(1).strip()},
                description="Run terminal command",
                approval_required=True,
            ))
            return steps

        # IR-driven hints from inferred/context
        blob = " ".join(ir.inferred + ir.context + [ir.goal]).lower()
        if "read_file" in blob and path_match:
            steps.append(PlanStep(
                adapter="read_file",
                args={"path": path_match.group(0).strip("\"'")},
                description="Read file from IR hint",
                approval_required=False,
            ))

        return steps

    def _execute_step(self, session_id: str, prompt: str, ir: CompiledIR,
                      step: PlanStep) -> Optional[AdapterResult]:
        approval_fn = self._make_approval_fn(step)

        started = time.time()
        result = self.adapters.execute(step.adapter, approval_fn, **step.args)
        duration_ms = (time.time() - started) * 1000

        if result is None:
            self.memory.log_action(
                session_id=session_id,
                prompt=prompt,
                ir=ir.to_dict(),
                adapter=step.adapter,
                approval_requested=True,
                approval_granted=False,
                duration_ms=duration_ms,
                error="User declined",
            )
            return None

        self.memory.log_action(
            session_id=session_id,
            prompt=prompt,
            ir=ir.to_dict(),
            adapter=result.adapter,
            command=result.command,
            stdout=result.stdout,
            stderr=result.stderr,
            returncode=result.returncode,
            approval_requested=step.approval_required,
            approval_granted=True,
            duration_ms=duration_ms,
        )
        return result

    def _make_approval_fn(self, step: PlanStep) -> Callable[[str], bool]:
        policy = self.default_policy

        def approve(description: str) -> bool:
            if self.auto_approve or policy == "never":
                # "never" means never prompt (auto-allow) — kept for advanced users
                return True
            if policy == "prompt" or policy == "always":
                print(f"\n{description}")
                print("Accept? [y/N] ", end="", flush=True)
                try:
                    answer = input().strip().lower()
                except EOFError:
                    return False
                return answer in {"y", "yes"}
            return False

        # Read-only adapters skip prompt regardless of policy
        adapter = self.adapters.get(step.adapter)
        if adapter and not adapter.approval_required:
            return lambda _desc: True
        return approve

    def _summarize(self, ir: CompiledIR, plan: List[PlanStep],
                   results: List[AdapterResult], execute: bool,
                   step_verifications: List[Optional[StepVerification]]) -> str:
        if not execute:
            return f"Compiled IR for goal: {ir.goal or '(empty)'}"
        if not plan:
            return f"No executable steps derived. Goal: {ir.goal or '(empty)'}"
        if not results:
            return "No steps executed."
        lines = []
        for i, (step, result) in enumerate(zip(plan, results)):
            status = "OK" if result.success else f"FAIL({result.returncode})"
            verif_info = ""
            if i < len(step_verifications) and step_verifications[i]:
                v = step_verifications[i]
                if v.check_type == "returncode":
                    actual = f"returncode={result.returncode}"
                    expected = v.pattern
                    match_str = "MATCH" if actual == expected else "MISMATCH"
                    verif_info = f" [{match_str}: expect={expected}]"
            lines.append(f"[{status}] {step.adapter}: {step.description or result.command}{verif_info}")
        return "\n".join(lines)