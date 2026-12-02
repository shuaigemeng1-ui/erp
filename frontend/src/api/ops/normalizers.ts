import type { OpsMonitorComponent, OpsMonitorComponentStatus, OpsMonitoringOverall } from '@/types/ops'

const MONITOR_COMPONENT_LABELS: Record<string, string> = {
  identity_db: '身份库',
  business_db: '业务库',
  redis: 'Redis',
  worker: 'Worker',
  scheduler: '调度器',
  api: 'API',
  nginx: 'Nginx',
}

const MONITOR_COMPONENT_ALIASES: Record<string, string> = {
  identitydb: 'identity_db',
  identity: 'identity_db',
  center_db: 'identity_db',
  center: 'identity_db',
  auth_db: 'identity_db',
  businessdb: 'business_db',
  tenant_db: 'business_db',
  tenant: 'business_db',
  business: 'business_db',
  redis_cache: 'redis',
  cache: 'redis',
  celery_worker: 'worker',
  celery_scheduler: 'scheduler',
  beat: 'scheduler',
}

const MONITOR_OK_VALUES = new Set([
  'ok',
  'up',
  'healthy',
  'pass',
  'passed',
  'success',
  'succeeded',
  'running',
  'online',
  'active',
])
const MONITOR_NOT_APPLICABLE_VALUES = new Set([
  'not_applicable',
  'not-applicable',
  'n/a',
  'na',
  'not_configured',
  '不适用',
])
const MONITOR_DEGRADED_VALUES = new Set(['degraded', 'warning', 'warn', 'stale', 'partial', 'slow'])
const MONITOR_ERROR_VALUES = new Set([
  'error',
  'down',
  'failed',
  'fail',
  'unhealthy',
  'offline',
  'critical',
])

function monitorComponentKey(value: string): string {
  const normalized = value.trim().toLowerCase().replace(/[\s-]+/g, '_')
  return MONITOR_COMPONENT_ALIASES[normalized] ?? normalized
}

function toNullableNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === '') return null
  const parsed = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

function nullableString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null
}

function normalizeComponentStatusValue(value: unknown): OpsMonitorComponentStatus {
  const text = String(value ?? '').trim().toLowerCase()
  if (MONITOR_OK_VALUES.has(text)) return 'ok'
  if (MONITOR_NOT_APPLICABLE_VALUES.has(text)) return 'not_applicable'
  if (MONITOR_DEGRADED_VALUES.has(text)) return 'degraded'
  if (MONITOR_ERROR_VALUES.has(text)) return 'error'
  return 'unknown'
}

function componentFromRaw(raw: unknown, keyHint = ''): OpsMonitorComponent | null {
  if (typeof raw === 'string') {
    const key = monitorComponentKey(keyHint || raw)
    return {
      key: key || keyHint || raw,
      label: MONITOR_COMPONENT_LABELS[key] ?? (keyHint || raw),
      status: normalizeComponentStatusValue(raw),
      message: '',
      latency_ms: null,
      last_heartbeat_at: null,
      checked_at: null,
    }
  }
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const record = raw as Record<string, unknown>
  const keySource = String(record.key ?? record.name ?? keyHint ?? '').trim()
  const key = monitorComponentKey(keySource)
  const explicitLabel = typeof record.label === 'string' ? record.label.trim() : ''
  const message =
    typeof record.message === 'string'
      ? record.message
      : typeof record.detail === 'string'
        ? record.detail
        : ''
  const status =
    typeof record.ok === 'boolean'
      ? record.ok
        ? 'ok'
        : 'error'
      : normalizeComponentStatusValue(record.status)
  return {
    key: key || keySource,
    label: explicitLabel || MONITOR_COMPONENT_LABELS[key] || keySource || '-',
    status,
    message,
    latency_ms: toNullableNumber(record.latency_ms),
    last_heartbeat_at: nullableString(record.last_heartbeat_at),
    checked_at: nullableString(record.checked_at),
  }
}

/** 把 /overview（数组或对象）与 /status 的 components 统一为可渲染列表；缺失返回空数组。 */
export function normalizeMonitorComponents(raw: unknown): OpsMonitorComponent[] {
  if (!raw) return []
  if (Array.isArray(raw)) {
    return raw
      .map((item) => componentFromRaw(item))
      .filter((item): item is OpsMonitorComponent => item !== null)
  }
  if (typeof raw === 'object') {
    return Object.entries(raw as Record<string, unknown>)
      .map(([key, value]) => componentFromRaw(value, key))
      .filter((item): item is OpsMonitorComponent => item !== null)
  }
  return []
}

/** 整体状态：优先后端 overall，缺失时按分项推导。 */
export function normalizeMonitorOverall(
  raw: unknown,
  components: OpsMonitorComponent[] = [],
): OpsMonitoringOverall {
  const text = String(raw ?? '').trim().toLowerCase()
  if (['healthy', 'ok', 'up', 'good', 'normal'].includes(text)) return 'healthy'
  if (['degraded', 'warning', 'warn', 'stale', 'partial'].includes(text)) return 'degraded'
  if (['unhealthy', 'error', 'down', 'failed', 'critical', 'offline'].includes(text)) {
    return 'unhealthy'
  }
  if (components.some((item) => item.status === 'error')) return 'unhealthy'
  if (components.some((item) => item.status === 'degraded')) return 'degraded'
  if (
    components.length > 0 &&
    components.every((item) => item.status === 'ok' || item.status === 'not_applicable')
  ) {
    return 'healthy'
  }
  return 'unknown'
}
