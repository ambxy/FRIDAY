"""FRIDAY Tool Adapter System

Registry and auto-discovery for tool adapters. Core adapters are built-in;
plugin adapters are auto-discovered from configured paths.
"""
import os
import sys
import importlib.util
import subprocess
import shlex
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable
from dataclasses import dataclass


@dataclass
class AdapterInfo:
    """Adapter metadata."""
    name: str
    command_template: str
    approval_required: bool
    description: str = ""
    schema: Optional[Dict[str, Any]] = None
    shell: bool = False
    platform: Optional[str] = None


@dataclass
class AdapterResult:
    """Adapter execution result."""
    stdout: str
    stderr: str
    returncode: int
    adapter: str
    command: str

    @property
    def success(self) -> bool:
        return self.returncode == 0

    @property
    def combined(self) -> str:
        """stdout + stderr concatenated, for display."""
        return (self.stdout or "") + (self.stderr or "")


class AdapterRegistry:
    """Registry and discovery system for tool adapters."""

    def __init__(self, config):
        """Initialize adapter registry.

        Args:
            config: FRIDAY Config object.
        """
        self.config = config
        self._adapters: Dict[str, AdapterInfo] = {}
        self._register_core_adapters()
        self._discover_plugin_adapters()

    def _register_core_adapters(self) -> None:
        """Register built-in core adapters."""
        windows = sys.platform == "win32"
        core = [
            AdapterInfo(
                name="read_file",
                # Windows: `type` is a cmd builtin → needs shell. POSIX: `cat`.
                command_template=(
                    "cmd /c type \"{path}\"" if windows else "cat {path}"
                ),
                approval_required=False,
                description="Read a file from the filesystem",
                shell=windows,
                platform="win32" if windows else "posix",
            ),
            AdapterInfo(
                name="write_file",
                command_template=(
                    "echo {content} > {path}"
                    if windows
                    else "printf '%s' {content} > {path}"
                ),
                approval_required=True,
                description="Write content to a file",
                shell=windows,
                platform="win32" if windows else "posix",
            ),
            AdapterInfo(
                name="terminal",
                command_template=(
                    "cmd /c {command}" if windows else "sh -c {command}"
                ),
                approval_required=True,
                description="Run a command in the system shell",
                shell=windows,
            ),
            AdapterInfo(
                name="powershell",
                command_template="powershell -NoProfile -Command \"{command}\"",
                approval_required=True,
                description="Run a PowerShell script",
                platform="win32",
            ),
        ]

        for adapter in core:
            if adapter.platform and adapter.platform != sys.platform:
                continue
            self._adapters[adapter.name] = adapter

    def _discover_plugin_adapters(self) -> None:
        """Auto-discover plugin adapters from configured paths."""
        paths = self.config.get_adapter_paths()

        for path_str in paths:
            adapter_dir = Path(path_str)
            if not adapter_dir.exists():
                adapter_dir.mkdir(parents=True, exist_ok=True)
                continue

            for file_path in adapter_dir.glob("*.py"):
                if file_path.name.startswith("_"):
                    continue
                self._load_adapter_from_file(file_path)

    def _load_adapter_from_file(self, file_path: Path) -> None:
        """Load an adapter definition from a Python file.

        The file should expose a `get_adapter_info()` function returning
        an AdapterInfo object.
        """
        try:
            spec = importlib.util.spec_from_file_location(file_path.stem, file_path)
            if spec is None or spec.loader is None:
                return

            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            if hasattr(module, "get_adapter_info"):
                info = module.get_adapter_info()
                if isinstance(info, AdapterInfo):
                    self._adapters[info.name] = info
        except Exception as e:
            # Log and continue - a broken adapter shouldn't kill FRIDAY
            print(f"Warning: Failed to load adapter {file_path}: {e}", file=sys.stderr)

    def get(self, name: str) -> Optional[AdapterInfo]:
        """Get an adapter by name."""
        return self._adapters.get(name)

    def list(self) -> List[AdapterInfo]:
        """List all registered adapters sorted by name."""
        return sorted(self._adapters.values(), key=lambda a: a.name)

    def register(self, info: AdapterInfo) -> None:
        """Register a new adapter at runtime."""
        self._adapters[info.name] = info

    def build_command(self, name: str, **kwargs) -> Optional[str]:
        """Build a command string from adapter template and args.

        Args:
            name: Adapter name.
            **kwargs: Arguments to substitute into the command template.

        Returns:
            Command string, or None if adapter not found.
        """
        adapter = self.get(name)
        if not adapter:
            return None

        try:
            return adapter.command_template.format(**kwargs)
        except KeyError as e:
            raise ValueError(f"Missing argument for adapter '{name}': {e}")

    def execute(self, name: str, approval_fn: Callable[[str], bool],
                **kwargs) -> Optional[AdapterResult]:
        """Execute an adapter with approval flow.

        Args:
            name: Adapter name.
            approval_fn: Function that takes a description and returns bool
                         (True = approved).
            **kwargs: Arguments for the command template.

        Returns:
            AdapterResult, or None if declined or adapter not found.
        """
        adapter = self.get(name)
        if not adapter:
            raise ValueError(f"Unknown adapter: {name}")

        command = self.build_command(name, **kwargs)

        if adapter.approval_required:
            description = self._describe_action(adapter, kwargs)
            if not approval_fn(description):
                return None

        try:
            # On Windows, some adapters need shell=True for built-ins (type, echo).
            # On POSIX, we use shell=True for cat, but prefer direct execution when
            # the command doesn't need shell features.
            use_shell = adapter.shell or (
                sys.platform == "win32"
                and not any(
                    c in command
                    for c in ["|", ">", "<", "&", ";", "$(", "`"]
                )
            )

            # When shell=True, pass command as string; otherwise use list
            if use_shell:
                result = subprocess.run(
                    command,
                    shell=True,
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
            else:
                cmd_parts = shlex.split(command)
                result = subprocess.run(
                    cmd_parts,
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
            return AdapterResult(
                stdout=result.stdout,
                stderr=result.stderr,
                returncode=result.returncode,
                adapter=name,
                command=command,
            )
        except subprocess.TimeoutExpired:
            return AdapterResult(
                stdout="",
                stderr="Command timed out after 300 seconds",
                returncode=124,
                adapter=name,
                command=command,
            )
        except Exception as e:
            return AdapterResult(
                stdout="",
                stderr=str(e),
                returncode=1,
                adapter=name,
                command=command,
            )

    def _describe_action(self, adapter: AdapterInfo, kwargs: Dict[str, Any]) -> str:
        """Build a human-readable description of an action."""
        try:
            command = self.build_command(adapter.name, **kwargs)
            return f"Action: Run adapter '{adapter.name}' ({adapter.description}). Command: {command}"
        except Exception:
            return f"Action: Run adapter '{adapter.name}' ({adapter.description})"