{{/* Parse an .env file (KEY=VALUE, # comments) into a dict. */}}
{{- define "kafka.parseEnv" -}}
{{- $out := dict -}}
{{- range $line := splitList "\n" . -}}
{{- $l := trim $line -}}
{{- if and $l (not (hasPrefix "#" $l)) (contains "=" $l) -}}
{{- $kv := regexSplit "=" $l 2 -}}
{{- $_ := set $out (trim (index $kv 0)) (trim (index $kv 1) | trimAll "\"") -}}
{{- end -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/*
Render one connector like `cdcctl render`: defaults.env < instance file < vars;
{{NAME}} placeholders resolved, config.<prop> lines override properties.
Argument: (dict "ctx" $ "item" <connectors.items entry>). Output: JSON {"name","config"}.
*/}}
{{- define "kafka.renderConnector" -}}
{{- $ctx := .ctx -}}
{{- $item := .item -}}
{{- $inst := fromJson (include "kafka.parseEnv" ($ctx.Files.Get (printf "files/connectors/instances/%s" $item.instance))) -}}
{{- if not $inst.TEMPLATE -}}{{- fail (printf "connector instance %s not found or has no TEMPLATE" $item.instance) -}}{{- end -}}
{{- $vars := fromJson (include "kafka.parseEnv" ($ctx.Files.Get (printf "files/connectors/templates/%s.defaults.env" $inst.TEMPLATE))) -}}
{{- $overrides := dict -}}
{{- range $k, $v := $inst -}}
{{- if hasPrefix "config." $k -}}{{- $_ := set $overrides (trimPrefix "config." $k) $v -}}{{- else -}}{{- $_ := set $vars $k $v -}}{{- end -}}
{{- end -}}
{{- range $k, $v := ($item.vars | default dict) -}}{{- $_ := set $vars $k (toString $v) -}}{{- end -}}
{{- if not (hasKey ($item.vars | default dict) "KAFKA_BOOTSTRAP_SERVERS") -}}
{{- $_ := set $vars "KAFKA_BOOTSTRAP_SERVERS" (include "kafka.bootstrap" $ctx) -}}
{{- end -}}
{{- range $i := until 4 -}}
{{- range $k, $v := $vars -}}
{{- $nv := $v -}}
{{- range $k2, $v2 := $vars -}}{{- $nv = replace (printf "{{%s}}" $k2) $v2 $nv -}}{{- end -}}
{{- $_ := set $vars $k $nv -}}
{{- end -}}
{{- end -}}
{{- range $k, $v := $vars -}}
{{- if eq $v "" -}}{{- fail (printf "connector %s: required variable %s is empty" $item.instance $k) -}}{{- end -}}
{{- end -}}
{{- $text := $ctx.Files.Get (printf "files/connectors/templates/%s.json" $inst.TEMPLATE) -}}
{{- range $k, $v := $vars -}}
{{- $text = replace (printf "{{%s}}" $k) ($v | toJson | trimPrefix "\"" | trimSuffix "\"") $text -}}
{{- end -}}
{{- $doc := fromJson $text -}}
{{- if $doc.Error -}}{{- fail (printf "connector %s: invalid JSON after rendering: %s" $item.instance $doc.Error) -}}{{- end -}}
{{- range $k, $v := $overrides -}}{{- $_ := set $doc.config $k $v -}}{{- end -}}
{{- range $k, $v := ($item.config | default dict) -}}{{- $_ := set $doc.config $k (toString $v) -}}{{- end -}}
{{- toJson $doc -}}
{{- end -}}

{{- define "kafka.bootstrap" -}}
{{- if .Values.external.enabled -}}{{ required "external.bootstrapServers is required" .Values.external.bootstrapServers }}{{- else -}}cdc-kafka-bootstrap.{{ .Release.Namespace }}.svc.cluster.local:9092{{- end -}}
{{- end -}}
