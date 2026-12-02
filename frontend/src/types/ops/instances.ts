import type { EntityId, PageParams } from '../common'
import type {
  OpsMonitorComponentRaw,
  OpsMonitoringOverview,
  OpsPerformanceSummary,
} from './monitoring'

/** 实例环境（后端仅接受 production/test） */
export type OpsEnvironment = 'production' | 'test'

/** 实例状态：待接入 / 运行中 / 已暂停 */
export type OpsInstanceStatus = 'pending' | 'active' | 'suspended'

/** 服务器节点状态 */
export type OpsNodeStatus = 'pending' | 'online' | 'offline' | 'unknown'

/** 创建实例时的租户下拉项（GET /platform/tenants） */
export interface OpsTenantOption {
  id: EntityId
  name: string
  code: string
}

export interface OpsInstance {
  id: EntityId
  tenant_id: EntityId
  tenant_name: string
  name: string
  domain: string
  environment: OpsEnvironment | string
  status: OpsInstanceStatus | string
  /** 批次2新增：共享中心 / 独立部署 */
  deployment_mode?: 'shared' | 'independent' | string | null
  /** 批次2新增迁移状态 */
  migration_status?: 'registered' | 'migrating' | 'migrated' | 'rollback' | string | null
  /** 后端派生只读：独立部署/迁移相关状态下拒绝中心写操作 */
  write_blocked?: boolean | null
  app_version: string
  /** 批次1新增发布/升级展示字段；旧接口可能缺失 */
  target_version?: string | null
  actual_version?: string | null
  agent_version?: string | null
  executor_version?: string | null
  db_version?: string | null
  upgrade_status?: string | null
  /** 批次3：实例详情可能内联监控分项/业务性能；缺失时回退监控总览接口或节点指标 */
  components?: OpsMonitorComponentRaw[] | Record<string, OpsMonitorComponentRaw | string> | null
  performance?: OpsPerformanceSummary | null
  monitoring?: OpsMonitoringOverview | null
  notes: string
  created_at?: string | null
  node_count: number
  online_node_count: number
  open_alert_count: number
  nodes?: OpsServerNode[]
}

/** 指标样本中的单块磁盘信息 */
export interface OpsMetricDisk {
  mount?: string | null
  percent?: number | null
  used_gb?: number | null
  total_gb?: number | null
  free_gb?: number | null
}

/** 节点指标样本（字段与后端 telemetry 响应一致） */
export interface OpsNodeMetric {
  sampled_at?: string | null
  received_at?: string | null
  cpu_percent: number
  load1: number
  load5: number
  load15: number
  memory_total_mb: number
  memory_used_mb: number
  memory_available_mb: number
  memory_percent: number
  swap_total_mb: number
  swap_used_mb: number
  disks: OpsMetricDisk[]
  /** 批次3：服务端按真实数据盘汇总（排除 /boot 等），旧样本缺失 */
  data_disk?: OpsMetricDisk | null
  network: Record<string, unknown>
  services: Record<string, unknown>
  public_ip?: string
}

export interface OpsServerNode {
  id: EntityId
  instance_id: EntityId
  tenant_id: EntityId
  node_uuid: string
  hostname: string
  os_name: string
  arch: string
  cpu_cores: number
  memory_total_mb: number
  disk_total_gb: number
  internal_ips: string[]
  configured_public_ip: string
  observed_public_ip: string
  /** SSH 指纹只读摘要（task-25） */
  ssh_host?: string | null
  ssh_host_fingerprint?: string | null
  ssh_fingerprint_algorithm?: string | null
  ssh_host_fingerprint_verified_at?: string | null
  agent_version: string
  app_version: string
  /** 节点实际上报的应用版本（批次1新增） */
  actual_version?: string | null
  executor_version?: string | null
  protocol_version?: number | null
  db_version?: string | null
  status: OpsNodeStatus | string
  enrolled_at?: string | null
  last_seen_at?: string | null
  last_metrics_at?: string | null
  latest_metric?: OpsNodeMetric | null
}

export interface OpsNodeEnrollment {
  node: OpsServerNode
  node_uuid: string
  enrollment_token: string
  expires_at: string
  expires_in: number
  install_command: string
}

export interface OpsInstanceCreatePayload {
  tenant_id: EntityId
  name: string
  domain: string
  environment: OpsEnvironment
  notes?: string
}

export interface OpsInstanceUpdatePayload {
  name?: string
  domain?: string
  status?: OpsInstanceStatus
  app_version?: string
  notes?: string
}

export interface OpsInstanceQuery extends PageParams {
  q?: string
  status?: string
  deployment_mode?: string
  migration_status?: string
}
