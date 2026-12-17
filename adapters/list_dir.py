"""Plugin adapter: list directory contents."""
from friday.adapters import AdapterInfo


def get_adapter_info() -> AdapterInfo:
    return AdapterInfo(
        name="list_dir",
        command_template="dir {path}",
        approval_required=False,
        description="List directory contents (Windows dir command)",
    )