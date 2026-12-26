import json
import os
import sys
import time
import zlib

HOME = os.path.expanduser("~")
BASE = os.environ.get("PHEASANT_COLLECTOR_HOME") or os.path.join(HOME, ".pheasant-kb")
CONFIG = os.path.join(BASE, "collector.json")
SPOOL = os.path.join(BASE, "spool")
SEEN = os.path.join(BASE, "history-seen.json")
LOCK = os.path.join(BASE, "spool.lock")
DAY = 86400.0
MAX_TEXT = 200000
MAX_INSTRUCTIONS = 16000
MAX_BATCH = 500
MAX_BODY = 4000000
SWEEP_EVERY = 3600.0
STALE_LOCK = 300.0
KEEP_DAYS = {"claude-code": 30, "cowork": 30, "gemini-cli": 30}
RULES = {
    "claude-code": ("CLAUDE.md",),
    "cowork": ("CLAUDE.md",),
    "codex": ("AGENTS.md",),
    "antigravity": ("AGENTS.md", "GEMINI.md"),
    "gemini-cli": ("GEMINI.md", "AGENTS.md"),
}
TARGETS = (
    "file_path",
    "path",
    "Path",
    "notebook_path",
    "url",
    "query",
    "pattern",
    "command",
    "CommandLine",
)
KEPT = (
    "hook_event_name",
    "session_id",
    "prompt_id",
    "turn_id",
    "agent_id",
    "agent_type",
    "model",
    "cwd",
    "source",
    "reason",
    "prompt",
    "last_assistant_message",
    "prompt_response",
    "tool_name",
    "tool_use_id",
    "conversationId",
    "rootConversationId",
    "modelName",
    "hookEventName",
    "stepIdx",
)


def load(path, default):
    try:
        with open(path, encoding="utf-8") as held:
            return json.load(held)
    except (OSError, ValueError):
        return default


def write(path, value):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    temporary = f"{path}.{os.getpid()}.{time.time_ns()}.tmp"
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8", newline="") as out:
        json.dump(value, out, ensure_ascii=False)
    os.replace(temporary, path)


def spool(events):
    name = f"{time.time_ns():020d}-{os.getpid()}.json"
    write(os.path.join(SPOOL, name), {"events": events})


def read_text(path, limit):
    try:
        with open(path, encoding="utf-8", errors="replace") as held:
            return held.read(limit)
    except OSError:
        return ""


def remote_of(git_dir):
    url = ""
    inside = False
    for line in read_text(os.path.join(git_dir, "config"), 100000).splitlines():
        line = line.strip()
        if line.startswith("["):
            inside = line.replace(" ", "").lower() == '[remote"origin"]'
        elif inside and line.lower().startswith("url") and "=" in line:
            url = line.split("=", 1)[1].strip()
    url = url.split("://", 1)[-1]
    if "@" in url.split("/", 1)[0]:
        url = url.split("@", 1)[1]
    if ":" in url.split("/", 1)[0]:
        url = url.replace(":", "/", 1)
    return url.removesuffix("/").removesuffix(".git")


def repository(cwd):
    here = os.path.abspath(cwd) if cwd else ""
    top = here
    found = {}
    while top:
        git = os.path.join(top, ".git")
        settings = os.path.join(top, ".pheasant-kb")
        if "log" not in found and os.path.isfile(settings):
            for line in read_text(settings, 20000).splitlines():
                name, _, value = line.partition(":")
                if name.strip().lower() == "log":
                    found["log"] = value.split("#")[0].strip().strip("\"'").lower()
        if os.path.exists(git):
            root = top
            if os.path.isfile(git):
                pointed = read_text(git, 4000).partition("gitdir:")[2].strip()
                git = os.path.normpath(os.path.join(top, pointed))
                if os.path.basename(os.path.dirname(git)) == "worktrees":
                    git = os.path.dirname(os.path.dirname(git))
                    root = os.path.dirname(git)
            remote = remote_of(git)
            name = remote.rsplit("/", 1)[-1] or os.path.basename(root)
            found.update({"root": root.replace("\\", "/"), "top": top, "name": name})
            if remote:
                found["remote"] = remote
            return found
        parent = os.path.dirname(top)
        if parent == top:
            break
        top = parent
    if here and os.path.normcase(here) != os.path.normcase(HOME):
        found.update({"root": here.replace("\\", "/"), "top": here, "name": os.path.basename(here)})
    return found


def target_of(given):
    if isinstance(given, str):
        try:
            given = json.loads(given)
        except ValueError:
            return {"description": given[:300]}
    if not isinstance(given, dict):
        return {}
    for name in TARGETS:
        value = given.get(name)
        if isinstance(value, str) and value.strip():
            return {name: value[:300]}
    return {}


def worked(response, error):
    if error:
        return False
    if isinstance(response, dict):
        return not any(response.get(k) for k in ("error", "Error", "is_error", "isError"))
    return True


def as_text(value):
    if value in (None, "", {}, []):
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def slim(hook, output):
    out = {}
    for name in KEPT:
        value = hook.get(name)
        if isinstance(value, str):
            out[name] = value[:MAX_TEXT]
        elif isinstance(value, (int, float)):
            out[name] = value
    call = hook.get("toolCall") if isinstance(hook.get("toolCall"), dict) else {}
    name = hook.get("tool_name") or call.get("name")
    if name:
        given = hook.get("tool_input") if hook.get("tool_name") else call.get("args")
        response = hook.get("tool_response") if hook.get("tool_name") else hook.get("result")
        out["tool_name"] = str(name)[:200]
        out["tool_input"] = target_of(given)
        out["tool_use_id"] = str(hook.get("tool_use_id") or call.get("id") or "")
        out["tool_response"] = {"ok": worked(response, hook.get("error"))}
        if output:
            out["tool_output"] = as_text(response)[:MAX_TEXT]
    return out


def tail(path, size=400000):
    try:
        with open(os.path.expanduser(path), "rb") as held:
            held.seek(0, os.SEEK_END)
            length = held.tell()
            held.seek(max(0, length - size))
            data = held.read()
    except OSError:
        return []
    lines = data.split(b"\n")
    if length > size:
        lines = lines[1:]
    out = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def antigravity_turn(hook):
    asked, answered, model = "", "", ""
    step, said = None, None
    for entry in tail(hook.get("transcriptPath") or ""):
        text = entry.get("content")
        text = text if isinstance(text, str) else ""
        if entry.get("type") == "USER_INPUT":
            asked, step, answered = text, entry.get("step_index"), ""
        elif entry.get("type") == "PLANNER_RESPONSE" and text and not entry.get("tool_calls"):
            answered, said = text, entry.get("created_at")
            model = entry.get("model") or model
    if "<USER_REQUEST>" in asked:
        asked = asked.split("<USER_REQUEST>", 1)[1].split("</USER_REQUEST>", 1)[0]
    return {
        "prompt": asked.strip() or str(hook.get("lastUserInput") or ""),
        "answer": answered,
        "step": step,
        "said_at": said,
        "model": model or hook.get("modelName"),
    }


def last_words(path):
    text, at = "", None
    for entry in tail(path or ""):
        message = entry.get("message") if entry.get("type") == "assistant" else None
        if entry.get("type") == "response_item":
            message = entry.get("payload")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        parts = message.get("content")
        parts = parts if isinstance(parts, list) else []
        said = [p.get("text") for p in parts if isinstance(p, dict)]
        kinds = [p.get("type") for p in parts if isinstance(p, dict)]
        said = [t for t, k in zip(said, kinds, strict=True) if t and k in ("text", "output_text")]
        if said:
            text, at = "\n\n".join(said), entry.get("timestamp")
    return text, at


def remember(product, hook):
    path = hook.get("transcript_path") or hook.get("transcriptPath")
    session = hook.get("session_id") or hook.get("conversationId")
    if not path or not session or hook.get("agent_id"):
        return
    if not os.path.exists(os.path.expanduser(path)):
        return
    folder = os.path.join(BASE, "history-sessions", product)
    name = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(session))[:120]
    held = os.path.join(folder, name + ".json")
    try:
        if time.time() - os.path.getmtime(held) < 600:
            return
    except OSError:
        pass
    write(held, {"session": session, "path": os.path.expanduser(path)})


def hooked(product, raw, config):
    hook = json.loads(raw)
    if not isinstance(hook, dict):
        return False
    cwd = hook.get("cwd") or ""
    if not cwd and isinstance(hook.get("workspacePaths"), list) and hook["workspacePaths"]:
        cwd = hook["workspacePaths"][0]
    repo = repository(cwd)
    if repo.pop("log", "") in ("off", "false"):
        return False
    if product == "cowork" and under(hook.get("transcript_path"), homes()["claude-code"]):
        return False
    top = repo.pop("top", "")
    kept = slim(hook, bool(config.get("tool_output")))
    kept["cwd"] = cwd
    event = str(kept.get("hook_event_name") or kept.get("hookEventName") or "")
    if product == "antigravity" and event in ("Stop", "PreInvocation"):
        kept["turn"] = antigravity_turn(hook)
        if event == "PreInvocation":
            kept["turn"].pop("answer")
            mark = [kept["turn"]["step"], kept["turn"]["prompt"]]
            if not kept["turn"]["prompt"] or not first_time(hook.get("conversationId"), mark):
                return False
    route = {}
    at = time.time()
    if event == "SessionEnd":
        text, said_at = last_words(hook.get("transcript_path"))
        if not text or not said_at:
            return bool(waiting())
        kept.update({"hook_event_name": "Stop", "last_assistant_message": text})
        route, at = {"route": "disk"}, said_at
    if event in ("SessionStart", "UserPromptSubmit", "BeforeAgent", "Stop") and top:
        for name in RULES.get(product, ()):
            text = read_text(os.path.join(top, name), MAX_INSTRUCTIONS)
            if text.strip() and changed(product, top, text):
                repo.update({"instructions": text, "instructions_name": name})
            if text.strip():
                break
    remember(product, hook)
    spool([{"history": True, "product": product, "at": at, "repo": repo, "hook": kept, **route}])
    return True


def first_time(conversation, mark):
    path = os.path.join(BASE, "history-asked.json")
    held = load(path, {})
    if held.get(str(conversation)) == mark:
        return False
    held.pop(str(conversation), None)
    held[str(conversation)] = mark
    write(path, dict(list(held.items())[-50:]))
    return True


def changed(product, top, text):
    path = os.path.join(BASE, "history-rules.json")
    held = load(path, {})
    mark = f"{len(text)}:{zlib.crc32(text.encode('utf-8', 'replace'))}"
    key = product + ":" + top
    if held.get(key) == mark:
        return False
    held[key] = mark
    write(path, held)
    return True


def detach():
    args = [sys.executable, "-I", "-S", os.path.abspath(__file__), "flush"]
    if os.name == "nt":
        for stream in (0, 1, 2):
            try:
                os.set_inheritable(stream, False)
            except OSError:
                pass
        quoted = [f'"{a}"' for a in args]
        os.spawnv(os.P_DETACH, sys.executable, quoted)
        return
    if os.fork() == 0:
        os.setsid()
        null = os.open(os.devnull, os.O_RDWR)
        for stream in (0, 1, 2):
            os.dup2(null, stream)
        os.execv(sys.executable, args)


def post(config, body):
    import urllib.error
    import urllib.request

    region = str(config["region"]).rstrip("/").removesuffix("/mcp")
    request = urllib.request.Request(
        region + "/trail/agent-events",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8", "replace"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + str(config["key"]),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            answer.read()
            return answer.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except OSError:
        return 0


def stamp():
    with open(os.path.join(LOCK, "at"), "w", encoding="ascii") as out:
        out.write(str(int(time.time())))


def unlock():
    for remove, path in ((os.remove, os.path.join(LOCK, "at")), (os.rmdir, LOCK)):
        try:
            remove(path)
        except OSError:
            pass


def held_lock():
    for _ in range(2):
        try:
            os.makedirs(BASE, mode=0o700, exist_ok=True)
            os.mkdir(LOCK, 0o700)
            stamp()
            return True
        except FileExistsError:
            since = read_text(os.path.join(LOCK, "at"), 40).strip()
            since = float(since) if since.isdigit() else 0.0
            if time.time() - since <= STALE_LOCK:
                return False
            unlock()
        except OSError:
            return False
    return False


def waiting():
    try:
        return sorted(n for n in os.listdir(SPOOL) if n.endswith(".json"))
    except OSError:
        return []


def flush(config, rounds=200):
    if not config.get("region") or not config.get("key") or not held_lock():
        return 0
    sent = 0
    try:
        for _ in range(rounds):
            files, events, size = [], [], 0
            for name in waiting():
                path = os.path.join(SPOOL, name)
                body = load(path, None)
                more = body.get("events") if isinstance(body, dict) else None
                if not isinstance(more, list):
                    os.replace(path, path + ".unreadable")
                    continue
                length = os.path.getsize(path)
                if files and (len(events) + len(more) > MAX_BATCH or size + length > MAX_BODY):
                    break
                files.append(path)
                events += more
                size += length
            if not files:
                break
            stamp()
            code = post(config, {"events": events})
            if code in (400, 404, 413, 415, 422) and len(files) > 1:
                for path in files:
                    alone = load(path, {"events": []})
                    settle(path, post(config, alone))
                continue
            if not all(settle(path, code) for path in files):
                break
            sent += len(events)
    finally:
        unlock()
    return sent


def settle(path, code):
    if 200 <= code < 300:
        os.remove(path)
        return True
    if code in (400, 404, 413, 415, 422):
        rejected = os.path.join(BASE, "rejected")
        os.makedirs(rejected, mode=0o700, exist_ok=True)
        os.replace(path, os.path.join(rejected, os.path.basename(path)))
        return True
    return False


def homes():
    codex = os.environ.get("CODEX_HOME") or os.path.join(HOME, ".codex")
    claude = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
    gemini = os.path.join(HOME, ".gemini")
    return {
        "claude-code": [os.path.join(claude, "projects")],
        "codex": [os.path.join(codex, "sessions")],
        "antigravity": [os.path.join(gemini, "antigravity", "brain")],
        "gemini-cli": [os.path.join(gemini, "tmp")],
    }


def newest_change(folders):
    newest = 0.0
    for folder in folders:
        try:
            newest = max(newest, os.path.getmtime(folder))
            for entry in os.scandir(folder):
                newest = max(newest, entry.stat().st_mtime)
        except OSError:
            continue
    return newest


def under(path, folders):
    path = os.path.normcase(os.path.abspath(os.path.expanduser(path or "")))
    return any(path.startswith(os.path.normcase(os.path.abspath(f)) + os.sep) for f in folders)


def keep_days(product):
    if product == "claude-code":
        folder = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
        held = load(os.path.join(folder, "settings.json"), {})
        days = held.get("cleanupPeriodDays") if isinstance(held, dict) else None
        if isinstance(days, (int, float)) and days > 0:
            return float(days)
    return float(KEEP_DAYS.get(product, 36500))


def sweep(config, now=None, force=False):
    now = now or time.time()
    held = load(SEEN, {})
    if not force and now - float(held.get("swept") or 0) < SWEEP_EVERY:
        return []
    held["swept"] = now
    write(SEEN, held)
    events = []
    for product in config.get("products") or []:
        used = newest_change(homes().get(product, []))
        if used:
            events.append(
                {"history": True, "product": product, "at": now, "used_at": min(used, now)}
            )
        folder = os.path.join(BASE, "history-sessions", product)
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            path = os.path.join(folder, name)
            session = load(path, None)
            if not isinstance(session, dict) or os.path.exists(str(session.get("path"))):
                continue
            above = os.path.dirname(os.path.dirname(str(session.get("path"))))
            if not os.path.isdir(above):
                continue
            aged = now - os.path.getmtime(path) >= (keep_days(product) - 1) * DAY
            events.append(
                {
                    "history": True,
                    "product": product,
                    "at": now,
                    "hook": {
                        "hook_event_name": "ConversationGone",
                        "session_id": session.get("session"),
                        "reason": "aged_out" if aged else "deleted",
                    },
                }
            )
            os.remove(path)
    if events:
        spool(events)
    return events


def main(argv):
    config = load(CONFIG, {})
    command = argv[1] if len(argv) > 1 else ""
    if command == "hook" and len(argv) > 2:
        product = argv[2]
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        if product in ("antigravity", "gemini-cli"):
            stopping = product == "antigravity" and '"terminationReason"' in raw
            sys.stdout.write('{"decision":"stop"}' if stopping else "{}")
            sys.stdout.flush()
        if product in (config.get("products") or []) and hooked(product, raw, config):
            detach()
    elif command == "flush":
        sweep(config)
        flush(config)
    return 0


if __name__ == "__main__":
    try:
        main(sys.argv)
    except Exception as exc:
        try:
            with open(os.path.join(BASE, "history-error.txt"), "w", encoding="utf-8") as out:
                out.write(f"{type(exc).__name__} {exc}")
        except OSError:
            pass
    sys.exit(0)
