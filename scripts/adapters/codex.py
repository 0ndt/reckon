"""Measure OpenAI Codex CLI sessions from their local rollout files.

Codex CLI writes one JSONL file per session under
$CODEX_HOME/sessions/YYYY/MM/DD/rollout-<local time>-<session id>.jsonl
(CODEX_HOME defaults to ~/.codex). Every line has `timestamp` (ISO, UTC),
`type` and `payload`. This adapter only reads those files and never copies
text anywhere.

Mapping onto the common definitions (adapters/common.py):
  human prompt  an `event_msg` item_completed whose item is a UserMessage
                (what the person typed), timed at the turn's `task_started`.
                The records Codex writes between `task_started` and that
                UserMessage (injected instructions, turn context) belong to
                the prompt, not to agent work, and are skipped
  agent event   a record the agent produced (model output, tool calls and
                results, token usage, task_complete); settings and
                world-state records are not agent events
  round         one model response that called at least one tool (a
                `response_item` of type custom_tool_call, function_call or
                local_shell_call). A response ends at its token_usage_record,
                so parallel calls in one response are one round. In "code
                mode" (0.17x) the model has a single `exec` tool and one call
                may run several commands; those are not separate rounds.
  wait          a CommandExecution item that ran longer than WAIT_THRESHOLD_S
  model         turn_context.model; provider session_meta.model_provider
  tokens        token_usage_record.usage.total_tokens per model response
                (no dollar cost in the log)

Only threads the person started are listed (session_meta.thread_source
"user" or absent); subagent threads show in the parent as time it waited.
A rollout whose prompts cannot be recognised raises RuntimeError instead of
being measured wrong.

Tested against Codex CLI 0.172.0 (single and multi-turn `codex exec`).
"""

import glob
import json
import os
import re
from datetime import datetime

from .common import WAIT_THRESHOLD_S, Trace, compute, replay_folder
from .common import requests as common_requests

NAME = "codex"
SHORT_ID = 23     # ids are UUIDv7: the first 8 characters are only a timestamp
TOOL_CALLS = {"custom_tool_call", "function_call", "local_shell_call"}


def root():
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def _ts(value):
    if not value:
        return None
    value = value.replace("Z", "+00:00")
    # Python 3.9 only accepts 3 or 6 fraction digits: pad or cut to 6.
    m = re.match(r"^(.*T\d\d:\d\d:\d\d)\.(\d+)(.*)$", value)
    if m:
        value = f"{m.group(1)}.{(m.group(2) + '000000')[:6]}{m.group(3)}"
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _meta(path):
    """The session_meta payload (first records only), or {}."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for n, line in enumerate(fh):
                if n > 20:
                    break
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("type") == "session_meta":
                    return rec.get("payload") or {}
    except OSError:
        pass
    return {}


def _inside(directory, project):
    real, base = os.path.realpath(directory), os.path.realpath(project)
    try:
        return os.path.commonpath([real, base]) == base
    except ValueError:
        return False


def _user_thread(meta):
    """False for threads another thread started (subagents, reviews)."""
    source = meta.get("thread_source")
    if source not in (None, "user"):
        return False
    return "subagent" not in json.dumps(meta.get("source") or "")


def list_sessions(project_filter=None):
    """Rollout files of the person's own threads, newest first; only sessions
    started inside the project when a filter is given."""
    paths = glob.glob(os.path.join(root(), "sessions", "*", "*", "*", "rollout-*.jsonl"))
    paths.sort(key=os.path.getmtime, reverse=True)
    keep = []
    for p in paths:
        meta = _meta(p)
        if not _user_thread(meta):
            continue
        cwd = meta.get("cwd")
        if replay_folder(cwd) and not replay_folder(project_filter):
            continue    # replay.py's own guessing call
        if not project_filter or (cwd and _inside(cwd, project_filter)):
            keep.append(p)
    return keep


def session_name(path):
    meta = _meta(path)
    if meta.get("id"):
        return meta["id"]
    base = os.path.splitext(os.path.basename(path))[0]
    return "-".join(base.split("-")[-5:])


def _text(content):
    parts = []
    for c in content if isinstance(content, list) else []:
        if isinstance(c, dict) and isinstance(c.get("text"), str):
            parts.append(c["text"])
    return "\n".join(parts).strip()


def _agent_record(kind, p):
    """True for records the agent produced while working. Settings, world
    state and the instructions Codex injects around each prompt are not."""
    if kind == "response_item":
        return p.get("role") not in ("user", "developer", "system") and p.get("type") != "additional_tools"
    if kind == "token_usage_record":
        return True
    if kind == "event_msg":
        return p.get("type") not in ("thread_settings_applied", "task_started")
    return False


def _model_output(kind, p):
    return kind == "token_usage_record" or (kind == "response_item" and (
        p.get("type") in TOOL_CALLS or p.get("type") == "reasoning" or p.get("role") == "assistant"))


def load(path):
    trace = Trace(session_name(path), NAME)
    model = None
    turn_start = None        # task_started seen, its UserMessage not yet
    tool_at = None           # first tool call of the response in progress
    user_items = 0           # role=user response items (to spot a format change)
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            ts = _ts(rec.get("timestamp"))
            if ts is None:
                continue
            kind, p = rec.get("type"), rec.get("payload") or {}
            if kind == "session_meta":
                trace.cwd = p.get("cwd") or trace.cwd
                trace.provider = p.get("model_provider") or trace.provider
                git = p.get("git") or {}
                trace.branch = git.get("branch") if isinstance(git, dict) else None
                continue
            if kind == "turn_context":
                model = p.get("model") or model
                trace.cwd = p.get("cwd") or trace.cwd
                continue
            item = p.get("item") or {}
            if kind == "event_msg" and p.get("type") == "task_started":
                turn_start = ts
                continue
            if kind == "event_msg" and p.get("type") == "item_completed" and item.get("type") == "UserMessage":
                at = turn_start if turn_start is not None else ((p.get("started_at_ms") or 0) / 1000.0 or ts)
                trace.events.append((at, "human"))
                trace.prompts.append((at, _text(item.get("content"))))
                turn_start = None
                continue
            if kind == "response_item" and p.get("role") == "user":
                user_items += 1
            if not _agent_record(kind, p):
                continue     # set-up written around the prompt, not agent work
            if turn_start is not None:
                if not _model_output(kind, p):
                    continue
                turn_start = None    # a turn with no typed prompt (e.g. auto-continue): agent work all the same
            trace.events.append((ts, "agent"))
            if kind == "response_item" and p.get("type") in TOOL_CALLS:
                if tool_at is None:
                    tool_at = ts
            elif kind == "token_usage_record":
                usage = p.get("usage") or {}
                trace.usage.append((ts, int(usage.get("total_tokens") or 0), None))
                trace.models.append((ts, model))
                if tool_at is not None:
                    trace.rounds.append(tool_at)
                    tool_at = None
            elif kind == "event_msg" and p.get("type") == "item_completed" and \
                    item.get("type") in ("CommandExecution", "FileChange"):
                end = (p.get("completed_at_ms") or 0) / 1000.0
                dur = item.get("duration") or {}
                secs = (dur.get("secs") or 0) + (dur.get("nanos") or 0) / 1e9 if isinstance(dur, dict) else 0
                if item.get("type") == "CommandExecution" and end and secs > WAIT_THRESHOLD_S:
                    trace.waits.append((end - secs, end))
    if tool_at is not None:
        trace.rounds.append(tool_at)       # log ended before the usage record
    if user_items and not trace.prompts:
        raise RuntimeError(f"{path}: Codex rollout format not recognised (user messages but no UserMessage "
                           "items); this Codex version is not supported yet")
    return trace


def measure(path, since=None, turns=0):
    return compute(load(path), since=since, turns=turns)


def requests(path):
    return common_requests(load(path))
