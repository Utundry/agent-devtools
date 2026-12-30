"""Task-local retrieval comparison. Never infer use from reading or editing."""
from .context_units import parse_reference
from .projection_delta import fingerprint
from .short_refs import resolve


def activity(root, task_id):
    """Count distinct records per action from successful CLI receipts, without logging source text."""
    import json
    import re
    from ..core.workspace import default_work_root
    path = default_work_root(root) / "cli-overhead.jsonl"
    seen = {"expanded": set(), "implementationRead": set()}
    if not task_id or path.is_symlink() or not path.is_file():
        return {}
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            offset = max(0, size - 2 * 1024 * 1024)
            stream.seek(offset)
            data = stream.read(size - offset)
    except OSError:
        return {}
    partial = bool(offset)
    calls = failed = estimated = 0
    commands = {}
    delivered = repeated = instruction_tokens = 0
    revisions = set()
    for line in data.splitlines()[int(partial):]:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            partial = True
            continue
        if (not isinstance(row, dict) or row.get("taskId") != task_id
                or row.get("format") != "agent-devtools-cli-overhead"):
            continue
        calls += 1
        command = row.get("command", "")
        if not isinstance(command,str) or not re.fullmatch(r"[a-z][a-z-]{0,25}(?: [a-z][a-z-]{0,25})?", command):
            command = "other"
        bucket = commands.setdefault(command, dict(calls=0, estimatedTokens=0))
        bucket["calls"] += 1
        tokens = row.get("outputEstimatedTokens")
        if type(tokens) is int and tokens >= 0:
            estimated += tokens
            bucket["estimatedTokens"] += tokens
        else:
            partial = True
        if row.get("exitCode") != 0:
            failed += 1
            continue
        refs = row.get("instructionRevisions")
        if row.get("referenceKind") == "instruction" and isinstance(refs, list):
            if type(tokens) is int and tokens >= 0:
                instruction_tokens += tokens
            for ref in refs:
                if isinstance(ref, str) and ref.startswith("instruction:") and "@" in ref:
                    delivered += 1
                    repeated += int(ref in revisions)
                    revisions.add(ref)
        action, key = row.get("knowledgeAccess"), row.get("knowledgeKey")
        if isinstance(action, str) and action in seen and isinstance(key, str):
            seen[action].add(key)
    return {**{k: len(v) for k, v in seen.items()}, "activityPartial": partial,
            "cliBeforeCompletion": {"calls": calls, "byCommand": commands, "nonzeroExits": failed,
                                    "outputEstimatedTokens": estimated,
                                    "instructionDeliveries": delivered,
                                    "repeatInstructionDeliveries": repeated,
                                    "instructionOutputEstimatedTokens": instruction_tokens}}


def attest(root, values):
    if not values:
        return []
    from .knowledge_inventory import project_records
    records = {r["id"]: r for r in project_records(root)}
    used = {}
    for value in values:
        ref = resolve(root, value)
        kind, ids, digest = parse_reference(ref if ":" in ref else "knowledge:" + ref)
        if kind != "knowledge" or ids[0] not in records:
            raise ValueError(f"Unknown knowledge reference: {value}")
        record = records[ids[0]]
        revision = fingerprint(record)
        if digest and digest != revision:
            raise ValueError(f"Knowledge revision changed, review current source: {value}")
        used[ids[0]] = {"id": ids[0], "revision": revision, "subject": record["subject"]}
    return list(used.values())


def compare(saved, used, maintenance):
    result = {"status": "unavailable", "explicitlyUsed": len(used), "useInferred": False}
    delivery = saved.get("entryDelivery")
    baseline = saved.get("maintenanceBaseline")
    if not isinstance(delivery, dict) or not isinstance(baseline, dict):
        return result
    links = baseline["links"]
    delivered = {key for group in delivery.values() for key in group}
    gaps, unassessed, weak = [], [], []
    primary = set(delivery["knowledge"])
    for item in used:
        key = item["id"]
        if key not in links or links[key]["revision"] != item["revision"]:
            unassessed.append(key)
        elif key not in delivered:
            gaps.append(key)
        elif key not in primary:
            weak.append(key)
    affected = [row["knowledgeId"] for row in (maintenance or {}).get("candidates", [])
                if row["knowledgeId"] not in delivered]
    result.update(status="observed", delivered=len(delivered),
                  deliveryCounts={k: len(v) for k, v in delivery.items()},
                  gapOutcomes={k: saved.get("entryOutcomes", {}).get(k, "unknown") for k in gaps},
                  gapLexicalReasons={k: saved["entryLexicalReasons"][k] for k in gaps
                                     if k in saved.get("entryLexicalReasons", {})},
                  possibleGaps=gaps, usedOutsidePrimary=weak, unassessedUse=unassessed,
                  affectedOutsideDelivery=affected,
                  affectedStatus=(maintenance or {}).get("status", "unavailable"),
                  affectedOmitted=(maintenance or {}).get("omitted", 0),
                  inventoryOmitted=baseline.get("limitedRecords", 0))
    return result


def display(review):
    if not review:
        return
    reads = ""
    if review.get("expanded") or review.get("implementationRead"):
        reads = (f"{review['expanded']} expanded · {review['implementationRead']} implementation reads"
                 + (" (partial)" if review.get("activityPartial") else "") + " · ")
    if review["status"] != "observed":
        if reads or review["explicitlyUsed"]:
            print("  Retrieval · " + reads + "comparison unavailable · no initial delivery or inventory snapshot")
        return
    if reads or review["explicitlyUsed"] or review["affectedOutsideDelivery"]:
        print(f"  Retrieval · {review['delivered']} delivered · {reads}{review['explicitlyUsed']} explicitly used · "
              f"{len(review['affectedOutsideDelivery'])} affected outside delivery (review only)")
    if review["possibleGaps"]:
        print("  Possible gaps ·", ", ".join(f"{k} ({review['gapOutcomes'][k]})" for k in review["possibleGaps"][:4]),
              "· inspect scope, aliases and budget before tuning")
        for key, reason in list(review.get("gapLexicalReasons", {}).items())[:4]:
            print(f"    {key}: lexical evidence: {reason}")
    if review["unassessedUse"]:
        print("  Use without matching entry revision ·", ", ".join(review["unassessedUse"][:4]))
