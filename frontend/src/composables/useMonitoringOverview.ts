import { computed, ref, type Ref } from 'vue'
import { normalizeMonitorComponents, normalizeMonitorOverall, opsApi } from '@/api/ops'
import { textOrDash } from '@/utils/format'
import type { EntityId } from '@/types'
import type {
  OpsInstance,
  OpsMonitoringOverall,
  OpsMonitoringOverview,
  OpsMonitorComponent,
  OpsMonitorComponentStatus,
  OpsNodeMetric,
  OpsPerformanceRoute,
  OpsPerformanceSummary,
  OpsPublicProbeSummary,
} from '@/types/ops'

export type TagType = 'success' | 'warning' | 'info' | 'danger'

export function componentStatusType(status: OpsMonitorComponentStatus): TagType {
  if (status === 'ok') return 'success'
  if (status === 'degraded') return 'warning'
  if (status === 'error') return 'danger'
  return 'info'
}

export function componentStatusText(status: OpsMonitorComponentStatus): string {
  if (status === 'ok') return '正常'
  if (status === 'degraded') return '降级'
  if (status === 'error') return '异常'
  if (status === 'not_applicable') return '不适用'
  return '未知'
}

export function overallType(overall: OpsMonitoringOverall): TagType {
  if (overall === 'healthy') return 'success'
  if (overall === 'degraded') return 'warning'
  if (overall === 'unhealthy') return 'danger'
  return 'info'
}

export function overallText(overall: OpsMonitoringOverall): string {
  if (overall === 'healthy') return '健康'
  if (overall === 'degraded') return '降级'
  if (overall === 'unhealthy') return '异常'
  return '未知'
}

export function formatCount(value?: number | null): string {
  if (value === null || value === undefined) return '-'
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed.toLocaleString('zh-CN') : '-'
}

export function formatMs(value?: number | null, digits = 1): string {
  if (value === null || value === undefined) return '-'
  const parsed = Number(value)
  return Number.isFinite(parsed) ? `${parsed.toFixed(digits)} ms` : '-'
}

/** 5xx 比例后端按 0~1 返回；兼容个别接口直接给百分比。 */
export function formatRate(value?: number | null): string {
  if (value === null || value === undefined) return '-'
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) return '-'
  const percent = parsed <= 1 ? parsed * 100 : parsed
  return `${percent.toFixed(2)}%`
}

export function isHigh5xx(value?: number | null): boolean {
  const parsed = Number(value ?? 0)
  if (!Number.isFinite(parsed)) return false
  const ratio = parsed <= 1 ? parsed : parsed / 100
  return ratio > 0.01
}

export function formatThroughput(bytes?: number | null): string {
  const value = Number(bytes ?? 0)
  if (!Number.isFinite(value) || value <= 0) return '0 B/s'
  if (value < 1024) return `${value.toFixed(0)} B/s`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB/s`
  if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB/s`
  return `${(value / (1024 * 1024 * 1024)).toFixed(2)} GB/s`
}

export function performanceWindowText(performance: OpsPerformanceSummary | null): string {
  const seconds = Number(performance?.window_seconds ?? 0)
  if (!seconds) return '最近 5 分钟'
  if (seconds < 60) return `最近 ${seconds} 秒`
  if (seconds % 3600 === 0) return `最近 ${seconds / 3600} 小时`
  if (seconds % 60 === 0) return `最近 ${seconds / 60} 分钟`
  return `最近 ${seconds} 秒`
}

export function probeTargetText(target?: string | null): string {
  if (target === 'root') return '首页 /'
  if (target === 'api') return 'API /readyz'
  if (target === 'healthz') return '健康检查 /healthz'
  return textOrDash(target)
}

export function probeStatusType(probe: OpsPublicProbeSummary): TagType {
  if (probe.ok === true || probe.status === 'ok' || probe.status === 'up') return 'success'
  if (probe.ok === false || ['failed', 'error', 'down'].includes(probe.status ?? '')) return 'danger'
  return 'info'
}

export function probeStatusText(probe: OpsPublicProbeSummary): string {
  if (probe.ok === true || probe.status === 'ok' || probe.status === 'up') return '正常'
  if (probe.ok === false || ['failed', 'error', 'down'].includes(probe.status ?? '')) return '异常'
  return '未知'
}

export function performanceDegradedText(performance: OpsPerformanceSummary | null): string {
  return (
    performance?.degraded_reason ||
    'Redis 直方图暂不可用，当前数值可能来自本地样本或为 0。'
  )
}

export function probeLabel(probe: OpsPublicProbeSummary): string {
  const label = probeTargetText(probe.target)
  return probe.domain ? `${label} · ${probe.domain}` : label
}

const TELEMETRY_COMPONENT_LABELS: Record<string, string> = {
  identity_db: '身份库',
  business_db: '业务库',
  redis: 'Redis',
  worker: 'Worker',
  scheduler: '调度器',
  api: 'API',
  nginx: 'Nginx',
}

function telemetryComponentKey(name: string): string {
  const lowered = name.toLowerCase()
  if (lowered.includes('identity') || lowered.includes('center')) return 'identity_db'
  if (lowered.includes('tenant') || lowered.includes('business')) return 'business_db'
  if (lowered.includes('mysql') || lowered.includes('mariadb')) return 'business_db'
  if (lowered.includes('redis')) return 'redis'
  if (lowered.includes('worker')) return 'worker'
  if (lowered.includes('scheduler') || lowered.includes('beat')) return 'scheduler'
  if (lowered.includes('nginx')) return 'nginx'
  if (lowered.includes('api')) return 'api'
  return ''
}

function telemetryComponentStatus(state: string, health: string): OpsMonitorComponentStatus {
  if (health === 'unhealthy') return 'error'
  if (state === 'running') return 'ok'
  if (['exited', 'dead', 'removing'].includes(state)) return 'error'
  if (['paused', 'restarting', 'created'].includes(state)) return 'degraded'
  return 'unknown'
}

/** 旧后端没有监控接口时，按节点最新指标里的 Docker 容器状态推导分项。 */
export function deriveTelemetryComponents(metric?: OpsNodeMetric | null): OpsMonitorComponent[] {
  const services = metric?.services
  if (!services || typeof services !== 'object') return []
  const docker = (services as Record<string, unknown>).docker
  if (!docker || typeof docker !== 'object') return []
  const containers = (docker as Record<string, unknown>).containers
  if (!Array.isArray(containers)) return []
  const components: OpsMonitorComponent[] = []
  const seen = new Set<string>()
  for (const item of containers) {
    if (!item || typeof item !== 'object') continue
    const record = item as Record<string, unknown>
    const name = String(record.name ?? '').trim()
    if (!name) continue
    const key = telemetryComponentKey(name)
    if (!key || seen.has(key)) continue
    seen.add(key)
    const state = String(record.state ?? '').trim().toLowerCase()
    const health = String(record.health ?? '').trim().toLowerCase()
    components.push({
      key,
      label: TELEMETRY_COMPONENT_LABELS[key] ?? name,
      status: telemetryComponentStatus(state, health),
      message: `${name} · ${String(record.status ?? state ?? '').trim() || '状态未知'}`,
      latency_ms: null,
      last_heartbeat_at: null,
      checked_at: metric?.sampled_at ?? null,
    })
  }
  return components
}

export interface UseMonitoringOverviewOptions {
  instance?: Ref<OpsInstance | null>
  latestMetric?: Ref<OpsNodeMetric | null>
}

/** 共享监控总览与 HTTP 请求性能加载逻辑（支持实例级过滤与 Docker 推导回退）。 */
export function useMonitoringOverview(options: UseMonitoringOverviewOptions = {}) {
  const monitoringLoading = ref(false)
  const monitoringOverview = ref<OpsMonitoringOverview | null>(null)
  const httpMetrics = ref<OpsPerformanceSummary | null>(null)
  let requestSeq = 0

  const monitoringExplicitComponents = computed(() =>
    normalizeMonitorComponents(monitoringOverview.value?.components),
  )
  const monitoringInstanceComponents = computed(() =>
    normalizeMonitorComponents(options.instance?.value?.components),
  )
  const monitoringDerivedComponents = computed(() =>
    deriveTelemetryComponents(options.latestMetric?.value ?? null),
  )
  const monitoringComponents = computed<OpsMonitorComponent[]>(() => {
    if (monitoringExplicitComponents.value.length) return monitoringExplicitComponents.value
    if (monitoringInstanceComponents.value.length) return monitoringInstanceComponents.value
    return monitoringDerivedComponents.value
  })
  const monitoringDerived = computed(
    () =>
      monitoringExplicitComponents.value.length === 0 &&
      monitoringInstanceComponents.value.length === 0 &&
      monitoringDerivedComponents.value.length > 0,
  )
  const monitoringOverall = computed(() =>
    normalizeMonitorOverall(monitoringOverview.value?.overall, monitoringComponents.value),
  )
  const businessPerformance = computed<OpsPerformanceSummary | null>(
    () =>
      monitoringOverview.value?.business_requests ??
      httpMetrics.value ??
      monitoringOverview.value?.performance ??
      options.instance?.value?.performance ??
      null,
  )
  const publicProbes = computed(() => monitoringOverview.value?.public_probes ?? [])
  const monitoringCheckedAt = computed(
    () =>
      monitoringOverview.value?.checked_at ??
      monitoringOverview.value?.generated_at ??
      businessPerformance.value?.generated_at ??
      null,
  )
  const showMonitoring = computed(
    () =>
      monitoringComponents.value.length > 0 ||
      Boolean(businessPerformance.value) ||
      publicProbes.value.length > 0,
  )
  const performanceRoutes = computed<OpsPerformanceRoute[]>(() =>
    (businessPerformance.value?.routes ?? [])
      .slice()
      .sort((left, right) => (right.request_count ?? 0) - (left.request_count ?? 0))
      .slice(0, 10),
  )

  async function loadMonitoring(instanceId?: EntityId): Promise<void> {
    const seq = ++requestSeq
    monitoringLoading.value = true
    try {
      const [overview, metrics] = await Promise.all([
        opsApi.monitoringOverview(instanceId),
        opsApi.httpMetrics(300, true).catch(() => null),
      ])
      if (seq !== requestSeq) return
      monitoringOverview.value = overview
      httpMetrics.value = metrics
    } finally {
      if (seq === requestSeq) monitoringLoading.value = false
    }
  }

  function resetMonitoring(): void {
    requestSeq += 1
    monitoringOverview.value = null
    httpMetrics.value = null
    monitoringLoading.value = false
  }

  return {
    monitoringLoading,
    monitoringOverview,
    httpMetrics,
    monitoringComponents,
    monitoringDerived,
    monitoringOverall,
    businessPerformance,
    publicProbes,
    monitoringCheckedAt,
    showMonitoring,
    performanceRoutes,
    loadMonitoring,
    resetMonitoring,
  }
}
