#!/usr/bin/env bash
# Software verification; does not launch distributed experiments.
set -euo pipefail
cd "$(dirname "$0")/../.."
PYTHON="$(command -v "${PYTHON:-python3}")"
export PYTHON
bash control/experiments/verify_h1_h4.sh
PYTHONPATH="shared" "$PYTHON" -m unittest discover -s shared/tests -v
"$PYTHON" -m unittest discover -s control/tests -p test_round1_campaign.py -v
PYTHONPATH="nodes/services/nodes:shared" "$PYTHON" -m unittest discover -s nodes/tests -p test_round1_offset.py -v
PYTHONPATH="reference/services/reference:shared" "$PYTHON" -m unittest discover -s reference/tests -p test_round1_offset.py -v
PYTHONPATH="core/services/core:shared:core/vendor/e0/EACLD_E0_Experimental_Package" \
  "$PYTHON" -m unittest discover -s core/tests -p test_round1.py -v
for phase in pilot full; do
  "$PYTHON" control/experiments/round1_campaign.py \
    --plan control/experiments/round1_plan.json --phase "$phase" \
    --output-root /tmp/eacld-round1-plan-only --plan-only
done
