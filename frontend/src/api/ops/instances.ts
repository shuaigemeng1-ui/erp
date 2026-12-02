import { http, requestPage } from '../http'
import { segment } from '../paths'
import type { EntityId, PagedData, QueryParams } from '@/types'
import type {
  OpsInstance,
  OpsInstanceCreatePayload,
  OpsInstanceQuery,
  OpsInstanceUpdatePayload,
  OpsNodeEnrollment,
  OpsServerNode,
} from '@/types/ops'

export const opsInstancesApi = {
  instances(query: OpsInstanceQuery = {}): Promise<PagedData<OpsInstance>> {
    return requestPage<OpsInstance>('/platform/instances', query as QueryParams)
  },

  createInstance(payload: OpsInstanceCreatePayload): Promise<OpsInstance> {
    return http.post<OpsInstance>('/platform/instances', payload)
  },

  instance(instanceId: EntityId): Promise<OpsInstance> {
    return http.get<OpsInstance>(`/platform/instances/${segment(instanceId)}`)
  },

  updateInstance(instanceId: EntityId, payload: OpsInstanceUpdatePayload): Promise<OpsInstance> {
    return http.patch<OpsInstance>(`/platform/instances/${segment(instanceId)}`, payload)
  },

  nodes(instanceId: EntityId): Promise<OpsServerNode[]> {
    return http.get<OpsServerNode[]>(`/platform/instances/${segment(instanceId)}/nodes`)
  },

  /** 生成一次性接入令牌：明文 token 仅本次返回，后端 30 分钟过期。 */
  createNodeEnrollment(instanceId: EntityId): Promise<OpsNodeEnrollment> {
    return http.post<OpsNodeEnrollment>(`/platform/instances/${segment(instanceId)}/nodes`)
  },
}
