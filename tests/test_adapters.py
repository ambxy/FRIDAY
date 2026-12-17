from friday.adapters import AdapterRegistry, AdapterInfo
from friday.config import Config


def test_core_adapters_registered(tmp_path):
    cfg = tmp_path / "friday_config.toml"
    cfg.write_text("[adapters]\npaths = []\n", encoding="utf-8")
    registry = AdapterRegistry(Config(str(cfg)))
    names = {a.name for a in registry.list()}
    assert {"read_file", "write_file", "terminal", "powershell"} <= names


def test_build_command(tmp_path):
    cfg = tmp_path / "friday_config.toml"
    cfg.write_text("[adapters]\npaths = []\n", encoding="utf-8")
    registry = AdapterRegistry(Config(str(cfg)))
    cmd = registry.build_command("read_file", path="C:/tmp/a.txt")
    assert "C:/tmp/a.txt" in cmd


def test_plugin_discovery(tmp_path):
    adapters_dir = tmp_path / "adapters"
    adapters_dir.mkdir()
    plugin = adapters_dir / "echo_hi.py"
    plugin.write_text(
        "from friday.adapters import AdapterInfo\n"
        "def get_adapter_info():\n"
        "    return AdapterInfo(name='echo_hi', command_template='echo hi',"
        " approval_required=False, description='echo')\n",
        encoding="utf-8",
    )
    cfg = tmp_path / "friday_config.toml"
    # Use forward slashes for stable TOML on Windows
    path = str(adapters_dir).replace("\\", "/")
    cfg.write_text(f'[adapters]\npaths = ["{path}"]\n', encoding="utf-8")
    registry = AdapterRegistry(Config(str(cfg)))
    assert registry.get("echo_hi") is not None
