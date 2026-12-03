import type { TagType } from '@/composables/useMonitoringOverview'
import { environmentLabels, labelOf } from '@/utils/dict'
import { textOrDash } from '@/utils/format'
import type { OpsInstance } from '@/types/ops'

export const DOMAIN_PATTERN =
  /^(?=.{1,255}$)(?!-)[a-zA-Z0-9-]{1,63}(?<!-)(\.(?!-)[a-zA-Z0-9-]{1,63}(?<!-))+$/

export function normalizeDomain(value: string): string {
  return value.trim().toLowerCase().replace(/\.$/, '')
}

export function environmentText(environment?: string | null): string {
  return labelOf(environmentLabels, environment)
}

export function instanceTagType(status?: string | null): TagType {
  if (status === 'active') return 'success'
  if (status === 'suspended') return 'warning'
  if (status === 'pending') return 'info'
  return 'danger'
}

export function instanceStatusText(status?: string | null): string {
  if (status === 'active') return '运行中'
  if (status === 'suspended') return '已暂停'
  if (status === 'pending') return '待接入'
  return textOrDash(status)
}

export function deploymentModeType(mode?: string | null): TagType {
  return mode === 'independent' ? 'success' : 'info'
}

export function deploymentModeText(mode?: string | null): string {
  if (mode === 'shared') return '共享中心'
  if (mode === 'independent') return '独立部署'
  return textOrDash(mode)
}

export function migrationStatusType(status?: string | null): TagType {
  if (status === 'migrating') return 'warning'
  if (status === 'migrated') return 'success'
  if (status === 'rollback') return 'danger'
  return 'info'
}

export function migrationStatusText(status?: string | null): string {
  if (status === 'registered') return '已登记'
  if (status === 'migrating') return '迁移中'
  if (status === 'migrated') return '已迁出'
  if (status === 'rollback') return '回滚'
  return textOrDash(status)
}

/** 迁移中/已迁出/回滚/独立部署均不允许旧中心写操作。 */
export function centerOperationsBlockedReason(instance: OpsInstance): string {
  if (instance.deployment_mode === 'independent') {
    return '实例为独立部署，请通过迁移流程操作'
  }
  if (instance.migration_status === 'migrating') return '实例迁移中，旧中心操作已暂停'
  if (instance.migration_status === 'migrated') return '实例已迁出到独立部署，旧中心操作不可用'
  if (instance.migration_status === 'rollback') return '实例处于迁移回滚状态，旧中心操作已暂停'
  if (instance.write_blocked) return '实例当前禁止旧中心写操作，请通过迁移流程处理'
  return ''
}

export function actualVersionFor(instance: OpsInstance): string {
  return textOrDash(instance.actual_version || instance.app_version)
}

export function isUpgradeInProgress(status?: string | null): boolean {
  return ['pending', 'building', 'maintenance', 'migrating', 'verifying'].includes(status ?? '')
}

export function upgradeStatusType(status?: string | null): TagType {
  if (status === 'succeeded') return 'success'
  if (status === 'pending') return 'info'
  if (status === 'failed') return 'danger'
  if (
    status === 'building' ||
    status === 'maintenance' ||
    status === 'migrating' ||
    status === 'verifying'
  ) {
    return 'warning'
  }
  return 'info'
}

export function upgradeStatusText(status?: string | null): string {
  if (status === 'pending') return '待升级'
  if (status === 'building') return '构建中'
  if (status === 'maintenance') return '维护中'
  if (status === 'migrating') return '迁移中'
  if (status === 'verifying') return '校验中'
  if (status === 'succeeded') return '已升级'
  if (status === 'failed') return '升级失败'
  if (status === 'unknown') return '未知'
  return textOrDash(status)
}

export function isFullCommit(commitSha?: string | null): boolean {
  return /^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$/.test((commitSha ?? '').trim())
}

const ALERT_TYPE_LABELS: Record<string, string> = {
  cpu_high: 'CPU 过高',
  memory_high: '内存过高',
  disk_high: '磁盘过高',
  agent_offline: 'Agent 离线',
  public_unreachable: '公网不可达',
  api_unreachable: 'API 不可达',
  cert_expiring: '证书即将过期',
  backup_overdue: '备份超期',
  webhook_e2e_p95_high: 'Webhook 端到端 P95 过高',
  webhook_pending_stale: 'Webhook 待刷新积压',
  webhook_refresh_dead: 'Webhook 刷新 dead',
  webhook_unroutable: 'Webhook unroutable',
  webhook_redis_publish_failed: 'Webhook Redis 发布失败',
}

export function alertSeverityType(severity?: string | null): TagType {
  return severity === 'critical' ? 'danger' : 'warning'
}

export function alertSeverityText(severity?: string | null): string {
  if (severity === 'critical') return '严重'
  if (severity === 'warning') return '警告'
  return textOrDash(severity)
}

export function alertStatusType(status?: string | null): TagType {
  if (status === 'resolved') return 'success'
  if (status === 'acknowledged') return 'warning'
  return 'danger'
}

export function alertStatusText(status?: string | null): string {
  if (status === 'open') return '未恢复'
  if (status === 'acknowledged') return '已确认'
  if (status === 'resolved') return '已恢复'
  return textOrDash(status)
}

export function alertTypeText(alertType?: string | null): string {
  if (!alertType) return '-'
  return ALERT_TYPE_LABELS[alertType] ?? alertType
}
