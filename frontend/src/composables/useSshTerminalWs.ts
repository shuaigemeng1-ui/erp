import { nextTick, onBeforeUnmount, ref, type Ref } from 'vue'
import { ElMessage } from 'element-plus'
import type { FitAddon } from '@xterm/addon-fit'
import type { Terminal } from '@xterm/xterm'
import { opsApi } from '@/api/ops'
import { createManagedWebSocket, SSH_WS_CLOSE_MESSAGES, type ManagedWebSocket } from '@/api/ws'
import type { OpsServerNode } from '@/types/ops'

export function useSshTerminalWs(options: {
  sshNode: Ref<OpsServerNode | null>
  terminalHost: Ref<HTMLDivElement | undefined>
  onStepUpRequired: (retry: () => Promise<void>) => void
  onFingerprintMismatch: (message: string) => void
}) {
  const terminalVisible = ref(false)
  const terminalFingerprintWarning = ref('')

  let term: Terminal | null = null
  let fitAddon: FitAddon | null = null
  let managedSocket: ManagedWebSocket | null = null
  let resizeListenerAttached = false

  function handleWindowResize(): void {
    fitAddon?.fit()
  }

  function sendTerminalSize(): void {
    if (!term || !managedSocket?.isOpen()) return
    managedSocket.sendJson({ type: 'resize', cols: term.cols, rows: term.rows })
  }

  function closeTerminal(): void {
    if (resizeListenerAttached) {
      window.removeEventListener('resize', handleWindowResize)
      resizeListenerAttached = false
    }
    if (managedSocket) {
      managedSocket.close()
      managedSocket = null
    }
    if (term) {
      term.dispose()
      term = null
    }
    fitAddon = null
  }

  async function openTerminal(): Promise<void> {
    if (!options.sshNode.value) return
    const nodeId = options.sshNode.value.id
    terminalVisible.value = true
    terminalFingerprintWarning.value = ''
    await nextTick()
    if (!options.terminalHost.value) return
    closeTerminal()

    const [{ Terminal: XTermTerminal }, { FitAddon: XTermFitAddon }] = await Promise.all([
      import('@xterm/xterm'),
      import('@xterm/addon-fit'),
      import('@xterm/xterm/css/xterm.css'),
    ])

    if (!terminalVisible.value || !options.terminalHost.value) return

    term = new XTermTerminal({
      cursorBlink: true,
      fontSize: 13,
      fontFamily: "Consolas, 'SFMono-Regular', Menlo, monospace",
      scrollback: 5000,
      theme: { background: '#1f2430', foreground: '#d8dee9', cursor: '#d8dee9' },
    })
    fitAddon = new XTermFitAddon()
    term.loadAddon(fitAddon)
    term.open(options.terminalHost.value)
    fitAddon.fit()
    window.addEventListener('resize', handleWindowResize)
    resizeListenerAttached = true
    term.writeln('正在连接 SSH ...')

    managedSocket = createManagedWebSocket({
      path: opsApi.nodeSshWsPath(nodeId),
      onOpen: () => {
        term?.clear()
        sendTerminalSize()
        term?.focus()
      },
      onMessage: (event) => {
        term?.write(String(event.data))
      },
      onError: () => {
        term?.writeln('\r\n[连接错误]')
      },
      onClose: (event) => {
        const knownMessage = SSH_WS_CLOSE_MESSAGES[event.code]
        if (event.code === 4428) {
          term?.writeln(`\r\n[${knownMessage}]`)
          terminalVisible.value = false
          closeTerminal()
          options.onStepUpRequired(() => openTerminal())
          return
        }
        if (event.code === 4409) {
          terminalFingerprintWarning.value = knownMessage
          options.onFingerprintMismatch(knownMessage)
          ElMessage.error('SSH 主机指纹不匹配，已拒绝连接')
          return
        }
        if (knownMessage) {
          term?.writeln(`\r\n[${knownMessage}]`)
          return
        }
        if (event.code !== 1000) {
          term?.writeln(`\r\n[连接已关闭 ${event.code}]`)
        }
      },
    })

    term.onData((data) => {
      managedSocket?.sendJson({ type: 'input', data })
    })
    term.onResize(sendTerminalSize)
  }

  onBeforeUnmount(() => {
    closeTerminal()
  })

  return {
    terminalVisible,
    terminalFingerprintWarning,
    openTerminal,
    closeTerminal,
  }
}
