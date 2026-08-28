import pytest

from app.prompts import PromptRegistry


def test_prompt_reference_renders_declared_variables_strictly(tmp_path):
    (tmp_path / "review.v1.json").write_text(
        '{"name":"review","version":"1.0.0","template":"Review {{ code }}","required_variables":["code"]}',
        encoding="utf-8",
    )
    registry = PromptRegistry(tmp_path)

    rendered = registry.render("review", "1.0.0", {"code": "x = 1"})

    assert rendered.text == "Review x = 1"
    assert rendered.name == "review"
    assert rendered.version == "1.0.0"
    assert len(rendered.content_hash) == 64


def test_prompt_reference_rejects_missing_variables(tmp_path):
    (tmp_path / "review.v1.json").write_text(
        '{"name":"review","version":"1.0.0","template":"Review {{ code }}","required_variables":["code"]}',
        encoding="utf-8",
    )
    registry = PromptRegistry(tmp_path)

    with pytest.raises(ValueError, match="missing_prompt_variable"):
        registry.render("review", "1.0.0", {})
