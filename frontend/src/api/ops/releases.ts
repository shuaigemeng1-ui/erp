import { http, requestPage } from '../http'
import { segment } from '../paths'
import type { EntityId, PagedData, QueryParams } from '@/types'
import type {
  OpsBackup,
  OpsBackupQuery,
  OpsBackupRestoreCheckPayload,
  OpsOperation,
  OpsOperationCreatePayload,
  OpsOperationQuery,
  OpsRelease,
  OpsReleaseCreatePayload,
  OpsReleaseUpdatePayload,
} from '@/types/ops'

export const opsReleasesApi = {
  /** 发布版本列表：后端 data 直接是数组。 */
  releases(): Promise<OpsRelease[]> {
    return http.get<OpsRelease[]>('/platform/releases')
  },

  createRelease(payload: OpsReleaseCreatePayload): Promise<OpsRelease> {
    return http.post<OpsRelease>('/platform/releases', payload)
  },

  /** 回填旧发布版本 commit/构建信息；version/image_* 不允许修改。 */
  updateRelease(releaseId: EntityId, payload: OpsReleaseUpdatePayload): Promise<OpsRelease> {
    return http.patch<OpsRelease>(`/platform/releases/${segment(releaseId)}`, payload)
  },

  operations(query: OpsOperationQuery = {}): Promise<PagedData<OpsOperation>> {
    return requestPage<OpsOperation>('/platform/operations', query as QueryParams)
  },

  /** 创建运维任务：idempotency_key 留空时不传，后端自动生成。 */
  retryOperation(operationId: EntityId): Promise<OpsOperation> {
    return http.post<OpsOperation>(`/platform/operations/${segment(operationId)}/retry`)
  },

  createOperation(instanceId: EntityId, payload: OpsOperationCreatePayload): Promise<OpsOperation> {
    const body: Record<string, unknown> = {
      job_type: payload.job_type,
      target_version: payload.target_version ?? '',
      payload: payload.payload ?? {},
    }
    const idempotencyKey = payload.idempotency_key?.trim()
    if (idempotencyKey) body.idempotency_key = idempotencyKey
    return http.post<OpsOperation>(`/platform/instances/${segment(instanceId)}/operations`, body)
  },

  backups(query: OpsBackupQuery = {}): Promise<PagedData<OpsBackup>> {
    return requestPage<OpsBackup>('/platform/backups', query as QueryParams)
  },

  restoreCheck(backupId: EntityId, payload: OpsBackupRestoreCheckPayload): Promise<OpsBackup> {
    return http.post<OpsBackup>(`/platform/backups/${segment(backupId)}/restore-check`, payload)
  },
}
