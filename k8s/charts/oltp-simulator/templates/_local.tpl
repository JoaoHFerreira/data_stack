{{/* Contract DNS names and db settings of the two sources. */}}
{{- define "oltp.pgHost" -}}
{{- if .Values.postgres.enabled -}}commerce-postgres.{{ .Release.Namespace }}.svc.cluster.local{{- else -}}{{ required "postgres.external.host is required when postgres.enabled=false" .Values.postgres.external.host }}{{- end -}}
{{- end -}}
{{- define "oltp.mysqlHost" -}}
{{- if .Values.mysql.enabled -}}operations-mysql.{{ .Release.Namespace }}.svc.cluster.local{{- else -}}{{ required "mysql.external.host is required when mysql.enabled=false" .Values.mysql.external.host }}{{- end -}}
{{- end -}}
{{/* Env of the simulator containers (oltp_simulator README, Deployment requirements). */}}
{{- define "oltp.simEnv" -}}
- {name: OLTP_PG_HOST, value: "commerce-postgres.{{ .Release.Namespace }}.svc.cluster.local"}
- {name: OLTP_PG_PORT, value: "5432"}
- {name: OLTP_PG_DATABASE, value: {{ .Values.postgres.database | quote }}}
- {name: OLTP_PG_USER, valueFrom: {secretKeyRef: {name: db-commerce-oltp, key: username}}}
- {name: OLTP_PG_PASSWORD, valueFrom: {secretKeyRef: {name: db-commerce-oltp, key: password}}}
- {name: OLTP_MYSQL_HOST, value: "operations-mysql.{{ .Release.Namespace }}.svc.cluster.local"}
- {name: OLTP_MYSQL_PORT, value: "3306"}
- {name: OLTP_MYSQL_DATABASE, value: {{ .Values.mysql.database | quote }}}
- {name: OLTP_MYSQL_USER, valueFrom: {secretKeyRef: {name: db-operations-oltp, key: username}}}
- {name: OLTP_MYSQL_PASSWORD, valueFrom: {secretKeyRef: {name: db-operations-oltp, key: password}}}
{{- end -}}
