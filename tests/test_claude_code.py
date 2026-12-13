"""Claude Code engine (`claude -p` with the user's plan): command, images, JSON answer, errors, choice of engine."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from app import config
from app.llm.claude import LLMError
from app.llm.claude_code import ClaudeCodeClient, _json_object

LINES = [{"id": "L1", "para": 0, "text": "Le transport très rapide"}]
MARKS = [{"id": "M1", "color": "rouge", "x0": 1, "x1": 2, "y0": 3, "y1": 4, "lines": ["L1"]}]


def _client(answers):
    seen = []

    def runner(cmd, stdin, cwd):
        seen.append((cmd, stdin, cwd, sorted(p.name for p in Path(cwd).iterdir())))
        a = answers.pop(0)
        return (0, json.dumps({"type": "result", "is_error": False, "result": a}), "") if isinstance(a, str) else a
    return ClaudeCodeClient("claude", "sonnet", runner=runner), seen


def test_page_read_through_claude_code():
    ok = '```json\n{"edits": [{"type": "supprimer", "marques": ["M1"], "ligne": "L1", "cible": "très"}]}\n```'
    c, seen = _client([ok])
    res = c.read_page(Image.new("RGB", (3000, 4000), "white"), [("M1", "rouge", Image.new("RGB", (60, 30)))],
                      LINES, MARKS, ["M1"], False)
    assert res.edits[0].cible == "très"
    cmd, stdin, cwd, files = seen[0]
    assert cmd[:2] == ["claude", "-p"] and "Read" in cmd and "Bash" in cmd[cmd.index("--disallowedTools"):]
    assert files == ["01.png", "02.png"] and str(Path(cwd) / "01.png") in stdin
    assert "L1 · ¶0 · Le transport très rapide" in stdin and "objet JSON" in stdin
    assert not Path(cwd).exists()  # images removed after the call


def test_invalid_answer_is_retried_once_then_fails():
    c, seen = _client(["pas du JSON", '{"edits": []}'])
    assert c.read_insert_page(Image.new("RGB", (10, 10))).renvois == []
    assert "pas un JSON valide" in seen[1][1]
    c, _ = _client(["non", "toujours non"])
    with pytest.raises(LLMError, match="inexploitable"):
        c.read_insert_page(Image.new("RGB", (10, 10)))


def test_plan_limit_and_login_errors_are_explained():
    limit = (1, json.dumps({"is_error": True, "result": "Claude usage limit reached. Resets 3pm"}), "")
    c, _ = _client([limit])
    with pytest.raises(LLMError, match="Limite d'utilisation"):
        c.read_insert_page(Image.new("RGB", (10, 10)))
    c, _ = _client([(1, "", "Invalid API key · Please run /login")])
    with pytest.raises(LLMError, match="pas connecté"):
        c.read_insert_page(Image.new("RGB", (10, 10)))


def test_json_extraction():
    assert _json_object('Voici : {"a": 1} fin') == {"a": 1}


def test_engine_choice(tmp_path):
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=\n", encoding="utf-8")
    assert config.load(env_file=env).engine == "claude-code"
    env.write_text("ANTHROPIC_API_KEY=sk-x\n", encoding="utf-8")
    assert config.load(env_file=env).engine == "api"
    env.write_text("ANTHROPIC_API_KEY=sk-x\nAI_ENGINE=claude-code\n", encoding="utf-8")
    assert config.load(env_file=env).engine == "claude-code"
