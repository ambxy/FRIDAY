"""Example plugin adapter: git status."""
from friday.adapters import AdapterInfo


def get_adapter_info() -> AdapterInfo:
    return AdapterInfo(
        name="git_status",
        command_template="git status --short",
        approval_required=False,
        description="Show short git status for the current repository",
    )
