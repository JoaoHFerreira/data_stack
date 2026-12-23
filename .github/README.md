# .github

GitHub Actions workflows, composite actions and repository settings of the data stack.
**Full documentation: [ci/README.md](../ci/README.md)** (pipeline diagrams, jobs, required
checks, variables, environments, releases, debugging).

| Path | What |
|------|------|
| `workflows/ci.yml` | PR / merge queue / main / nightly: affected components, `ci-success` |
| `workflows/cd.yml` | main: publish images, deploy aws-dev, then aws-prod (approval) |
| `workflows/release.yml` | tags `<component>/vX.Y.Z`: semver images, SBOM, provenance, release |
| `workflows/deploy.yml` | manual deploy / rollback |
| `workflows/chart-images.yml` | weekly: fails when a chart image that Dependabot cannot compare has a newer tag |
| `workflows/_*.yml` | reusable workflows (`workflow_call`) |
| `actions/*` | composite actions: toolchains, services, docker build, Trivy |
| `dependabot.yml`, `CODEOWNERS`, templates, `actionlint.yaml`, `zizmor.yml` | hygiene |
