"""GitHub issue forms in .github/ISSUE_TEMPLATE must be valid, or GitHub silently ignores them."""
import pytest
import yaml

from conftest import ROOT

TEMPLATE_DIR = ROOT / ".github" / "ISSUE_TEMPLATE"
EXPECTED = ["bug_report.yml", "feature_request.yml"]
FIELD_TYPES = {"markdown", "textarea", "input", "dropdown", "checkboxes"}


@pytest.mark.parametrize("name", EXPECTED)
def test_issue_form_is_valid(name):
    form = yaml.safe_load((TEMPLATE_DIR / name).read_text(encoding="utf-8"))
    assert form["name"] and form["description"]
    assert isinstance(form.get("labels", []), list)
    ids = []
    for field in form["body"]:
        assert field["type"] in FIELD_TYPES
        if field["type"] != "markdown":
            assert field["attributes"]["label"]
            ids.append(field["id"])
    assert len(ids) == len(set(ids)), "field ids must be unique"
    assert any(f.get("validations", {}).get("required") for f in form["body"]), "at least one required field"
