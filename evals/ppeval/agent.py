"""Host adapters: run one assistant turn and return its reply and receipt.

Only `claude` (Claude Code headless, `claude -p`) is built:

- cwd is the sandbox, outside the developer's project folders and any git work tree, so no project
  CLAUDE.md and no project auto-memory load. `--setting-sources local` also drops the user-level
  ~/.claude/CLAUDE.md, user settings, hooks, output style and language (verified on 2.1.337: a
  probe asking for user-level instructions answered NONE). The six built-in plugins and the
  built-in skills list still load; the Skill tool is not given, so skills cannot run.
- `--tools` names exactly the tools the assistant needs; `--strict-mcp-config` drops every MCP
  server. `--allowedTools` pre-approves them, since user permission settings are not loaded.
- CLAUDE_ENV_FILE points at the sandbox's host/env.sh, which Claude Code sources before every
  Bash command: HOME, PATH and the PacePal variables point into the sandbox, and the local Bridge.
  Claude Code also sources a snapshot of the login shell before each command; ZDOTDIR points at an
  empty folder so that snapshot holds only the system zsh setup, not the developer's ~/.zshrc.
- A turn is accepted only when `is_error` is false and `subtype` is `success`; anything else is an
  absent turn (harness error), never an empty reply.

Adding another host (for example `grok` or `codex`): write a class with the same `run_turn`
signature that starts that CLI from the sandbox cwd, gives it a shell whose environment comes from
host/env.sh (for CLIs without an env-file hook, wrap each command in `source host/env.sh && ...`
through a wrapper shell on PATH), passes `system` as its system or developer prompt, resumes
the same conversation for `session_id`, and maps its envelope to TurnResult. Register it in
ADAPTERS under a model prefix (for example `grok:grok-5`). Receipt rules stay the same: a turn
without an explicit success signal is absent.
"""
from __future__ import annotations

import json
import os
import pathlib
import shlex
import subprocess
import time

TOOLS = "Bash,Read,Write,Edit"


class TurnResult(dict):
    """Envelope summary of one assistant turn."""

    @property
    def ok(self):
        return self.get("status") == "ok"


def _clean_env(env_file):
    """Environment of the claude process: no PacePal or Garmin variables, the host env file, and a
    shell that skips the developer's zsh startup files (ZDOTDIR is an empty folder), so the shell
    snapshot Claude Code takes carries no personal aliases, functions or PATH changes."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GARMIN_", "WRIST_", "PACEPAL_", "CLAUDE_ENV_FILE", "ANTHROPIC_API_KEY", "ZDOTDIR"))}
    if env_file:
        env["CLAUDE_ENV_FILE"] = str(env_file)
        zdot = pathlib.Path(env_file).parent / "zdotdir"
        zdot.mkdir(exist_ok=True)
        env["ZDOTDIR"] = str(zdot)
        host_tz = _exported(env_file, "TZ")
        if host_tz:  # the date Claude Code shows is the host machine's local date
            env["TZ"] = host_tz
    return env


def _exported(env_file, name):
    """The value `export NAME=...` sets in the host env file, or None."""
    try:
        for line in pathlib.Path(env_file).read_text(encoding="utf-8").splitlines():
            if line.startswith(f"export {name}="):
                return shlex.split(line[len(f"export {name}="):])[0]
    except (OSError, ValueError, IndexError):
        pass
    return None


def parse_envelope(stdout):
    try:
        data = json.loads(stdout)
    except ValueError:
        # stream or noise before the envelope: take the last JSON object line
        data = None
        for line in reversed(stdout.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    data = json.loads(line)
                    break
                except ValueError:
                    continue
    return data if isinstance(data, dict) else None


class ClaudeAdapter:
    kind = "claude"

    def __init__(self, model, max_turns=80, timeout=1800, binary="claude"):
        self.model = model
        self.max_turns = max_turns
        self.timeout = timeout
        self.binary = binary

    def command(self, prompt, *, system, session_id=None, json_schema=None, tools=TOOLS):
        cmd = [self.binary, "-p", prompt, "--model", self.model, "--output-format", "json",
               "--setting-sources", "local", "--strict-mcp-config"]
        if tools:
            cmd += ["--tools", tools, "--allowedTools", tools, "--max-turns", str(self.max_turns)]
        else:
            cmd += ["--tools", ""]
        if system:
            cmd += ["--append-system-prompt", system]
        if session_id:
            cmd += ["--resume", session_id]
        if json_schema is not None:
            cmd += ["--json-schema", json.dumps(json_schema)]
        return cmd

    def run_turn(self, prompt, *, cwd, env_file, system, session_id=None, out_prefix=None,
                 json_schema=None, tools=TOOLS):
        cmd = self.command(prompt, system=system, session_id=session_id, json_schema=json_schema, tools=tools)
        started = time.time()
        try:
            proc = subprocess.run(cmd, cwd=str(cwd), env=_clean_env(env_file), stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=self.timeout)
            stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
        except subprocess.TimeoutExpired as err:
            stdout = err.stdout.decode() if isinstance(err.stdout, bytes) else (err.stdout or "")
            stderr = (err.stderr.decode() if isinstance(err.stderr, bytes) else (err.stderr or "")) + "\nTIMEOUT"
            code = -9
        wall = time.time() - started
        if out_prefix:
            pathlib.Path(str(out_prefix) + ".envelope.json").write_text(stdout or "", encoding="utf-8")
            if stderr:
                pathlib.Path(str(out_prefix) + ".stderr.txt").write_text(stderr, encoding="utf-8")
        env = parse_envelope(stdout or "") or {}
        result = TurnResult(
            exit_code=code, wall_seconds=round(wall, 1),
            is_error=env.get("is_error"), subtype=env.get("subtype"),
            reply=env.get("result") if isinstance(env.get("result"), str) else None,
            structured=env.get("structured_output"),
            session_id=env.get("session_id") or session_id,
            cost_usd=float(env.get("total_cost_usd") or 0.0),
            num_turns=env.get("num_turns"), duration_ms=env.get("duration_ms"),
            permission_denials=env.get("permission_denials") or [],
            errors=env.get("errors") or [], terminal_reason=env.get("terminal_reason"),
            stderr_tail=(stderr or "")[-600:],
        )
        if env.get("is_error") is False and env.get("subtype") == "success":
            result["status"] = "ok"
        else:
            result["status"] = "absent"
            api = (f"; api_error={env.get('api_error_status')} {env.get('api_error')}"
                   if env.get("api_error_status") or env.get("api_error") else "")
            result["absent_reason"] = (env.get("subtype") or "no envelope") + api + (
                f"; errors={env.get('errors')}" if env.get("errors") else "") + (f"; exit={code}" if code else "")
            result["usage_limit"] = env.get("api_error_status") == 429 or "limit" in str(env.get("api_error") or "")
        return result


ADAPTERS = {"claude": ClaudeAdapter}


def adapter_for(model, **kw):
    """`claude-sonnet-5-5` or `claude:claude-sonnet-5-5`; other prefixes are not built yet."""
    if ":" in model:
        kind, name = model.split(":", 1)
    else:
        kind, name = "claude", model
    if kind not in ADAPTERS:
        raise SystemExit(f"no adapter for host {kind!r}; see the module docstring of evals/ppeval/agent.py")
    return ADAPTERS[kind](name, **kw)


def move_transcript(session_id, dest_dir):
    """Move Claude Code's saved transcript of this session into the results (keeps ~/.claude tidy)."""
    if not session_id:
        return None
    root = pathlib.Path.home() / ".claude" / "projects"
    for path in root.glob(f"*/{session_id}.jsonl"):
        dest = pathlib.Path(dest_dir) / f"transcript-{session_id}.jsonl"
        try:
            dest.write_bytes(path.read_bytes())
            return dest
        except OSError:
            return None
    return None


def cleanup_project_dir(sandbox):
    """Remove the per-sandbox Claude Code project folder (transcripts already copied)."""
    root = pathlib.Path.home() / ".claude" / "projects"
    key = "".join(ch if ch.isalnum() else "-" for ch in str(pathlib.Path(sandbox).resolve()))
    target = root / key
    if target.is_dir() and target.parent == root and "pacepal-evals" in key:
        for p in sorted(target.rglob("*"), reverse=True):
            if p.is_file() or p.is_symlink():
                p.unlink()
            elif p.is_dir():
                p.rmdir()
        target.rmdir()
        return True
    return False
