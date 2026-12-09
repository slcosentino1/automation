"""ODD loading in the prompt runner without starting its top-level agent code."""

import ast
import os
from pathlib import Path

import pytest


SOURCE = Path(__file__).parents[1] / "openhands/automation/presets/prompt/sdk_main.py"


@pytest.fixture
def load_guidance():
    tree = ast.parse(SOURCE.read_text())
    function = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_odd_instructions_section"
    )
    namespace = {"os": os}
    exec(
        compile(ast.Module(body=[function], type_ignores=[]), str(SOURCE), "exec"),
        namespace,
    )
    return namespace["_odd_instructions_section"]


def test_missing_odd_does_not_prevent_legacy_prompt_loading(tmp_path, load_guidance):
    assert load_guidance(str(tmp_path)) is None


@pytest.mark.parametrize("content", ["", " \n\t"])
def test_blank_odd_adds_no_prompt_section(tmp_path, load_guidance, content):
    (tmp_path / "ODD.md").write_text(content)
    assert load_guidance(str(tmp_path)) is None


def test_nonempty_odd_is_trimmed_without_requiring_a_workflow(tmp_path, load_guidance):
    (tmp_path / "ODD.md").write_text("  Keep work proportional.\n")
    assert load_guidance(str(tmp_path)) == (
        "## OpenHands Development Discipline (ODD)\n\nKeep work proportional."
    )


def test_repository_instructions_precede_odd_and_event_context():
    source = SOURCE.read_text()
    assert (
        source.index("context_sections.append(repo_instructions)")
        < source.index("context_sections.append(odd_section)")
        < source.index('event_json = json.dumps(event_context["event"]')
    )
