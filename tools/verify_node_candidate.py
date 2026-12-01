"""Host-invoked Node verification in Docker; never execute the source on the host.

This supplements the static implementation gate and does not alter its result.
Install may use the network; all checks run after disconnecting it. Neither
container writes nor generated lockfiles are copied back to the candidate.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
from threading import Event

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from pipeline.opencode.policy import protected_path
from pipeline.opencode.records import digest, snapshot, write_json
from testing_agent.config import load_settings
from testing_agent.runner import DockerCli, _test_counts

SMOKE = r'''
const {spawn} = require('node:child_process');
(async () => {
 const child = spawn('npm', ['start'], {detached:true, env:{...process.env, PORT:'3000', DATA_DIR:'/tmp/smoke-data', ADMIN_PASSWORD:'verification-only'}, stdio:['ignore','pipe','pipe']});
 let output='';
 for (const stream of [child.stdout,child.stderr]) stream.on('data',b=>{output=(output+b).slice(-4000)});
 let spawnError;
 child.on('error',e=>{spawnError=e});
 try {
  let ready=false;
  for(let i=0;i<100;i++) {
   if(spawnError) throw spawnError;
   if(child.exitCode!==null) throw Error('npm start exited: '+output);
   try {
    const res=await fetch('http://127.0.0.1:3000/',{signal:AbortSignal.timeout(500)});
    if(res.status===200 && (await res.text()).length>0) {ready=true;break}
   } catch {}
   await new Promise(r=>setTimeout(r,200));
  }
  if(!ready) throw Error('Server never returned HTTP 200: '+output);
  const res=await fetch('http://127.0.0.1:3000/api/products',{signal:AbortSignal.timeout(1000)});
  if(res.status!==200) throw Error('Product API returned '+res.status);
  await res.json();
  console.log('Startup smoke passed: npm start, GET /, GET /api/products');
 } finally {try{process.kill(-child.pid,'SIGTERM')}catch{}}
})().catch(e=>{console.error(e.message);process.exitCode=1});
'''


def run(project: Path, output: Path, *, backend=None, settings=None) -> dict:
    project = project.resolve(strict=True)
    output = output.resolve()
    if output == project or project in output.parents:
        raise ValueError("Verification output must be outside the source candidate")
    output.mkdir(parents=True, exist_ok=False)
    original = snapshot(project)
    target = output / "source-snapshot"
    target.mkdir()
    for name, expected in original.items():
        if protected_path(name):
            continue
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        data = (project / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("Candidate changed while snapshotting")
        destination.write_bytes(data)
    settings = settings or load_settings()
    settings.validate()
    backend = backend or DockerCli(settings)
    cancel = Event()
    container = None
    result = {"schema_version": 1, "outcome": "setup_failed", "project_path": str(project),
              "source_digest": digest(original), "image": settings.node_image, "commands": [],
              "test_count": None, "source_unchanged": False, "cleanup_error": None,
              "limitations": ["Separate host verification; does not grant pipeline implementation acceptance.",
                              "Startup smoke checks only the root page and product API; acceptance coverage depends on authored tests."]}
    def command(name, argv, timeout):
        status, code, duration, logs = backend.execute(container, tuple(argv), "/tmp/workspace", timeout, cancel)
        (output / f"{name}.log").write_text(logs)
        evidence = {"name": name, "argv": list(argv), "status": status, "exit_code": code,
                    "duration_s": round(duration, 2), "log": str(output / f"{name}.log")}
        result["commands"].append(evidence)
        write_json(output / "result.json", result)
        print(json.dumps(evidence), flush=True)
        return code == 0 and status == "passed", logs
    try:
        backend.check(settings.docker_timeout_seconds, cancel)
        container = backend.start(settings.node_image, settings, cancel)
        backend.copy_into(container, target, cancel)
        ok, _ = command("install", ["npm", "install", "--include=dev", "--no-audit", "--no-fund"], settings.setup_timeout_seconds)
        if ok:
            backend.disconnect_network(container, cancel)
            typed, _ = command("typecheck", ["node", "node_modules/typescript/bin/tsc", "--noEmit"], settings.test_timeout_seconds)
            tested, logs = command("tests", ["npm", "test"], settings.test_timeout_seconds)
            for framework in ("node --test", "vitest", "jest", "mocha"):
                total, passed, failed, evidence = _test_counts(framework, logs)
                if evidence == "counted":
                    result.update(test_count=(passed or 0) + (failed or 0),
                                  total_test_count=total, passed_count=passed, failed_count=failed)
                    tested = tested and failed == 0
                    break
            if not result["test_count"]:
                result["limitations"].append("A positive executed-test count could not be established.")
            started, _ = command("startup", ["node", "-e", SMOKE], 40)
            result["outcome"] = "passed" if typed and tested and started and result["test_count"] else "checks_failed"
    except Exception as error:
        result["error"] = str(error)
    finally:
        if container:
            result["cleanup_error"] = backend.remove(container)
        result["source_unchanged"] = snapshot(project) == original
        if not result["source_unchanged"] or result["cleanup_error"]:
            result["outcome"] = "verification_failed"
        write_json(output / "result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", help="Explicit official Node image tag; use a full bookworm image for native builds")
    args = parser.parse_args()
    settings = load_settings()
    if args.image:
        settings = replace(settings, node_image=args.image)
    settings.validate()
    result = run(args.project, args.output, settings=settings)
    print(json.dumps(result, indent=2))
    return 0 if result["outcome"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
