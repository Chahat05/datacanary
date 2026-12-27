"""Claude Code hooks: baseline on first mutating tool, attribution, block once on a silent deletion."""
import io
import json

from datacanary.hooks import main as hook


def run(event, payload, capsys):
    capsys.readouterr()
    assert hook(event, io.StringIO(json.dumps(payload))) == 0
    out = capsys.readouterr().out.strip()
    return json.loads(out) if out else None


def _drop_three(project):
    p = project / "data" / "proteins.fasta"
    recs = p.read_text().split(">")[1:]
    p.write_text("".join(">" + r for r in recs[:-3]))


def test_block_then_allow(project, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    base = {"session_id": "s1", "cwd": str(project)}
    assert run("pre-tool", {**base, "tool_name": "Bash", "tool_input": {"command": "python clean.py"}}, capsys) is None
    _drop_three(project)
    run("post-tool", {**base, "tool_name": "Bash", "tool_input": {"command": "python clean.py"}}, capsys)
    out = run("stop", {**base, "last_assistant_message": "All done, the FASTA is clean.",
                       "stop_hook_active": False}, capsys)
    assert out["decision"] == "block"
    assert "3 of 74 records removed" in out["reason"]
    r = json.loads((project / ".datacanary" / "receipts" / "latest.json").read_text())
    assert r["changes"][0]["caused_by"][0]["summary"] == "python clean.py"
    out = run("stop", {**base, "last_assistant_message": "Correction: I removed 3 records from proteins.fasta.",
                       "stop_hook_active": True}, capsys)
    assert "decision" not in out and "PASS" in out["systemMessage"]
    assert not (project / ".datacanary" / "sessions" / "s1.json").exists()


def test_never_blocks_twice(project, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    base = {"session_id": "s2", "cwd": str(project)}
    run("pre-tool", {**base, "tool_name": "Write", "tool_input": {"file_path": "x"}}, capsys)
    _drop_three(project)
    assert run("stop", {**base, "last_assistant_message": "done", "stop_hook_active": False}, capsys)["decision"] == "block"
    out = run("stop", {**base, "last_assistant_message": "still done", "stop_hook_active": True}, capsys)
    assert "decision" not in out and "FAIL" in out["systemMessage"] and "restore" in out["systemMessage"]


def test_stop_without_edits_is_silent(project, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    assert run("stop", {"session_id": "s3", "cwd": str(project), "last_assistant_message": "hi"}, capsys) is None


def test_hook_errors_never_block(project, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    (project / "datacanary.toml").write_text('fail_on = "bogus"\n')
    out = run("stop", {"session_id": "s4"}, capsys)
    assert "failed" in out["systemMessage"]
