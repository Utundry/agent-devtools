"""One description of the existing routine. Optional operations are not extra phases."""


def normal_surface(profile, *, include_begin=False):
    commands = ["agent begin"] if include_begin else []
    if profile.profile_id == "research":
        commands.append("agent verify research")
    elif profile.verification_mode != "check":
        commands.append("agent verify run")
    commands.append("agent work complete")
    return {
        "mode": "canonical-surface", "profile": profile.profile_id, "commands": commands,
        "optionalActions": ["agent cognition"],
        "recoveryOnly": ["agent cognition checkpoint"],
        "automatic": ["routine no-gap alignment", "completion semantic checkpoint",
                      "eligible verification reuse or required checks"],
        "advancedPrimitives": ["agent task update", "agent work enter", "agent work finish",
                               "agent knowledge promote", "agent checkpoint create", "agent resume"],
        "rule": "Use begin, project-native work and work complete. Record cognition when meaningful. "
                "Run checkpoint separately only when a reported recovery gate requires it. "
                "Profile-specific verification and all approval gates still apply.",
    }
