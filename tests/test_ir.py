from friday.orchestrator import CompiledIR, FRIDAYOrchestrator
from friday.config import Config


def test_ir_from_json():
    ir = CompiledIR.from_llm_text(
        '{"goal":"read file","scope":["README.md"],"constraints":[],'
        '"verification":["show content"],"context":[],"inferred":["read_file"]}'
    )
    assert ir.goal == "read file"
    assert ir.scope == ["README.md"]
    assert "read_file" in ir.inferred


def test_ir_from_fenced_json():
    text = """```json
{"goal": "demo", "scope": [], "constraints": [], "verification": [], "context": [], "inferred": []}
```"""
    ir = CompiledIR.from_llm_text(text)
    assert ir.goal == "demo"


def test_ir_fallback_to_goal():
    ir = CompiledIR.from_llm_text("not json at all")
    assert ir.goal == "not json at all"


def test_plan_read_file(tmp_path):
    cfg_path = tmp_path / "friday_config.toml"
    cfg_path.write_text(
        "[approval]\ndefault_policy = \"always\"\n[adapters]\npaths = []\n",
        encoding="utf-8",
    )
    orch = FRIDAYOrchestrator(config=Config(str(cfg_path)), auto_approve=True)
    target = tmp_path / "note.txt"
    target.write_text("hello friday", encoding="utf-8")
    plan = orch._plan(CompiledIR(goal=f"read {target}"), f"read {target}")
    assert len(plan) == 1
    assert plan[0].adapter == "read_file"
    assert plan[0].args["path"] == str(target)
