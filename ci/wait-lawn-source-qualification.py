#!/usr/bin/env python3
"""Wait for pinned public source checks without repeating source tests.

Called by the unsigned build workflow AFTER release/archive smoke and BEFORE
artifact upload; a failed, stale, skipped or missing source qualification
cannot race the existing workflow_run signing publisher.
"""
import argparse
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request

REPO = "os-medusa/lawn-compositor"
API = f"https://api.github.com/repos/{REPO}/"
VALIDATE = ".github/workflows/validate.yml"
VULKAN = ".github/workflows/vulkan-offscreen.yml"
VM = ".github/workflows/native-vm.yml"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def valid_id(value):
    return type(value) is int and 0 < value < 10**20


def validate_config(config, source):
    require(re.fullmatch(r"[0-9a-f]{40}", source) is not None
            and set(config) == {"source", "validation_run_id", "vulkan_run_id", "native_vm_run_id"}
            and config["source"] == source
            and all(valid_id(config[k]) for k in ("validation_run_id", "vulkan_run_id", "native_vm_run_id"))
            and len({config[k] for k in ("validation_run_id", "vulkan_run_id", "native_vm_run_id")}) == 3,
            "Invalid exact source qualification pins")


def github(relative):
    require(not relative.startswith("/") and ".." not in relative.split("/"),
            "Unsafe source API path")
    url = API + relative
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "Medusium-unsigned-Lawn-source-gate",
        "Cache-Control": "no-cache",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    # Public repository status only. Never read or forward signing material,
    # credentials, artifact download URLs or external redirect targets.
    with urllib.request.urlopen(request, timeout=30) as response:
        require(response.geturl() == url, "Unexpected source API redirect")
        body = response.read(8 * 1024**2 + 1)
        require(len(body) <= 8 * 1024**2, "Excessive source API response")
        return json.loads(body)


def exact_run(run, run_id, source, path, events):
    require(run.get("id") == run_id and run.get("head_sha") == source
            and run.get("head_branch") == "main" and run.get("path") == path
            and run.get("event") in events
            and run.get("head_repository", {}).get("full_name") == REPO,
            f"Source run {run_id} is not the exact approved main workflow")


def evidence(get, run_id, names):
    result = get(f"actions/runs/{run_id}/artifacts?per_page=100")
    artifacts = result.get("artifacts", [])
    found = {}
    for name in names:
        candidates = [a for a in artifacts if a.get("name") == name
                      and a.get("expired") is False and valid_id(a.get("id"))
                      and type(a.get("size_in_bytes")) is int and a["size_in_bytes"] > 0]
        # A skipped or cancelled VM with workflow success must not qualify.
        if len(candidates) != 1:
            return None
        found[name] = candidates[0]["id"]
    return found


def source_check(config, key, path, names, get, completed):
    if key in completed:
        return completed[key]
    run_id, source = config[key], config["source"]
    run = get(f"actions/runs/{run_id}")
    exact_run(run, run_id, source, path, {"push"})
    if run.get("status") != "completed":
        return None
    require(run.get("conclusion") == "success", f"Source workflow {run_id} did not succeed")
    artifacts = evidence(get, run_id, names)
    if artifacts is None:
        return None
    proof = {"run_id": run_id, "artifacts": artifacts}
    completed[key] = proof
    return proof


def qualification(config, get, completed):
    source = config["source"]
    ordinary = source_check(config, "validation_run_id", VALIDATE,
                            [f"validation-evidence-{source}", f"lawn-session-stage-{source}"],
                            get, completed)
    vulkan = source_check(config, "vulkan_run_id", VULKAN,
                          [f"vulkan-offscreen-evidence-{source}"], get, completed)
    if ordinary is None or vulkan is None:
        return None
    # The exact matching native VM run is reviewed and pinned before this
    # package build. Do not repeatedly scan the public workflow run list or
    # accept a different run after a quota reset. Keep origin/title/source
    # and actual nonempty VM evidence mandatory.
    vm_id = config["native_vm_run_id"]
    vm = get(f"actions/runs/{vm_id}")
    exact_run(vm, vm_id, source, VM, {"workflow_run", "workflow_dispatch"})
    require(vm.get("display_title") == f"Lawn VM from validation {ordinary['run_id']}",
            "Native VM does not belong to the approved ordinary validation")
    if vm.get("status") != "completed":
        return None
    require(vm.get("conclusion") == "success", f"Native VM workflow {vm_id} did not succeed")
    artifacts = evidence(get, vm_id, [f"native-vm-evidence-{source}"])
    if artifacts is None:
        return None
    return {"source": source, "validation": ordinary, "vulkan": vulkan,
            "native_vm": {"run_id": vm_id, "validation_run_id": ordinary["run_id"],
                          "artifacts": artifacts}, "result": "success"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("source_revision", type=Path)
    parser.add_argument("--timeout-seconds", type=int, default=2400)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    source = args.source_revision.read_text().strip()
    validate_config(config, source)
    require(0 < args.timeout_seconds <= 3600, "Invalid source gate timeout")
    deadline = time.monotonic() + args.timeout_seconds
    completed = {}
    while time.monotonic() < deadline:
        delay = 45
        try:
            proof = qualification(config, github, completed)
            if proof is not None:
                # Appended to existing QUALIFICATION.txt by the workflow;
                # its digest is included in the immutable signed evidence.
                print("SOURCE_QUALIFICATION " + json.dumps(proof, sort_keys=True), flush=True)
                return
        except urllib.error.HTTPError as error:
            # A transient public API quota or server issue is not permission
            # to bypass the gate. Wait within the existing absolute deadline.
            if error.code not in (403, 429, 500, 502, 503, 504):
                raise
            reset = error.headers.get("X-RateLimit-Reset")
            if reset and reset.isdigit() and error.code in (403, 429):
                delay = max(delay, int(reset) - int(time.time()) + 1)
            print(f"Public source API unavailable ({error.code}); still waiting", file=sys.stderr, flush=True)
        except (urllib.error.URLError, TimeoutError) as error:
            print(f"Public source API transient error: {type(error).__name__}", file=sys.stderr, flush=True)
        print(f"Waiting for exact source qualification {source}: verified {sorted(completed)}",
              file=sys.stderr, flush=True)
        time.sleep(max(0, min(delay, deadline - time.monotonic())))
    raise SystemExit("Exact ordinary/Vulkan/real VM evidence not ready; refusing artifact upload")


if __name__ == "__main__":
    main()
