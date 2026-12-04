#!/usr/bin/env python3
"""Synthetic same-turn tool-group context comparison. No model or real tools."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import os
import statistics
import sys
import tempfile
from time import perf_counter_ns
from unittest.mock import patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.qualify_context_runtime import init_workspace, approval
from agent_devtools.work.host_context import HostContextAdapter
from agent_devtools.work.projection_delta import fingerprint
from agent_devtools.work.state import start_task, align_task


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(groups=24, result_bytes=32768):
    # Bound total originals so this deterministic test is inexpensive.
    if type(groups) is not int or not 1 <= groups <= 32 or type(result_bytes) is not int or not 1024 <= result_bytes <= 131072:
        raise ValueError("groups must be 1..32 and result bytes 1024..131072")
    rows = []
    summaries = []
    refs = []
    with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""}):
        root = Path(td) / "workspace"
        init_workspace(root)
        start_task(root, goal="Inspect document fixture", scope=["docs"], constraints=["Keep original contents unchanged"])
        align_task(root, no_material_gaps=True)
        instructions = "Synthetic tool fixture. Preserve trusted instructions exactly."
        host = HostContextAdapter(root, instructions=instructions, event_mode=True)
        host.append("user", "Inspect every fixture, retaining exact originals and findings")
        for i in range(groups):
            ident = f"read-{i:03d}"
            # ASCII output: result_bytes is exactly the original UTF-8 size.
            line = f"fixture {i:03d} known content; "
            body = (line * (result_bytes // len(line) + 1))[:result_bytes]
            host.append_tool_calls([{"id": ident, "name": "read_file", "arguments": {"path": f"docs/{i:03d}.txt"}}])
            host.append_tool_result(ident, body)
            before = perf_counter_ns()
            ref = host.tool_groups()["groups"][-1]["reference"]
            descriptor_ms = (perf_counter_ns() - before) / 1e6
            refs.append(ref)
            summaries.append({"reference": ref, "summary": f"Fixture {i:03d} inspected; preserve its original content."})
            before = perf_counter_ns()
            plan = host.prepare(tool_summaries=summaries)
            prepare_ms = (perf_counter_ns() - before) / 1e6
            before = perf_counter_ns()
            receipt = host.replace(plan, approval=approval(plan), transport=lambda r: {
                "mode": "simulated", "stateless": True, "requestFingerprint": fingerprint(r)})
            replace_ms = (perf_counter_ns() - before) / 1e6
            active = host.active_input
            require(receipt["delivery"]["status"] == "simulated", "delivery failed")
            require(active["instructions"] == instructions, "trusted instructions lost")
            require(active["messages"][0]["role"] == "user", "user request lost")
            require([r["reference"] for r in active["messages"][1:]] == refs, "group order/coverage lost")
            require(all(r["role"] == "tool-group-summary" for r in active["messages"][1:]), "raw group leaked into summary")
            before = perf_counter_ns()
            recovered = host.recover_tool_group(ref)
            recover_ms = (perf_counter_ns() - before) / 1e6
            require(recovered["content"]["events"][1]["content"] == body, "tool result changed")
            require(fingerprint(recovered["content"]) == ref.split("@", 1)[1], "group digest changed")
            rows.append({"groups": i + 1, **plan["volumes"], "descriptorMs": descriptor_ms,
                         "prepareMs": prepare_ms, "replaceMs": replace_ms, "recoverMs": recover_ms})
        require(len(host.history) == 1 + 2 * groups, "full history changed")
        # Reconstruct a fresh host using the complete transcript, not the summary projection.
        restored = HostContextAdapter(root, instructions=instructions, history=host.history, event_mode=True)
        for ref in refs:
            require(restored.recover_tool_group(ref) == host.recover_tool_group(ref), "restart recovery mismatch")
        host.append("assistant", "All fixtures inspected")
        full = sum(r["fullTranscriptInputBytes"] for r in rows)
        compact = sum(r["candidateInputBytes"] for r in rows)
        return {"format": "agent-devtools-agent-events-qualification", "formatVersion": 1,
                "status": "pass", "basis": "synthetic-complete-same-turn-neutral-json-no-model-or-real-tools",
                "groups": groups, "resultBytesPerGroup": result_bytes, "historyEvents": len(host.history),
                "exactGroupsRecoveredAfterRestart": len(refs), "fullInputBytes": full, "candidateInputBytes": compact,
                "bytesSaved": full - compact, "actualModelUsage": None,
                "medianMs": {key: statistics.median(r[key] for r in rows)
                             for key in ("descriptorMs", "prepareMs", "replaceMs", "recoverMs")}, "steps": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groups", type=int, default=24)
    parser.add_argument("--result-bytes", type=int, default=32768)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.groups, args.result_bytes), ensure_ascii=False, indent=2))
        return 0
    except (ValueError, RuntimeError) as exc:
        parser.exit(2, f"agent event qualification: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
