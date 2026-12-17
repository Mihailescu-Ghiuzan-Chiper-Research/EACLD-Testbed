# EACLD Round 1 — install and pilot

The original V2 source, E0 archive, five VMs, networks, volumes and secrets are unchanged. The Round 1 branch is feature/round1-campaign. Use an exact commit whose software verification has succeeded, not a moving branch name.

## Source transfer

On each VM, from /opt/eacld, fetch the branch explicitly (does not require configuring an origin):

    git fetch https://github.com/Mihailescu-Ghiuzan-Chiper-Research/EACLD-Testbed.git refs/heads/feature/round1-campaign

If a VM cannot access GitHub directly, use the existing administration transfer channel. On a workstation with GitHub access:

    git clone --single-branch --branch feature/round1-campaign https://github.com/Mihailescu-Ghiuzan-Chiper-Research/EACLD-Testbed.git EACLD-Round1
    git -C EACLD-Round1 bundle create ../EACLD-Round1.bundle feature/round1-campaign

Transfer the bundle to the VM and run from /opt/eacld:

    git bundle verify /path/to/EACLD-Round1.bundle
    git fetch /path/to/EACLD-Round1.bundle refs/heads/feature/round1-campaign

Use the exact commit communicated by the research team. Verify it is present in the fetched source. Save the current SHA before installation. The existing PostgreSQL data directory must not be reinitialized, removed, or copied into Git.

## Installation

On each VM:

    cd /opt/eacld
    git rev-parse HEAD
    git show "$ROUND1_COMMIT":control/experiments/install_round1.sh > /tmp/eacld-install-round1.sh
    bash /tmp/eacld-install-round1.sh ROLE "$ROUND1_COMMIT"

Set ROUND1_COMMIT to the exact communicated SHA. Replace ROLE with control, edge, nodes, reference or core, in that order. The script handles only an unstaged deletion of the unchanged tracked empty placeholder core/volumes/postgres/.gitkeep on VM-CORE. Any other tracked changes stop the procedure without forcing checkout. It never writes to the PostgreSQL data directory.

On VM-CONTROL, run the regression and the new qualification tests (same dependencies as V2, including httpx):

    cd /opt/eacld
    set -o pipefail
    bash control/experiments/verify_round1.sh 2>&1 | tee "$HOME/EACLD-H1-H4-regression-Round1.log"

Verify the five agents, both offset endpoints and the model identity:

    curl -fsS http://10.60.30.12:8300/v1/round1/offset
    curl -fsS http://10.60.30.13:8300/v1/round1/offset
    curl -fsS http://10.60.30.15:8300/v1/round1/status

Both offsets must be zero; model and configuration hashes must match round1_plan.json.

## Pilot

    cd /opt/eacld
    R="$HOME/eacld-round1"
    mkdir -p "$R"
    python3 control/experiments/round1_campaign.py --plan control/experiments/round1_plan.json --phase pilot --output-root "$R/pilot" --plan-only
    set -o pipefail
    python3 control/experiments/round1_campaign.py --plan control/experiments/round1_plan.json --phase pilot --output-root "$R/pilot" 2>&1 | tee "$R/pilot-execution.log"

The pilot contains 107 diagnostic units and 701 policy evaluations; the proposed main campaign contains 1,204 units and 7,948 policy evaluations. The main campaign is intentionally locked in the shipped plan until the pilot duration and technical evidence are reviewed. Do not edit the plan on the VM. T4 keeps reference acquisition available in all matched scenarios so that the reference-only offset is observable; the other probe retains its matched mode profile. T3 counts the eight selected diagnostic positions per sequence, not every background MQTT message. T5 measures confirmed HTTP application payload bytes separately from local reads and unconfirmed requests; this is not an IP wire-byte count.

The campaign writes the immutable plan, revision, accepted attempt manifests, raw evaluations, private intervention evidence and restoration readbacks. Incomplete attempts remain in separate directories. To resume, use the identical command, plan, commit and output root after ensuring the nominal state. Never remove an incomplete directory to force success. If restoration fails, stop and send the logs.

After the pilot, send the full pilot folder, its group_durations.json, policy_results.csv and manifest.json, regression log and execution log to the research team. The main plan will be fixed from actual durations, not from favorable diagnosis results.

    cd "$HOME"
    cp EACLD-H1-H4-regression-Round1.log eacld-round1/
    tar -czf EACLD-Round1-pilot.tar.gz eacld-round1
    sha256sum EACLD-Round1-pilot.tar.gz > EACLD-Round1-pilot.tar.gz.sha256

Keep all five VM source versions identical. Do not reset the database or sequence registry.
