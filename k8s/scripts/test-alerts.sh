#!/usr/bin/env bash
# Tests the alert rules of charts/observability as Prometheus would run them: renders the chart with its
# default values, then promtool checks the syntax and plays the cases of tests/alerts.promtool.yaml
# (each alert fires on the bad case and stays silent on the good one).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$HERE/.bin:$PATH"
CHART="$HERE/charts/observability"
RULES="$HERE/.out/alerts/rules.yaml"; mkdir -p "$(dirname "$RULES")"

helm template observability "$CHART" --namespace observability --show-only templates/alerts.yaml \
  | python3 -I -c 'import sys, yaml; print(yaml.safe_dump(yaml.safe_load(sys.stdin)["spec"], sort_keys=False))' > "$RULES"
promtool check rules "$RULES"
promtool test rules "$CHART/tests/alerts.promtool.yaml"

# Every alert has a case in the tests and a section in the runbook, and every job and connector that the
# other charts install by default is watched.
python3 -I - "$HERE" "$RULES" <<'PY'
import pathlib, subprocess, sys

import yaml

here, rules = pathlib.Path(sys.argv[1]), yaml.safe_load(open(sys.argv[2]))
chart = here / "charts/observability"
runbook = (chart / "RUNBOOK.md").read_text()
cases = yaml.safe_load((chart / "tests/alerts.promtool.yaml").read_text())["tests"]
checks = [check for case in cases for check in case["alert_rule_test"]]
problems = []
for name in sorted({rule["alert"] for group in rules["groups"] for rule in group["rules"]}):
    if f"\n## {name}\n" not in runbook:
        problems.append(f"RUNBOOK.md has no section {name}")
    for fires in (True, False):
        if not any(c["alertname"] == name and bool(c.get("exp_alerts")) == fires for c in checks):
            problems.append(f"alerts.promtool.yaml has no case where {name} {'fires' if fires else 'is silent'}")

cdc = yaml.safe_load((chart / "values.yaml").read_text())["cdc"]
applier = yaml.safe_load((here / "charts/cdc-applier/values.yaml").read_text())["jobs"]
rendered = subprocess.run(
    ["helm", "template", "kafka", str(here / "charts/kafka"), "--show-only", "templates/connectors.yaml"],
    check=True, capture_output=True, text=True,
).stdout
installed = {
    "applierJobs": {name for name, job in applier.items() if job["continuous"]},
    "connectors": {doc["metadata"]["name"] for doc in yaml.safe_load_all(rendered) if doc},
}
for key, names in installed.items():
    if set(cdc[key]) != names:
        problems.append(f"values.yaml: cdc.{key} is {sorted(cdc[key])}, the other chart installs {sorted(names)}")
sys.exit("\n".join(problems) or None)
PY
echo "alerts: tested, documented, and watching everything that is installed by default"
