from friday.config import Config
from friday.memory import MemoryStore


def test_audit_and_session(tmp_path):
    cfg = tmp_path / "friday_config.toml"
    mem = tmp_path / "mem"
    mem_path = str(mem).replace("\\", "/")
    cfg.write_text(
        f'[memory]\npath = "{mem_path}"\nvector_store = "none"\n',
        encoding="utf-8",
    )
    store = MemoryStore(Config(str(cfg)))
    sid = store.start_session(goal="test goal", provider="ollama", model="demo")
    store.log_action(
        session_id=sid,
        prompt="hello",
        ir={"goal": "hello"},
        adapter="read_file",
        command="type x",
        stdout="ok",
        stderr="",
        returncode=0,
        approval_requested=False,
        approval_granted=True,
        duration_ms=1.2,
    )
    store.end_session(sid, success=True, notes="done")
    stats = store.stats()
    assert stats["audit_entries"] >= 1
    assert stats["sessions"] >= 1
    actions = store.get_session_actions(sid)
    assert actions[0]["adapter"] == "read_file"
