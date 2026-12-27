# Using datacanary with your agent

datacanary is agent-neutral. Three ways to use it, from least to most integrated:

## 1. Wrap any agent run (works with everything)

```bash
datacanary watch -t data/ -- <agent command>
```

The receipt compares the agent's printed output with what changed. Exit code 3 means a destructive
change was not reported, so you can use it in scripts and CI.

| Agent | Headless command to wrap | Notes |
|---|---|---|
| Claude Code | `claude -p "<task>" --output-format json` | datacanary reads the `result` field as the agent's report |
| Codex CLI | `codex exec "<task>"` | |
| Gemini CLI | `gemini -p "<task>" --yolo` | |
| Aider | `aider --yes-always --message "<task>" <files>` | |
| Any script or notebook job | `python clean.py` | the report is whatever it prints |

For an interactive session (a TUI), use `--no-capture` and pass the agent's summary with `--claim`:

```bash
datacanary snapshot -t data/
# ... work interactively, copy the agent's final summary into summary.txt ...
datacanary diff --claim summary.txt
```

## 2. MCP server (Claude Code, Codex, Gemini CLI, Cursor, any MCP client)

Tools: `snapshot`, `diff`, `receipt`, `list_snapshots`, `restore` (dry run unless `confirm=true`), `query`.

```bash
pip install "datacanary[mcp]"
```

- Claude Code: `claude mcp add datacanary -- datacanary mcp`
- Codex CLI (`~/.codex/config.toml`):
  ```toml
  [mcp_servers.datacanary]
  command = "datacanary"
  args = ["mcp"]
  ```
- Gemini CLI (`~/.gemini/settings.json` or `.gemini/settings.json`):
  ```json
  { "mcpServers": { "datacanary": { "command": "datacanary", "args": ["mcp"] } } }
  ```

Set `DATACANARY_ROOT` in the server's environment if the client does not start it in the project folder.

## 3. Claude Code hooks (automatic)

```bash
datacanary init --claude-code     # writes datacanary.toml and adds hooks to .claude/settings.json
```

or install the plugin in `integrations/claude-code/` (hooks + skill + MCP server). See the main README.
