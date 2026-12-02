import { API_BASE } from './http'

/** 平台 SSH WebSocket 关闭码对应的可读提示 */
export const SSH_WS_CLOSE_MESSAGES: Record<number, string> = {
  4401: '登录状态已失效，请重新登录平台控制台',
  4403: '无权打开该节点的 SSH 终端，或请求来源被拒绝',
  4404: '节点不存在或当前不可通过 SSH 访问',
  4409: 'SSH 主机指纹不匹配，连接已被拒绝。请核对服务器主机密钥，确认变更后在 SSH 配置中重置指纹。',
  4410: '空闲超时，SSH 连接已断开',
  4411: '会话或平台权限已失效，SSH 连接已断开',
  4428: '需要二次密码验证后才能打开终端',
}

/** 根据 API_BASE 推导 ws:/wss: WebSocket 地址，同时兼容相对路径与完整 URL。 */
export function buildWsUrl(path: string): string {
  const normalizedPath = path.startsWith('/') ? path : `/${path}`
  if (/^https?:\/\//i.test(API_BASE)) {
    const url = new URL(API_BASE)
    const wsProtocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
    const basePath = url.pathname.replace(/\/+$/, '')
    return `${wsProtocol}//${url.host}${basePath}${normalizedPath}`
  }
  if (/^wss?:\/\//i.test(API_BASE)) {
    return `${API_BASE.replace(/\/+$/, '')}${normalizedPath}`
  }
  const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const cleanBase = API_BASE.replace(/\/+$/, '')
  const basePath = cleanBase.startsWith('/') ? cleanBase : `/${cleanBase}`
  return `${wsProtocol}//${window.location.host}${basePath}${normalizedPath}`
}

export interface ManagedWebSocketOptions {
  path: string
  protocols?: string | string[]
  onOpen?: (event: Event, socket: WebSocket) => void
  onMessage?: (event: MessageEvent, socket: WebSocket) => void
  onError?: (event: Event, socket: WebSocket) => void
  onClose?: (event: CloseEvent, socket: WebSocket) => void
}

export interface ManagedWebSocket {
  readonly socket: WebSocket
  isOpen: () => boolean
  send: (data: string | ArrayBufferLike | Blob | ArrayBufferView) => boolean
  sendJson: (payload: unknown) => boolean
  close: (code?: number, reason?: string) => void
}

/** 创建带统一事件清理与安全发送封装的 WebSocket 连接。 */
export function createManagedWebSocket(options: ManagedWebSocketOptions): ManagedWebSocket {
  const socket = new WebSocket(buildWsUrl(options.path), options.protocols)
  let disposed = false

  socket.onopen = (event) => {
    if (!disposed) options.onOpen?.(event, socket)
  }
  socket.onmessage = (event) => {
    if (!disposed) options.onMessage?.(event, socket)
  }
  socket.onerror = (event) => {
    if (!disposed) options.onError?.(event, socket)
  }
  socket.onclose = (event) => {
    if (!disposed) options.onClose?.(event, socket)
  }

  function isOpen(): boolean {
    return !disposed && socket.readyState === WebSocket.OPEN
  }

  function send(data: string | ArrayBufferLike | Blob | ArrayBufferView): boolean {
    if (!isOpen()) return false
    socket.send(data)
    return true
  }

  function sendJson(payload: unknown): boolean {
    return send(JSON.stringify(payload))
  }

  function close(code?: number, reason?: string): void {
    if (disposed) return
    disposed = true
    socket.onopen = null
    socket.onmessage = null
    socket.onerror = null
    socket.onclose = null
    if (socket.readyState === WebSocket.CONNECTING || socket.readyState === WebSocket.OPEN) {
      socket.close(code, reason)
    }
  }

  return {
    socket,
    isOpen,
    send,
    sendJson,
    close,
  }
}
