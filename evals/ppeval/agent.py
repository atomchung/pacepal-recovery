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
  The claude process itself keeps the developer's HOME: with another HOME it is not logged in
  (2.1.337). Read, Write and Edit take any path the model names; the sandbox points at no file
  outside it, and evals/README.md states this boundary.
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
import shutil
import subprocess
import tempfile
import threading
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
            result["usage_limit"] = (str(env.get("api_error_status")) == "429"
                                     or "limit" in str(env.get("api_error") or ""))
        return result


_CODEX_LOCK = threading.Lock()
_CODEX_TRANSCRIPTS = {}


def _codex_env(env_file):
    """Environment for `codex exec`: CODEX_HOME keeps auth while HOME, PATH and PacePal variables
    come from the sandbox's host/env.sh."""
    env = _clean_env(None)
    env["CODEX_HOME"] = str(pathlib.Path(os.environ.get("CODEX_HOME") or (pathlib.Path.home() / ".codex")).expanduser())
    if not env_file:
        return env
    base_path = env.get("PATH", "")
    for line in pathlib.Path(env_file).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("unset "):
            for key in shlex.split(line[6:]):
                env.pop(key, None)
        elif line.startswith("export "):
            rest = line[7:]
            key, sep, raw_val = rest.partition("=")
            if not sep:
                continue
            if key == "PATH" and ('"$PATH"' in raw_val or "$PATH" in raw_val):
                prefix_raw = raw_val.replace(':"$PATH"', "").replace(":$PATH", "")
                parts = shlex.split(prefix_raw)
                env["PATH"] = f"{parts[0]}:{base_path}" if parts else base_path
            else:
                parts = shlex.split(raw_val)
                env[key] = parts[0] if parts else ""
    return env


def _parse_codex_jsonl(stdout):
    """Parse `codex exec --json` JSONL events into (thread_id, reply, commands, completed, errors)."""
    thread_id, reply, commands, completed, errs = None, None, [], False, []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        etype = ev.get("type")
        if etype == "thread.started" and isinstance(ev.get("thread_id"), str):
            thread_id = ev["thread_id"]
        elif etype == "item.completed":
            item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
            itype = item.get("type")
            if itype == "agent_message" and isinstance(item.get("text"), str):
                reply = item["text"]
            elif itype == "command_execution":
                commands.append({
                    "id": item.get("id") or f"cmd_{len(commands)}",
                    "command": item.get("command") or "",
                    "output": item.get("aggregated_output") or item.get("output") or "",
                })
            elif itype == "error":
                errs.append(str(item.get("message") or item))
        elif etype == "turn.completed":
            completed = True
        elif etype == "turn.failed":
            err = ev.get("error")
            errs.append(err.get("message") if isinstance(err, dict) else str(err or "turn.failed"))
        elif etype == "error":
            errs.append(str(ev.get("message") or ev))
    return thread_id, reply, commands, completed, errs


class CodexAdapter:
    kind = "codex"

    def __init__(self, model, max_turns=80, timeout=1800, binary="codex"):
        self.model = model
        self.max_turns = max_turns
        self.timeout = timeout
        self.binary = shutil.which(binary) or binary

    def command(self, *, cwd, session_id=None, schema_path=None, tools=TOOLS):
        if session_id:
            cmd = [self.binary, "exec", "resume", session_id, "--model", self.model,
                   "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--json"]
        else:
            cmd = [self.binary, "exec", "--model", self.model,
                   "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--json", "-C", str(cwd)]
        if tools:
            cmd.append("--dangerously-bypass-approvals-and-sandbox")
        else:
            cmd += ["--sandbox", "read-only", "--ephemeral"]
        if schema_path is not None:
            cmd += ["--output-schema", str(schema_path)]
        cmd.append("-")
        return cmd

    def run_turn(self, prompt, *, cwd, env_file, system, session_id=None, out_prefix=None,
                 json_schema=None, tools=TOOLS):
        schema_path, tmp_schema = None, None
        if json_schema is not None:
            if out_prefix:
                schema_path = pathlib.Path(str(out_prefix) + ".schema.json")
                schema_path.write_text(json.dumps(json_schema), encoding="utf-8")
            else:
                fd, name = tempfile.mkstemp(prefix="pacepal-codex-schema-", suffix=".json")
                os.close(fd)
                schema_path = tmp_schema = pathlib.Path(name)
                schema_path.write_text(json.dumps(json_schema), encoding="utf-8")
        full_prompt = f"{system}\n\n{prompt}" if (system and not session_id) else prompt
        cmd = self.command(cwd=cwd, session_id=session_id, schema_path=schema_path, tools=tools)
        started = time.time()
        try:
            proc = subprocess.run(cmd, cwd=str(cwd), env=_codex_env(env_file), input=full_prompt,
                                  capture_output=True, text=True, timeout=self.timeout)
            stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
        except subprocess.TimeoutExpired as err:
            stdout = err.stdout.decode() if isinstance(err.stdout, bytes) else (err.stdout or "")
            stderr = (err.stderr.decode() if isinstance(err.stderr, bytes) else (err.stderr or "")) + "\nTIMEOUT"
            code = -9
        finally:
            if tmp_schema is not None:
                tmp_schema.unlink(missing_ok=True)
        wall = time.time() - started
        if out_prefix:
            pathlib.Path(str(out_prefix) + ".envelope.json").write_text(stdout or "", encoding="utf-8")
            if stderr:
                pathlib.Path(str(out_prefix) + ".stderr.txt").write_text(stderr, encoding="utf-8")
        thread_id, reply, commands, completed, errs = _parse_codex_jsonl(stdout)
        sid = thread_id or session_id
        if sid and tools:
            rows = [{"message": {"role": "user", "content": prompt}}]
            for c in commands:
                rows.append({"message": {"role": "assistant", "content": [
                    {"type": "tool_use", "name": "Bash", "id": c["id"], "input": {"command": c["command"]}}]}})
                rows.append({"message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": c["id"], "content": c["output"]}]}})
            if reply is not None:
                rows.append({"message": {"role": "assistant", "content": [{"type": "text", "text": reply}]}})
            with _CODEX_LOCK:
                _CODEX_TRANSCRIPTS.setdefault(sid, []).extend(rows)
        structured = None
        if json_schema is not None and isinstance(reply, str):
            try:
                structured = json.loads(reply)
            except ValueError:
                errs.append("structured output is not valid JSON")
        result = TurnResult(
            exit_code=code, wall_seconds=round(wall, 1),
            is_error=bool(errs) or code != 0 or not completed,
            subtype="success" if (completed and not errs and code == 0 and reply is not None) else "error",
            reply=reply, structured=structured, session_id=sid,
            cost_usd=0.0, num_turns=len(commands) + 1, duration_ms=int(wall * 1000),
            permission_denials=[], errors=errs, terminal_reason="completed" if completed else "failed",
            stderr_tail=(stderr or "")[-600:],
        )
        if completed and not errs and code == 0 and reply is not None:
            result["status"] = "ok"
        else:
            result["status"] = "absent"
            detail = "; ".join(errs) if errs else (stderr or "").strip()[-200:]
            result["absent_reason"] = f"codex {result['terminal_reason']}" + (f": {detail}" if detail else "") + (
                f"; exit={code}" if code else "")
            low = (detail + " " + (stderr or "")).lower()
            result["usage_limit"] = "429" in low or "rate limit" in low or "usage limit" in low or "quota" in low
        return result


ADAPTERS = {"claude": ClaudeAdapter, "codex": CodexAdapter}


def adapter_for(model, **kw):
    """`claude-sonnet-5-5` or `claude:claude-sonnet-5-5`; other prefixes are not built yet."""
    if ":" in model:
        kind, name = model.split(":", 1)
    else:
        kind, name = "claude", model
    if kind not in ADAPTERS:
        raise SystemExit(f"no adapter for host {kind!r}; see the module docstring of evals/ppeval/agent.py")
    return ADAPTERS[kind](name, **kw)


def projects_root():
    """Where Claude Code saves session transcripts (under the developer's HOME, see above)."""
    return pathlib.Path.home() / ".claude" / "projects"


def transcript_rows(session_id):
    """The rows of one session's transcript as saved so far (before move_transcript), or []."""
    if not session_id:
        return []
    with _CODEX_LOCK:
        if session_id in _CODEX_TRANSCRIPTS:
            return list(_CODEX_TRANSCRIPTS[session_id])
    root = projects_root()
    for folder in sorted(d for d in (root.iterdir() if root.is_dir() else ()) if d.is_dir()):
        path = folder / f"{session_id}.jsonl"
        if path.is_file():
            rows = []
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
            return rows
    return []


def move_transcript(session_id, dest_dir, name):
    """Move one session's transcript files into the results; returns the paths written.

    <session_id>.jsonl becomes <name>.jsonl, and a file under <session_id>/ (subagent transcripts,
    saved tool results) becomes <name>.<its path with dots>. Only files of this session move, whatever
    folder Claude Code filed them under, and each source is deleted only after its copy is written."""
    if not session_id:
        return []
    with _CODEX_LOCK:
        codex_rows = _CODEX_TRANSCRIPTS.pop(session_id, None)
    if codex_rows is not None:
        dest = pathlib.Path(dest_dir) / f"{name}.jsonl"
        dest.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in codex_rows), encoding="utf-8")
        return [dest]
    root, moved = projects_root(), []
    for folder in sorted(d for d in (root.iterdir() if root.is_dir() else ()) if d.is_dir()):
        main = folder / f"{session_id}.jsonl"
        sub = folder / session_id
        sources = ([(main, f"{name}.jsonl")] if main.is_file() else []) + (
            [(p, f"{name}." + ".".join(p.relative_to(sub).parts)) for p in sorted(sub.rglob("*")) if p.is_file()]
            if sub.is_dir() else [])
        for src, dest_name in sources:
            dest = pathlib.Path(dest_dir) / dest_name
            try:
                dest.write_bytes(src.read_bytes())
            except OSError:
                continue  # keep the source when the copy failed
            src.unlink()
            moved.append(dest)
    return moved
