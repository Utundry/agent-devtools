"""Advisory task timing and configuration scope. Never influences suite selection."""
import hashlib
import json
import subprocess

KNOWN = {"relatedProjects", "inference", "maiden", "sharedKnowledge", "languageProfile",
         "knowledgeSources", "work", "check", "runtimeUpdate", "ui", "projectId", "ignore", "version"}


def snapshot(root):
    path = root / "agent-tools.json"
    try:
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 2**20:
            return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        pass
    return None


def explain(root, plan, args):
    if (not plan.fallback_full or "global" not in (plan.source_classification or {}).get("agent-tools.json", ())
            or args.base not in (None, "", "HEAD") or args.config
            or (args.changed and not hasattr(args, "parent_cue_review"))):
        return None
    try:
        from ..work.state import load_task_state
        digest = snapshot(root)
        if not digest:
            return None
        before = subprocess.run(["git","show","HEAD:agent-tools.json"], cwd=root,
                                capture_output=True, timeout=3, check=True).stdout
        old = json.loads(before)
        new = json.loads((root / "agent-tools.json").read_bytes())
        if not isinstance(old,dict) or not isinstance(new,dict) or digest != snapshot(root):
            return None
        changes = {key for key in old.keys() | new.keys() if key not in old or key not in new
                   or json.dumps(old[key],sort_keys=True) != json.dumps(new[key],sort_keys=True)}
        baseline = (load_task_state(root) or {}).get("initialConfigDigest")
        timing = "unknown" if not baseline else "unchanged-since-begin" if baseline == digest else "changed-since-begin"
        sections = sorted(changes & KNOWN) + (["other"] if changes - KNOWN else [])
        return dict(timing=timing, sections=sections, policy="global")
    except (OSError, RuntimeError, ValueError, RecursionError, subprocess.SubprocessError):
        return None


def render(info):
    print("  agent-tools.json · " + info["timing"] + " · HEAD delta: " +
          (", ".join(info["sections"]) or "no field changes") + " · global policy retained")
