#!/usr/bin/env python3
"""Offline scripted lifecycle comparison. No LLM, network or working-project mutation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


def command(argv, cwd, env=None):
    return subprocess.run(argv, cwd=cwd, env=env, text=True, capture_output=True, timeout=90)


def project(root, *, slow=False):
    root.mkdir(parents=True)
    (root/"src").mkdir()
    (root/"tests").mkdir()
    (root/"src/calc.py").write_text("def quantity(value):\n    return value * 2\n")
    (root/"tests/test_calc.py").write_text(
        "import runpy,unittest\nf=runpy.run_path('src/calc.py')['quantity']\n"
        "class QuantityTests(unittest.TestCase):\n"
        " def test_once(self): self.assertEqual(f(3),3)\n"
        " def test_zero(self): self.assertEqual(f(0),0)\n"
        " def test_fraction(self): self.assertEqual(f(1.5),1.5)\n")
    suites = ["tests", "compile"]
    config = dict(version=1, runtimeUpdate=dict(mode="off"), work=dict(profile="development"),
        ignore=[".git/**",".agent-work/**",".agent-cache/**","**/__pycache__/**"],
        check=dict(policy="agent-check.policy.json", suiteOrder=suites, commands={
            "tests": dict(argv=["{python}","-m","unittest","discover","-s","tests"],
                          inputs=["src/**","tests/**"], tool="python", cache=True),
            "compile": dict(argv=["{python}","-m","compileall","-q","src"],
                            inputs=["src/**"], tool="python", cache=True)}))
    if slow:
        config["check"]["commands"]["tests"]["argv"] = [
            "{python}", "-c", "import time,runpy;time.sleep(1);runpy.run_module('unittest',run_name='__main__')",
            "discover", "-s", "tests"]
    policy = dict(format="agent-devtools-check-policy",formatVersion=1,
        features=dict(src=dict(affects=[])), sources=[dict(patterns=["src/**","tests/**"],impact=["src"])],
        suites={s:dict(impact=["src"]) for s in suites},
        profiles=dict(affected=dict(selection="affected",suites=suites,always=[])))
    (root/"agent-tools.json").write_text(json.dumps(config))
    (root/"agent-check.policy.json").write_text(json.dumps(policy))
    (root/".gitignore").write_text(".agent-work/\n.agent-cache/\n**/__pycache__/\n")
    for argv in (["git","init","-q"],["git","config","user.name","Cycle Fixture"],
                 ["git","config","user.email","fixture@example.invalid"],["git","add","."],
                 ["git","commit","-qm","fixture"]):
        result=command(argv,root)
        if result.returncode:
            raise RuntimeError(result.stderr)


def cycle(folder, runtime, scenario, *, legacy=False):
    root=folder/"project"
    project(root, slow=scenario=="background-complete")
    env=dict(os.environ,AGENT_DEVTOOLS_HOME=str(folder/"user"),
             AGENT_DEVTOOLS_DISABLE_RUNTIME_FRESHNESS="1",PYTHONDONTWRITEBYTECODE="1")
    rows=[]
    cycle_started=time.monotonic()
    def invoke(args, expected=0):
        started=time.monotonic()
        result=command([sys.executable,str(runtime/"agent.py"),*args],root,env)
        rows.append(dict(arguments=args,exitCode=result.returncode,seconds=round(time.monotonic()-started,3),
                         stdout=result.stdout,stderr=result.stderr,
                         characters=len(result.stdout)+len(result.stderr)))
        if result.returncode not in (expected if isinstance(expected, tuple) else (expected,)):
            raise RuntimeError(json.dumps(rows[-1]))
        return result.stdout+result.stderr
    next_action="Apply the quantity fix and complete with the native regression checks."
    invoke(["begin","--goal","Fix quantity so each amount is counted once.",
            "--constraint","Preserve fractional and zero quantities.","--next-action",next_action])
    failure_text = ""
    if scenario in ("test-failure", "delegated-failure"):
        (root/"src/calc.py").write_text("def quantity(value):\n    return value + 1\n")
        text=invoke(["delegate","check"] if scenario=="delegated-failure" else ["check","run","--profile","affected"],1)
        failure_text = text
        if "FAIL" not in text.upper():
            raise RuntimeError("Failure was not visible")
    (root/"src/calc.py").write_text("def quantity(value):\n    return value\n")
    if scenario=="interruption":
        # Fresh CLI process gets no goal or conversational recap.
        restored=invoke(["begin"])
        if next_action not in restored:
            raise RuntimeError("Stored next action unavailable after interruption")
    finish_args=["complete","unchanged","pending",
                 "Fixed quantity; native tests cover ordinary, zero and fractional input."]
    completed=None
    if scenario=="background-complete":
        invoke(["delegate","check","--background"])
        if legacy:
            completed=invoke(finish_args, (0,2))
            if rows[-1]["exitCode"] != 0:
                time.sleep(2)
                status=invoke(["delegate","status","--json"])
                if json.loads(status)["status"] != "pass":
                    raise RuntimeError("Legacy worker did not finish within the fixture allowance")
                completed=None
    if completed is None:
        completed=invoke(finish_args)
    if "PASS: completed" not in completed:
        raise RuntimeError("No verified completion")
    reports=list((root/".agent-work/runs").glob("*/report.json"))
    if not reports:
        raise RuntimeError("No physical verification report")
    total=sum(r["characters"] for r in rows)
    return dict(cycleSeconds=round(time.monotonic()-cycle_started,3),
                verificationReports=[json.loads(path.read_text()) for path in sorted(reports)],
                causeVisible="AssertionError:" in failure_text,
                calls=len(rows),characters=total,estimatedOutputTokens=sum((r["characters"]+3)//4 for r in rows),
                seconds=round(sum(r["seconds"] for r in rows),3),rows=rows,
                acceptance="pending",scope="scripted-native-CLI",physicalReports=len(reports))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline",default="v0.39.4")
    parser.add_argument("--repeats",type=int,default=3)
    parser.add_argument("--scenario",action="append",choices=["small-fix","test-failure","interruption","delegated-failure","background-complete"])
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if not 1 <= args.repeats <= 10:
        parser.error("--repeats must be between 1 and 10")
    source=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="adt-cycle-") as temp:
        base=Path(temp)
        for arm in ("A","B"):
            runtime=base/("runtime-"+arm)
            runtime.mkdir()
            if arm=="A":
                archive=base/"source.tar"
                result=subprocess.run(["git","archive","--output",str(archive),args.baseline,
                                       "agent.py","agent_devtools","VERSION"],cwd=source,capture_output=True)
                if result.returncode: raise RuntimeError(result.stderr.decode())
                subprocess.run(["tar","-xf",str(archive),"-C",str(runtime)],check=True)
            else:
                shutil.copytree(source/"agent_devtools",runtime/"agent_devtools",
                                ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
                for name in ("agent.py","VERSION"):
                    shutil.copy2(source/name,runtime/name)
        result=dict(harnessSha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            baselineRef=args.baseline,baselineCommit=subprocess.check_output(
            ["git","rev-parse",args.baseline+"^{commit}"],cwd=source,text=True).strip(),
            candidateFiles={},scenarios={},
            limitations=["Scripted actions, no main LLM","No measured reasoning or chat token costs",
                         "Small isolated Python project","Call counts describe this scripted route, not an optimal general workflow",
                         "No inference or network required"])
        for path in sorted((base/"runtime-B").rglob("*.py")):
            result["candidateFiles"][str(path.relative_to(base/"runtime-B"))]=hashlib.sha256(path.read_bytes()).hexdigest()
        for index, (repeat, scenario) in enumerate(
                (r, s) for r in range(args.repeats) for s in (args.scenario or ("small-fix","test-failure","interruption"))):
            key=f"{scenario}-{repeat+1}"
            runs={}
            for arm in (("A","B") if index%2==0 else ("B","A")):
                runs["baseline" if arm=="A" else "candidate"]=cycle(base/(key+"-"+arm),base/("runtime-"+arm),scenario,legacy=arm=="A")
            result["scenarios"][key]=runs
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
        for scenario,runs in result["scenarios"].items():
            print(scenario,{arm:{k:run[k] for k in ("calls","characters","seconds")}
                            for arm,run in runs.items()})
    return 0


if __name__=="__main__":
    raise SystemExit(main())
