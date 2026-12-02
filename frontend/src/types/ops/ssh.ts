export interface OpsNodeSshConfig {
  host: string
  detected_host: string
  port: number
  username: string
  has_password: boolean
  host_configured?: boolean
  credentials_configured?: boolean
  /** SSH 主机指纹字段，旧后端缺失 */
  ssh_host_fingerprint?: string | null
  ssh_fingerprint_algorithm?: string | null
  ssh_host_fingerprint_verified_at?: string | null
  /** verified / unverified */
  fingerprint_status?: string | null
  /** 重置接口返回标记 */
  reset?: boolean
}

export interface OpsNodeSshConfigPayload {
  host: string
  port: number
  username?: string | null
  password?: string | null
  ssh_host_fingerprint?: string | null
}

export interface OpsNodeSshExecResult {
  output: string
  exit_status: number
  host: string
}

export interface OpsStepUpResult {
  verified?: boolean
  expires_in?: number
  expires_at?: string | null
}
