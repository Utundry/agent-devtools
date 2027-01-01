"""Task timing and optional policy classification of inherited project links."""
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


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("ambiguous configuration")
    return result


def _delta(root):
    try:
        from ..work.state import load_task_state
        digest = snapshot(root)
        if not digest:
            return None
        before = subprocess.run(["git","show","HEAD:agent-tools.json"], cwd=root,
                                capture_output=True, timeout=3, check=True).stdout
        old = json.loads(before, object_pairs_hook=_unique)
        new = json.loads((root / "agent-tools.json").read_bytes(), object_pairs_hook=_unique)
        if not isinstance(old,dict) or not isinstance(new,dict) or digest != snapshot(root):
            return None
        changes = {key for key in old.keys() | new.keys() if key not in old or key not in new
                   or json.dumps(old[key],sort_keys=True) != json.dumps(new[key],sort_keys=True)}
        state = load_task_state(root) or {}
        baseline = state.get("initialConfigDigest") if state.get("status") == "active" else None
        timing = "unknown" if not baseline else "unchanged-since-begin" if baseline == digest else "changed-since-begin"
        sections = sorted(changes & KNOWN) + (["other"] if changes - KNOWN else [])
        return dict(timing=timing, sections=sections, policy="global")
    except (OSError, RuntimeError, ValueError, RecursionError, subprocess.SubprocessError):
        return None


def scoped_plan(root, policy, profile, changed):
    plan = policy.plan(profile, changed)
    if (profile != "affected" or not (policy.related_projects_impact or policy.navigation_only)
            or plan.source_classification.get("agent-tools.json") != ("global",)):
        return plan
    info = _delta(root)
    if not info or info["timing"] != "unchanged-since-begin" or info["sections"] != ["relatedProjects"]:
        return plan
    from ..projects import config
    try:
        if not config(root)[0]:
            return plan
    except (OSError, ValueError, RecursionError):
        return plan
    scoped = policy.plan(profile, changed, inherited_links=True)
    if policy.navigation_only:
        # Never turn the only global trigger into a zero-suite PASS.
        if not scoped.selected:
            return plan
    else:
        links_only = policy.plan(profile, ["agent-tools.json"], inherited_links=True)
        if not any(item.get("hit") for item in links_only.selected):
            return plan
    scoped.inherited_links = True
    return scoped


def default_comparison(args):
    return (args.base in (None, "", "HEAD") and not args.config
            and (not args.changed or hasattr(args, "parent_cue_review")))


def explain(root, plan, args):
    scoped = getattr(plan, "inherited_links", False)
    if not default_comparison(args) or (not scoped and (not plan.fallback_full or
            "global" not in (plan.source_classification or {}).get("agent-tools.json", ()))):
        return None
    info = _delta(root)
    if info and scoped:
        info["policy"] = "relatedProjectsImpact"
    elif info and info["sections"] == ["relatedProjects"] and info["timing"] == "unchanged-since-begin":
        info["advice"] = "Review relatedProjectsImpact with the user if links only serve navigation."
    return info


def render(info):
    if info.get("advice"):
        print("  " + info["advice"])
    print("  agent-tools.json · " + info["timing"] + " · HEAD delta: " +
          (", ".join(info["sections"]) or "no field changes") + (" · global policy retained" if info["policy"] == "global" else " · relatedProjectsImpact"))
