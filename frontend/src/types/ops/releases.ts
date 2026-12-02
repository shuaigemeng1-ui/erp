import type { EntityId, PageParams } from '../common'

/** 发布版本状态（后端 draft/active/retired） */
export type OpsReleaseStatus = 'draft' | 'active' | 'retired'

/** 构建状态（发布可用性仍由 status 控制） */
export type OpsBuildStatus = 'built' | 'verified' | 'failed'

/** 运维任务类型（后端白名单） */
export type OpsJobType = 'deploy' | 'upgrade' | 'restart' | 'backup' | 'logs' | 'config'

/** 运维任务状态 */
export type OpsOperationStatus = 'pending' | 'leased' | 'running' | 'succeeded' | 'failed' | 'unknown'

/** 发布版本：GET /platform/releases 直接返回数组 */
export interface OpsRelease {
  id: EntityId
  version: string
  image_tag: string
  image_digest: string
  status: OpsReleaseStatus | string
  /** 完整 40/64 位 commit；旧记录为空串 */
  commit_sha?: string | null
  /** 构建配置摘要；旧记录为空串 */
  build_config_summary?: string | null
  /** 最低 Agent 协议版本；旧记录为 0 */
  min_agent_protocol?: number | null
  center_db_version?: string | null
  tenant_db_version?: string | null
  /** 是否允许旧应用兼容新库（回退兼容声明） */
  rollback_compatible?: boolean | null
  build_status?: OpsBuildStatus | string | null
  notes: string
  created_at?: string | null
}

export interface OpsReleaseCreatePayload {
  version: string
  /** 必填，40/64 位完整 Git commit */
  commit_sha: string
  image_tag?: string
  image_digest?: string
  status?: OpsReleaseStatus
  build_config_summary?: string
  min_agent_protocol?: number
  center_db_version?: string
  tenant_db_version?: string
  rollback_compatible?: boolean
  build_status?: OpsBuildStatus
  notes?: string
}

/** 回填旧发布版本：version/image 不可改，其余字段局部更新。 */
export interface OpsReleaseUpdatePayload {
  commit_sha?: string
  build_config_summary?: string
  min_agent_protocol?: number
  center_db_version?: string
  tenant_db_version?: string
  rollback_compatible?: boolean
  build_status?: OpsBuildStatus
  status?: OpsReleaseStatus
  notes?: string
}

/** 登记发布版本返回（后端现返回完整 ReleaseItem） */
export interface OpsReleaseCreateResult {
  id: EntityId
  version: string
}

export interface OpsOperationCheck {
  name: string
  ok: boolean
  value?: string
  message?: string
}

export interface OpsOperationStep {
  step_no: number
  name: string
  status: string
  message?: string
}

/** 运维任务项：GET /platform/operations 分页数据 */
export interface OpsOperation {
  id: EntityId
  instance_id: EntityId
  node_id?: EntityId | null
  job_type: OpsJobType | string
  status: OpsOperationStatus | string
  target_version: string
  /** 批次1新增字段，旧接口缺失 */
  actual_version?: string | null
  agent_version?: string | null
  agent_protocol_version?: number | null
  db_version?: string | null
  upgrade_status?: string | null
  attempt_id?: string | null
  lease_expires_at?: string | null
  last_heartbeat_at?: string | null
  event_seq?: number | null
  checks_status?: string | null
  checks?: OpsOperationCheck[] | null
  steps?: OpsOperationStep[] | null
  attempts: number
  error: string
  result: Record<string, unknown> | null
  created_at?: string | null
  started_at?: string | null
  finished_at?: string | null
}

export interface OpsOperationCreatePayload {
  job_type: OpsJobType
  target_version?: string
  payload?: Record<string, unknown>
  /** 留空时不下发，由后端生成幂等键。 */
  idempotency_key?: string
}

export interface OpsOperationQuery extends PageParams {
  instance_id?: EntityId
}

/** 备份阶段（本地生成/校验/异地上传/恢复验证） */
export interface OpsBackupStage {
  key?: string | null
  name?: string | null
  label?: string | null
  status?: string | null
  message?: string | null
  at?: string | null
  started_at?: string | null
  finished_at?: string | null
}

/** 记录隔离环境恢复演练结果请求体（POST /platform/backups/{backup_id}/restore-check） */
export interface OpsBackupRestoreCheckPayload {
  status: 'verified' | 'failed'
  notes?: string
}

/** 备份记录项：GET /platform/backups 分页数据 */
export interface OpsBackup {
  id: EntityId
  instance_id: EntityId
  status: string
  storage_key: string
  size_bytes: number
  started_at?: string | null
  finished_at?: string | null
  error: string
  /* 批次3：本地生成/校验/异地上传/恢复验证，旧后端缺失 */
  trigger?: string | null
  local_status?: string | null
  local_path?: string | null
  verified_at?: string | null
  checksum_status?: string | null
  checksum?: string | null
  offsite_status?: string | null
  offsite_key?: string | null
  offsite_bucket?: string | null
  encryption?: string | null
  restore_status?: string | null
  restore_verified_at?: string | null
  restore_notes?: string | null
  failure_reason?: string | null
  retention_until?: string | null
  encrypted?: boolean | null
  stages?: OpsBackupStage[] | null
}

export interface OpsBackupQuery extends PageParams {
  instance_id?: EntityId
}
