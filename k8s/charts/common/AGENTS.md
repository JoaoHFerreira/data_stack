# AGENTS.md — k8s/charts/common

Library chart (`type: library`, name `data-stack-common`): only `templates/_helpers.tpl`.
Changing a helper changes every chart: run `make -C k8s lint test-unit` afterwards.
Do not use `mergeOverwrite` for security contexts (it ignores `false`); use the key loop.
Bump `version` only together with every `Chart.yaml` that depends on it.
