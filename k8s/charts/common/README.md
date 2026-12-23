# data-stack-common (library chart)

Helpers included by every chart (`file://../common` dependency, packaged by `make deps`):

| Helper | Use |
|--------|-----|
| `ds.name`, `ds.fullname`, `ds.chart` | standard names |
| `ds.labels`, `ds.selectorLabels` | labels of RUNTIME_CONTRACT.md section 9 (`(dict "ctx" $ "component" "x")`) |
| `ds.layer` | `data-stack.io/layer` from the chart annotation |
| `ds.image` | `<registry>/<repository>:<tag>`; empty registry -> `global.imageRegistry`, no `registry` key -> `docker.io` |
| `ds.serviceAccountAnnotations` | IRSA annotations from a role ARN |
| `ds.podSecurityContext`, `ds.containerSecurityContext` | restricted defaults, keys of the argument win (also `false`) |
| `ds.lakeEnvFrom` | `lake-config` + optional `lake-s3-credentials` envFrom |
| `ds.imagePullSecrets`, `ds.checksum` | pull secrets, config checksums |
