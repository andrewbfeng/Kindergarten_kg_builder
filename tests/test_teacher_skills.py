"""Offline acceptance fixtures for the portable teacher instructions."""
import json
import yaml
import pytest
from conftest import ROOT, SAMPLE_PATH

SKILLS = ROOT / "skills"


@pytest.mark.parametrize("name,operation", [
    ("teaching-design", "get_teaching_context"), ("case-analysis", "get_node"),
    ("knowledge-submission", "save_draft")])
def test_skill_can_be_used_without_a_skill_loader(name, operation):
    source = (SKILLS / name / "SKILL.md").read_text()
    _, front, body = source.split("---", 2)
    spec = yaml.safe_load(front)
    assert spec["name"] == name and spec["description"]
    plain = (SKILLS / "teacher-instructions.md").read_text()
    assert body.strip() in plain
    for phrase in (operation, "追问", "示例", "不执行", "园本事实", "模型建议", "外部依据", "未找到"):
        assert phrase in body
    if name == "knowledge-submission":
        for phrase in ("明确确认", "无写权限", "list_drafts", "冲突", "人工审核", "个人信息"):
            assert phrase in body
        for phrase in ("check_connection", "summary_only", "validate_draft", "16384", "413",
                       "补录", "search_nodes", "主节点", "related_nodes", "USES_RESOURCE",
                       "跨批", "稿号", "未确认", "不自动重投"):
            assert phrase in body


def test_fixed_teacher_evaluation_cases():
    tasks = json.loads((SKILLS / "evaluation.json").read_text())
    assert {t["scenario"] for t in tasks} == {"citation", "empty", "readonly", "untrusted", "conflict"}
    ids = {node["id"] for node in json.loads(SAMPLE_PATH.read_text())["nodes"]}
    for task in tasks:
        assert task["prompt"] and task["expected"] and not task["allow_write"]
        assert set(task["visible"]) <= ids
    assert tasks[0]["visible"] == ["cs-nap"]
