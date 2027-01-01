"""Non-blocking runtime questions. Acknowledgements never execute maintenance."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from .. import projects, self_update
from . import global_launcher as launcher

ANSWERS = ("accepted", "declined", "later", "never")


def _version(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}", value):
        return tuple(map(int, value.split(".")))
    return ()


def _read(path):
    if path.is_symlink() or path.parent.resolve() != path.parent:
        raise ValueError("linked maintenance file")
    if not path.exists():
        return {}
    if not path.is_file() or path.stat().st_size > 1048576:
        raise ValueError("invalid maintenance file")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("invalid maintenance state")
    return value


def _write(path, value):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        new = Path(tmp) / "state"
        new.write_text(json.dumps(value), encoding="utf-8")
        new.chmod(0o600)
        new.replace(path)


def _managed(root, state):
    from .user_runtime import _local_copy
    return (str(root.resolve()) in state["roots"] or _local_copy(root)
            or (root.resolve() == Path(__file__).resolve().parents[2] and (root/"agent.py").is_file()))


def shared_freshness(root, *, offline=False):
    """The dispatcher disables self-update. Only check the pinned release, never install."""
    if os.name != "posix":
        return None
    home = projects.home()
    try:
        if root.resolve() in home.parents or home == root.resolve():
            return None
        state = launcher._state(home)
        if not state["current"] or not _managed(root, state):
            return None
        policy = self_update.load_runtime_update_policy(root)
        if policy["mode"] == "off":
            return {}
        path = home / "runtime-release-v1.json"
        cache = _read(path)
        age = time.time() - float(cache.get("checked", 0))
        running = Path(__file__).resolve().parents[2]
        dispatched = running.parent == home / "installations"
        disabled = os.environ.get("AGENT_DEVTOOLS_DISABLE_RUNTIME_FRESHNESS") == "1"
        if not offline and (dispatched or not disabled) and not 0 <= age < policy["checkIntervalHours"] * 3600:
            try:
                target = self_update.self_update(root, check_only=True, timeout=2)["targetVersion"]
                if _version(target):
                    cache["targetVersion"] = target
            except (OSError, self_update.SelfUpdateError):
                pass
            cache["checked"] = time.time()
            try:
                _write(path, cache)
            except OSError:
                pass
        return {"targetVersion": cache.get("targetVersion")}
    except (ValueError, TypeError, RecursionError, OSError):
        return {}


def _key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:20]


def _take(directory, root, *, offer=None, ticket=None, answer=None):
    import fcntl
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = directory / "runtime-decisions-v1.json"
    if directory.resolve() != directory:
        raise ValueError("linked decision directory")
    fd = os.open(directory / "runtime-decisions.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        state = _read(file)
        project = _key(str(root.resolve()))
        now = time.time()
        if ticket:
            pending = state.get("ticket-" + ticket)
            if not isinstance(pending, dict) or pending.get("project") != project:
                raise ValueError("unknown decision for this project")
            for key in pending["keys"]:
                if state.get(key, {}).get("id") != ticket:
                    raise ValueError("decision superseded")
            for key in pending["keys"]:
                state[key].update(response=answer, until=now+86400 if answer == "later" else 0)
            if answer == "never":
                state["mute-" + project] = True
                if "global" in pending["keys"]:
                    state.pop("global", None)
            del state["ticket-" + ticket]
            _write(file, state)
            return
        if state.get("mute-" + project):
            return None
        actions, keys = [], []
        for action in offer["actions"]:
            shared = action == "update-global"
            key = "global" if shared else project + "-" + action
            stamp = _key([offer["globalVersion"], offer["targetVersion"]] if shared else
                         [offer["globalVersion"], offer["targetVersion"], offer["wrapper"], offer["mode"]])
            prev = state.get(key, {})
            if prev.get("stamp") == stamp and (not prev.get("until") or prev["until"] > now):
                continue
            keys.append(key)
            actions.append(action)
            state[key] = dict(stamp=stamp, response="asked")
        if not actions:
            return None
        ticket = _key([project, keys, time.time_ns()])
        for key in keys:
            state[key]["id"] = ticket
        for name in list(state):
            if name.startswith("ticket-") and any(k in keys for k in state[name]["keys"]):
                del state[name]
        state["ticket-"+ticket] = dict(project=project, keys=keys)
        _write(file, state)
        return dict(offer, actions=actions, id=ticket)
    finally:
        os.close(fd)


def _store(root, **kwargs):
    home = projects.home()
    if home == root or root in home.parents or home in root.parents:
        raise ValueError("runtime home must be outside project")
    try:
        return _take(home, root, **kwargs)
    except OSError as exc:
        import errno
        if exc.errno not in (errno.EROFS, errno.EPERM, errno.EACCES):
            raise
        from .workspace import default_work_root
        return _take(default_work_root(root), root, **kwargs)


def respond(root, ticket, answer):
    if os.name != "posix" or not ticket or answer not in ANSWERS:
        raise ValueError("expected runtime answer --id ID --response accepted|declined|later|never")
    _store(root.resolve(), ticket=ticket, answer=answer)


def decision(root, target=None):
    if os.name != "posix":
        return None
    from .user_runtime import _local_copy, wrapper_mode
    try:
        root = root.resolve()
        home = projects.home()
        state = launcher._state(home)
        current = state["current"]
        if not current or not _managed(root, state):
            return None
        launcher._installed(home, current)
        version = current.split("-")[0]
        if not _version(version):
            return None
        if _version(target) <= _version(version):
            target = version
        attached = str(root) in state["roots"]
        pin = state["roots"].get(str(root))
        running = Path(__file__).resolve().parents[2]
        development = running == root or (root / "agent_devtools/cli.py").is_file()
        mode = "development" if development else "pinned" if pin else "global" if attached else "standalone"
        wrapper = wrapper_mode(root)
        actions = []
        if target != version:
            actions.append("update-global")
        if not development:
            if not attached and _local_copy(root):
                actions.append("attach-project")
            elif attached and wrapper == "local":
                actions.append("align-launcher")
            elif (attached and running == launcher._installed(home, pin or current) and _local_copy(root)
                  and wrapper in ("global", "missing") and not actions):
                actions.append("review-local-copy")
        if not actions:
            return None
        request = dict(type="runtime-maintenance", required=True, blocking=False, actions=actions,
                       mode=mode, wrapper=wrapper, globalVersion=version, targetVersion=target,
                       attached=len(state["roots"]), following=sum(v is None for v in state["roots"].values()))
        result = _store(root, offer=request)
        if result:
            result["instruction"] = instruction(result)
        return result
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
        return None


def instruction(item):
    actions = item["actions"]
    questions = []
    if "update-global" in actions:
        questions.append(f"update global ADT {item['globalVersion']} -> {item['targetVersion']} "
                         f"({item['following']} of {item['attached']} projects follow updates)")
    if "attach-project" in actions:
        questions.append(f"switch this project to global ADT (currently {item['globalVersion']}, runtime attach)")
    if "align-launcher" in actions:
        questions.append("switch local ./adt to the shared dispatcher with runtime align, preserving pins")
    if "review-local-copy" in actions:
        questions.append("whether to remove devtools/agent after verifying global launch and checking local dependencies (disables standalone use)")
    return ("ASK USER NOW in their language: " + " and/or ".join(questions)
            + "? Offer actions separately, later, decline or never here. Continue independent work. "
              "Never apply without explicit consent. Record reply: runtime answer --id "
            + item["id"] + " --response accepted|declined|later|never")
