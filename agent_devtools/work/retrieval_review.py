"""Task-local retrieval comparison. Never infer use from reading or editing."""
from .context_units import parse_reference
from .projection_delta import fingerprint
from .short_refs import resolve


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
    if review["status"] != "observed":
        if review["explicitlyUsed"]:
            print("  Retrieval comparison unavailable · no initial delivery or inventory snapshot")
        return
    if review["explicitlyUsed"] or review["affectedOutsideDelivery"]:
        print(f"  Retrieval · {review['delivered']} delivered · {review['explicitlyUsed']} explicitly used · "
              f"{len(review['affectedOutsideDelivery'])} affected outside delivery (review only)")
    if review["possibleGaps"]:
        print("  Possible gaps ·", ", ".join(f"{k} ({review['gapOutcomes'][k]})" for k in review["possibleGaps"][:4]),
              "· inspect scope, aliases and budget before tuning")
        for key, reason in list(review.get("gapLexicalReasons", {}).items())[:4]:
            print(f"    {key}: lexical evidence: {reason}")
    if review["unassessedUse"]:
        print("  Use without matching entry revision ·", ", ".join(review["unassessedUse"][:4]))
