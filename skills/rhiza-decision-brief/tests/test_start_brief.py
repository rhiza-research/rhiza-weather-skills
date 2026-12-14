"""Correctness tests for rhiza-decision-brief."""

import pytest
from conftest import load_skill, run_skill


@pytest.fixture(scope="module")
def start_brief():
    return load_skill("rhiza-decision-brief", "start_brief").rhiza_decision_brief


def test_copies_template_and_logo(tmp_path, start_brief):
    run_skill(start_brief, "--out-dir", str(tmp_path))
    assert 'src="rhiza_logo.png"' in (tmp_path / "decision-brief.html").read_text()
    assert (tmp_path / "rhiza_logo.png").read_bytes().startswith(b"\x89PNG")


def test_refuses_to_overwrite(tmp_path, start_brief):
    (tmp_path / "decision-brief.html").write_text("my draft")
    with pytest.raises(SystemExit) as exc:
        run_skill(start_brief, "--out-dir", str(tmp_path))
    assert exc.value.code == 2
    assert (tmp_path / "decision-brief.html").read_text() == "my draft"
