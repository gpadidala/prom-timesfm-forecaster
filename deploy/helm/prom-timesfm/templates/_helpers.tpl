{{/*
Standard Helm chart helpers.
Mostly cribbed from the Bitnami / Helm starter convention so engineers reading
this don't have to learn local idioms.
*/}}

{{- define "prom-timesfm.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "prom-timesfm.fullname" -}}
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

{{- define "prom-timesfm.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "prom-timesfm.labels" -}}
helm.sh/chart: {{ include "prom-timesfm.chart" . }}
{{ include "prom-timesfm.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: forecasting
{{- end -}}

{{- define "prom-timesfm.selectorLabels" -}}
app.kubernetes.io/name: {{ include "prom-timesfm.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "prom-timesfm.serviceLabels" -}}
{{ include "prom-timesfm.labels" . }}
app.kubernetes.io/component: service
{{- end -}}

{{- define "prom-timesfm.serviceSelectorLabels" -}}
{{ include "prom-timesfm.selectorLabels" . }}
app.kubernetes.io/component: service
{{- end -}}

{{- define "prom-timesfm.workerLabels" -}}
{{ include "prom-timesfm.labels" . }}
app.kubernetes.io/component: worker
{{- end -}}

{{- define "prom-timesfm.workerSelectorLabels" -}}
{{ include "prom-timesfm.selectorLabels" . }}
app.kubernetes.io/component: worker
{{- end -}}

{{- define "prom-timesfm.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "prom-timesfm.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "prom-timesfm.image" -}}
{{- printf "%s:%s" .Values.image.repository (default .Chart.AppVersion .Values.image.tag) -}}
{{- end -}}

{{/*
Common environment block injected into both worker and service containers.
Avoids drift between the two when adding new settings.
*/}}
{{- define "prom-timesfm.commonEnv" -}}
- name: PROM_TIMESFM_LOG_LEVEL
  value: {{ .Values.logging.level | quote }}
- name: PROM_TIMESFM_PROMETHEUS__URL
  value: {{ required "prometheus.url is required" .Values.prometheus.url | quote }}
- name: PROM_TIMESFM_PUSHGATEWAY__URL
  value: {{ required "pushgateway.url is required" .Values.pushgateway.url | quote }}
{{- if .Values.prometheus.tenant.header }}
- name: PROM_TIMESFM_PROMETHEUS__TENANT_HEADER
  value: {{ .Values.prometheus.tenant.header | quote }}
- name: PROM_TIMESFM_PROMETHEUS__TENANT_ID
  value: {{ .Values.prometheus.tenant.id | quote }}
{{- end }}
{{- if .Values.observability.tracing.enabled }}
- name: PROM_TIMESFM_TRACING__ENABLED
  value: "true"
- name: PROM_TIMESFM_TRACING__OTLP_ENDPOINT
  value: {{ .Values.observability.tracing.otlpEndpoint | quote }}
- name: PROM_TIMESFM_TRACING__SAMPLE_RATIO
  value: {{ .Values.observability.tracing.sampleRatio | quote }}
{{- end }}
{{- if .Values.observability.pyroscope.enabled }}
- name: PROM_TIMESFM_PROFILING__ENABLED
  value: "true"
- name: PROM_TIMESFM_PROFILING__SERVER_ADDRESS
  value: {{ .Values.observability.pyroscope.serverAddress | quote }}
{{- end }}
{{- with .Values.env }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{- define "prom-timesfm.targetsConfigMap" -}}
{{- if .Values.targets.configMap -}}
{{- .Values.targets.configMap -}}
{{- else -}}
{{- printf "%s-targets" (include "prom-timesfm.fullname" .) -}}
{{- end -}}
{{- end -}}
