import { http, requestPage } from '../http'
import { segment } from '../paths'
import type { EntityId, PagedData, QueryParams } from '@/types'
import type {
  OpsAggregateResolution,
  OpsAlert,
  OpsAlertAckResult,
  OpsAlertQuery,
  OpsMaintenanceWindow,
  OpsMaintenanceWindowPayload,
  OpsMonitoringOverview,
  OpsNodeAggregates,
  OpsNodeMetrics,
  OpsPerformanceSummary,
  OpsProbeLatency,
  OpsProbeResult,
  OpsStatusBoard,
  OpsStatusRange,
  OpsWebhookMetrics,
} from '@/types/ops'

export const opsMonitoringApi = {
  probeNode(nodeId: EntityId): Promise<OpsProbeResult> {
    return http.post<OpsProbeResult>(`/platform/nodes/${segment(nodeId)}/probe`)
  },

  nodeMetrics(nodeId: EntityId, minutes = 60): Promise<OpsNodeMetrics> {
    return http.get<OpsNodeMetrics>(`/platform/nodes/${segment(nodeId)}/metrics`, { minutes })
  },

  /** 节点指标聚合趋势：5m 适合 1/24 小时，1h 适合 7/30 天。 */
  nodeAggregates(
    nodeId: EntityId,
    resolution: OpsAggregateResolution = '5m',
    hours = 24,
  ): Promise<OpsNodeAggregates> {
    return http.get<OpsNodeAggregates>(`/platform/nodes/${segment(nodeId)}/aggregates`, {
      resolution,
      hours,
    })
  },

  alerts(query: OpsAlertQuery = {}): Promise<PagedData<OpsAlert>> {
    return requestPage<OpsAlert>('/platform/alerts', query as QueryParams)
  },

  acknowledgeAlert(alertId: EntityId, note: string): Promise<OpsAlertAckResult> {
    return http.post<OpsAlertAckResult>(`/platform/alerts/${segment(alertId)}/ack`, { note })
  },

  /** 批次3：HTTP 请求性能（P95/P99/5xx）；window 60~86400 秒。 */
  httpMetrics(windowSeconds = 300, silent = false): Promise<OpsPerformanceSummary> {
    return http.get<OpsPerformanceSummary>(
      '/platform/metrics/http',
      { window_seconds: windowSeconds },
      { silent },
    )
  },

  /** 批次3：公网探测耗时曲线（root/healthz/api）。 */
  probeLatency(nodeId: EntityId, hours = 24, silent = false): Promise<OpsProbeLatency> {
    return http.get<OpsProbeLatency>(
      `/platform/nodes/${segment(nodeId)}/probe-latency`,
      { hours },
      { silent },
    )
  },

  /**
   * 批次3：监控总览。Lead 定稿为 /platform/monitoring/overview，
   * task-29 契约同时提供 /platform/monitoring/status；先取 overview，404 回退 status。
   * 旧后端两者都缺失时返回 null，页面按块隐藏。
   */
  async monitoringOverview(instanceId?: EntityId): Promise<OpsMonitoringOverview | null> {
    const query = instanceId ? { instance_id: instanceId } : undefined
    for (const path of ['/platform/monitoring/overview', '/platform/monitoring/status']) {
      try {
        const data = await http.get<OpsMonitoringOverview>(path, query, { silent: true })
        if (data) return data
      } catch {
        // 旧后端没有该接口，继续尝试兼容路径
      }
    }
    return null
  },

  /** 服务状态看板（可用性时间轴、Webhook 成功率与业务请求） */
  statusBoard(range: OpsStatusRange = '7d', silent = false): Promise<OpsStatusBoard> {
    return http.get<OpsStatusBoard>(
      '/platform/monitoring/status-board',
      { range },
      { silent },
    )
  },

  /** 实例维护窗口（现有接口）：兼容旧后端/空列表。 */
  async maintenanceWindows(instanceId: EntityId): Promise<OpsMaintenanceWindow[]> {
    const raw = await http.get<OpsMaintenanceWindow[] | { items?: OpsMaintenanceWindow[] }>(
      `/platform/instances/${segment(instanceId)}/maintenance-windows`,
    )
    return Array.isArray(raw) ? raw : (raw?.items ?? [])
  },

  createMaintenanceWindow(
    instanceId: EntityId,
    payload: OpsMaintenanceWindowPayload,
  ): Promise<OpsMaintenanceWindow> {
    return http.post<OpsMaintenanceWindow>(
      `/platform/instances/${segment(instanceId)}/maintenance-windows`,
      payload,
    )
  },

  deleteMaintenanceWindow(windowId: EntityId): Promise<{ deleted: boolean }> {
    return http.delete<{ deleted: boolean }>(`/platform/maintenance-windows/${segment(windowId)}`)
  },

  /** 批次4：Webhook 接收/待刷新/已写入 + Gateway/Redis 指标；只读。 */
  webhookMetrics(
    query: {
      window_seconds?: number
      tenant_id?: EntityId
      store_id?: EntityId
    } = {},
    silent = false,
  ): Promise<OpsWebhookMetrics> {
    return http.get<OpsWebhookMetrics>(
      '/platform/monitoring/webhooks',
      query as QueryParams,
      { silent },
    )
  },
}
