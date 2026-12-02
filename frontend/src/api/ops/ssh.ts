import { http } from '../http'
import { segment } from '../paths'
import type {
  OpsNodeSshConfig,
  OpsNodeSshConfigPayload,
  OpsNodeSshExecResult,
  OpsStepUpResult,
} from '@/types/ops'

export const opsSshApi = {
  stepUpAuth(password: string): Promise<OpsStepUpResult> {
    return http.post<OpsStepUpResult>('/platform/auth/step-up', { password })
  },

  nodeSshConfig(nodeId: string | number): Promise<OpsNodeSshConfig> {
    return http.get<OpsNodeSshConfig>(`/platform/nodes/${segment(nodeId)}/ssh`)
  },

  saveNodeSshConfig(
    nodeId: string | number,
    payload: OpsNodeSshConfigPayload,
  ): Promise<OpsNodeSshConfig> {
    return http.put<OpsNodeSshConfig>(`/platform/nodes/${segment(nodeId)}/ssh`, payload)
  },

  confirmNodeSshFingerprint(
    nodeId: string | number,
    fingerprint: string,
  ): Promise<OpsNodeSshConfig> {
    return http.post<OpsNodeSshConfig>(`/platform/nodes/${segment(nodeId)}/ssh/fingerprint/confirm`, {
      fingerprint,
    })
  },

  /** 管理员确认服务器变更后重置 SSH 主机指纹；必须显式 confirm=true。 */
  resetNodeSshFingerprint(nodeId: string | number): Promise<OpsNodeSshConfig> {
    return http.post<OpsNodeSshConfig>(`/platform/nodes/${segment(nodeId)}/ssh/fingerprint/reset`, {
      confirm: true,
    })
  },

  execNodeSsh(
    nodeId: string | number,
    command: string,
    confirmPassword?: string,
  ): Promise<OpsNodeSshExecResult> {
    const body: Record<string, unknown> = { command }
    if (confirmPassword) body.confirm_password = confirmPassword
    return http.post<OpsNodeSshExecResult>(`/platform/nodes/${segment(nodeId)}/ssh/exec`, body)
  },

  nodeSshWsPath(nodeId: string | number): string {
    return `/platform/nodes/${segment(nodeId)}/ssh/ws`
  },
}
