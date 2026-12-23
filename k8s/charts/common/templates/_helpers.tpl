{{/*
data-stack-common: helpers shared by every chart of k8s/charts.

Conventions (k8s/RUNTIME_CONTRACT.md, section 9):
  - every object gets "ds.labels"; selectors use "ds.selectorLabels" (name, instance, component)
  - the layer label comes from the including chart's Chart.yaml annotation
    `data-stack.io/layer`
  - images: "ds.image" builds <registry>/<repository>:<tag>; an empty registry falls back to
    .Values.global.imageRegistry (our images); images of Docker Hub name no registry
*/}}

{{/* Chart name, overridable with .Values.nameOverride. */}}
{{- define "ds.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Release-qualified name: the release name when it already contains the chart name. */}}
{{- define "ds.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "ds.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Value of the data-stack.io/layer label: Chart.yaml annotation, else "platform". */}}
{{- define "ds.layer" -}}
{{- $annotations := .Chart.Annotations | default dict -}}
{{- index $annotations "data-stack.io/layer" | default "platform" -}}
{{- end -}}

{{/*
Selector labels. Usage: include "ds.selectorLabels" (dict "ctx" $ "component" "workload")
Optional "name" overrides app.kubernetes.io/name.
*/}}
{{- define "ds.selectorLabels" -}}
{{- $ctx := .ctx -}}
app.kubernetes.io/name: {{ .name | default (include "ds.name" $ctx) | quote }}
app.kubernetes.io/instance: {{ $ctx.Release.Name | quote }}
{{- if .component }}
app.kubernetes.io/component: {{ .component | quote }}
{{- end }}
{{- end -}}

{{/*
All labels. Usage: include "ds.labels" (dict "ctx" $ "component" "workload")
Optional "name" (app.kubernetes.io/name) and "layer" (data-stack.io/layer) overrides.
*/}}
{{- define "ds.labels" -}}
{{- $ctx := .ctx -}}
{{ include "ds.selectorLabels" . }}
helm.sh/chart: {{ include "ds.chart" $ctx | quote }}
app.kubernetes.io/version: {{ $ctx.Chart.AppVersion | default $ctx.Chart.Version | quote }}
app.kubernetes.io/part-of: data-stack
app.kubernetes.io/managed-by: {{ $ctx.Release.Service | quote }}
data-stack.io/layer: {{ .layer | default (include "ds.layer" $ctx) | quote }}
data-stack.io/env: {{ ($ctx.Values.global).environment | default "local" | quote }}
{{- with $ctx.Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/*
Image reference. Usage: include "ds.image" (dict "ctx" $ "image" .Values.image)
image: {registry, repository, tag, digest}. registry "" -> .Values.global.imageRegistry (our images);
no registry key -> docker.io (images of Docker Hub: Dependabot looks them up only when the values name
no registry); tag "" -> Chart.AppVersion; a digest wins over the tag.
*/}}
{{- define "ds.image" -}}
{{- $ctx := .ctx -}}
{{- $img := .image -}}
{{- $registry := "docker.io" -}}
{{- if hasKey $img "registry" -}}
{{- $registry = $img.registry | default (($ctx.Values.global).imageRegistry | default "") | trimSuffix "/" -}}
{{- end -}}
{{- $repo := required "image.repository is required" $img.repository -}}
{{- $ref := ternary $repo (printf "%s/%s" $registry $repo) (empty $registry) -}}
{{- if $img.digest -}}
{{- printf "%s@%s" $ref $img.digest -}}
{{- else -}}
{{- printf "%s:%s" $ref (toString ($img.tag | default $ctx.Chart.AppVersion)) -}}
{{- end -}}
{{- end -}}

{{/*
Service account annotations with IRSA. Usage:
  include "ds.serviceAccountAnnotations" (dict "roleArn" "arn:..." "annotations" (dict))
Renders nothing when both are empty.
*/}}
{{- define "ds.serviceAccountAnnotations" -}}
{{- $annotations := deepCopy (.annotations | default dict) -}}
{{- if .roleArn -}}
{{- $_ := set $annotations "eks.amazonaws.com/role-arn" .roleArn -}}
{{- $_ := set $annotations "eks.amazonaws.com/sts-regional-endpoints" "true" -}}
{{- end -}}
{{- if $annotations }}
annotations:
  {{- toYaml $annotations | nindent 2 }}
{{- end }}
{{- end -}}

{{/* imagePullSecrets from .Values.global.imagePullSecrets (list of names). */}}
{{- define "ds.imagePullSecrets" -}}
{{- with (.Values.global).imagePullSecrets }}
imagePullSecrets:
  {{- range . }}
  - name: {{ . | quote }}
  {{- end }}
{{- end }}
{{- end -}}

{{/*
Checksum annotation of rendered templates, to roll pods when config changes.
Usage: include "ds.checksum" (list $ "/configmap.yaml" "/secret.yaml")
*/}}
{{- define "ds.checksum" -}}
{{- $ctx := first . -}}
{{- $sum := "" -}}
{{- range rest . -}}
{{- $sum = printf "%s%s" $sum (include (print $ctx.Template.BasePath .) $ctx | sha256sum) -}}
{{- end -}}
{{- $sum | sha256sum -}}
{{- end -}}

{{/*
Restricted container security context; keys of the argument replace the defaults
(a plain loop, not mergeOverwrite, so that `false` overrides `true`).
Usage: include "ds.containerSecurityContext" .Values.securityContext
*/}}
{{- define "ds.containerSecurityContext" -}}
{{- $base := dict "allowPrivilegeEscalation" false "readOnlyRootFilesystem" true "runAsNonRoot" true "capabilities" (dict "drop" (list "ALL")) "seccompProfile" (dict "type" "RuntimeDefault") -}}
{{- range $k, $v := (. | default dict) }}{{ $_ := set $base $k $v }}{{ end -}}
{{- toYaml $base -}}
{{- end -}}

{{/*
Pod security context (non-root, RuntimeDefault seccomp), merged with overrides.
Usage: include "ds.podSecurityContext" .Values.podSecurityContext
*/}}
{{- define "ds.podSecurityContext" -}}
{{- $base := dict "runAsNonRoot" true "seccompProfile" (dict "type" "RuntimeDefault") -}}
{{- range $k, $v := (. | default dict) }}{{ $_ := set $base $k $v }}{{ end -}}
{{- toYaml $base -}}
{{- end -}}

{{/*
Lake env for a container (RUNTIME_CONTRACT.md section 4): envFrom lake-config and the
optional lake-s3-credentials. Usage: include "ds.lakeEnvFrom" . | nindent 12
*/}}
{{- define "ds.lakeEnvFrom" -}}
- configMapRef:
    name: lake-config
- secretRef:
    name: lake-s3-credentials
    optional: true
{{- end -}}
