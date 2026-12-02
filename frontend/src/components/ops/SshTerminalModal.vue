<script setup lang="ts">
import { ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { isApiError } from '@/api/http'
import { opsApi } from '@/api/ops'
import { useSshTerminalWs } from '@/composables/useSshTerminalWs'
import SshConfigPanel from './SshConfigPanel.vue'
import type { OpsNodeSshConfig, OpsNodeSshConfigPayload, OpsServerNode } from '@/types/ops'

const sshVisible = ref(false)
const sshNode = ref<OpsServerNode | null>(null)
const sshLoading = ref(false)
const sshSaving = ref(false)
const sshRunning = ref(false)
const sshFingerprintConfirming = ref(false)
const sshFingerprintResetting = ref(false)
const sshConfig = ref<OpsNodeSshConfig | null>(null)
const sshFingerprintWarning = ref('')
const mismatchActualFingerprint = ref('')

const sshHost = ref('')
const sshPort = ref(22)
const sshUsername = ref('')
const sshPassword = ref('')
const sshPinFingerprint = ref('')
const sshCommand = ref('')
const sshOutput = ref('')

const stepUpVisible = ref(false)
const stepUpPassword = ref('')
const stepUpSubmitting = ref(false)
let pendingStepUpAction: ((password: string) => Promise<void> | void) | null = null

function isStepUpRequiredError(error: unknown): boolean {
  return isApiError(error) && error.code === 'STEP_UP_REQUIRED'
}

function promptStepUp(retry: (password: string) => Promise<void> | void): void {
  pendingStepUpAction = retry
  stepUpPassword.value = ''
  stepUpVisible.value = true
}

function cancelStepUp(): void {
  stepUpVisible.value = false
  stepUpPassword.value = ''
  pendingStepUpAction = null
}

async function submitStepUp(): Promise<void> {
  const password = stepUpPassword.value
  if (!password) {
    ElMessage.warning('请输入当前登录密码')
    return
  }
  stepUpSubmitting.value = true
  try {
    await opsApi.stepUpAuth(password)
    const retry = pendingStepUpAction
    stepUpVisible.value = false
    stepUpPassword.value = ''
    pendingStepUpAction = null
    ElMessage.success('二次验证已通过')
    if (retry) await retry(password)
  } finally {
    stepUpSubmitting.value = false
  }
}

const terminalHost = ref<HTMLDivElement>()

const {
  terminalVisible,
  terminalFingerprintWarning,
  openTerminal,
  closeTerminal,
} = useSshTerminalWs({
  sshNode,
  terminalHost,
  onStepUpRequired: (retry) => promptStepUp(() => retry()),
  onFingerprintMismatch: (message) => {
    sshFingerprintWarning.value = message
  },
})

function fingerprintWarningFromError(error: unknown): string {
  if (!isApiError(error)) return ''
  const details =
    error.details && typeof error.details === 'object'
      ? (error.details as Record<string, unknown>)
      : null
  if (details?.reason !== 'fingerprint_mismatch') return ''
  const expected = typeof details.expected === 'string' ? details.expected : '-'
  const actual = typeof details.actual === 'string' ? details.actual : '-'
  const algorithm = typeof details.algorithm === 'string' ? details.algorithm : '-'
  if (typeof details.actual === 'string' && details.actual.trim()) {
    mismatchActualFingerprint.value = details.actual.trim()
  }
  return `SSH 主机指纹不匹配（${algorithm}）：预期 ${expected}，实际 ${actual}。如确认服务器已变更，请核对后确认或重置指纹。`
}

async function open(node: OpsServerNode): Promise<void> {
  sshNode.value = node
  sshVisible.value = true
  sshLoading.value = true
  sshOutput.value = ''
  sshCommand.value = ''
  sshConfig.value = null
  sshFingerprintWarning.value = ''
  terminalFingerprintWarning.value = ''
  mismatchActualFingerprint.value = ''
  sshHost.value = ''
  sshPort.value = 22
  sshUsername.value = ''
  sshPassword.value = ''
  sshPinFingerprint.value = ''
  try {
    const config = await opsApi.nodeSshConfig(node.id)
    sshConfig.value = config
    sshHost.value = config.host || ''
    sshPort.value = Number(config.port || 22)
    sshUsername.value = config.username || ''
  } catch {
    // 统一请求层已经展示错误
  } finally {
    sshLoading.value = false
  }
}

async function saveSsh(): Promise<void> {
  if (!sshNode.value) return
  sshSaving.value = true
  try {
    const payload: OpsNodeSshConfigPayload = {
      host: sshHost.value.trim(),
      port: Number(sshPort.value || 22),
      username: sshUsername.value.trim(),
      password: sshPassword.value ? sshPassword.value : undefined,
    }
    const pinnedFingerprint = sshPinFingerprint.value.trim()
    if (pinnedFingerprint) {
      payload.ssh_host_fingerprint = pinnedFingerprint
    }
    const config = await opsApi.saveNodeSshConfig(sshNode.value.id, payload)
    sshConfig.value = config
    sshHost.value = config.host || ''
    sshPassword.value = ''
    sshPinFingerprint.value = ''
    sshFingerprintWarning.value = ''
    mismatchActualFingerprint.value = ''
    ElMessage.success(config.has_password ? 'SSH 配置已保存' : 'SSH 配置已保存，但密码为空')
  } catch (error) {
    if (isStepUpRequiredError(error)) {
      promptStepUp(() => saveSsh())
    }
  } finally {
    sshSaving.value = false
  }
}

async function confirmSshFingerprint(explicitFingerprint?: string): Promise<void> {
  if (!sshNode.value) return
  let targetFingerprint = (
    explicitFingerprint ??
    (sshPinFingerprint.value.trim() ||
      mismatchActualFingerprint.value ||
      sshConfig.value?.ssh_host_fingerprint ||
      '')
  ).trim()

  if (!targetFingerprint) {
    try {
      const promptResult = await ElMessageBox.prompt(
        '请输入从服务器核对后的 SSH 主机指纹（例如 SHA256:...）',
        '确认 SSH 主机指纹',
        {
          confirmButtonText: '确认固定',
          cancelButtonText: '取消',
          inputPlaceholder: 'SHA256:...',
          inputValidator: (value) => (value && value.trim() ? true : '请输入主机指纹'),
        },
      )
      targetFingerprint = promptResult.value.trim()
    } catch {
      return
    }
  }

  sshFingerprintConfirming.value = true
  try {
    const config = await opsApi.confirmNodeSshFingerprint(sshNode.value.id, targetFingerprint)
    sshConfig.value = config
    sshPinFingerprint.value = ''
    sshFingerprintWarning.value = ''
    terminalFingerprintWarning.value = ''
    mismatchActualFingerprint.value = ''
    ElMessage.success('SSH 主机指纹已确认')
  } catch (error) {
    if (isStepUpRequiredError(error)) {
      promptStepUp(() => confirmSshFingerprint(targetFingerprint))
    }
  } finally {
    sshFingerprintConfirming.value = false
  }
}

async function resetSshFingerprint(): Promise<void> {
  if (!sshNode.value) return
  try {
    await ElMessageBox.confirm(
      '重置后下次成功连接会重新记录主机指纹。请确认已核对服务器主机密钥变更，避免中间人风险。',
      '重置 SSH 主机指纹',
      { type: 'warning', confirmButtonText: '确认重置', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  sshFingerprintResetting.value = true
  try {
    const config = await opsApi.resetNodeSshFingerprint(sshNode.value.id)
    sshConfig.value = config
    sshFingerprintWarning.value = ''
    terminalFingerprintWarning.value = ''
    mismatchActualFingerprint.value = ''
    ElMessage.success('SSH 主机指纹已重置')
  } catch (error) {
    if (isStepUpRequiredError(error)) {
      promptStepUp(async () => {
        if (!sshNode.value) return
        sshFingerprintResetting.value = true
        try {
          const config = await opsApi.resetNodeSshFingerprint(sshNode.value.id)
          sshConfig.value = config
          sshFingerprintWarning.value = ''
          terminalFingerprintWarning.value = ''
          mismatchActualFingerprint.value = ''
          ElMessage.success('SSH 主机指纹已重置')
        } finally {
          sshFingerprintResetting.value = false
        }
      })
    }
  } finally {
    sshFingerprintResetting.value = false
  }
}

async function runSsh(confirmPassword?: string): Promise<void> {
  if (!sshNode.value || !sshCommand.value.trim()) return
  const command = sshCommand.value.trim()
  sshRunning.value = true
  sshOutput.value = ''
  try {
    const result = await opsApi.execNodeSsh(sshNode.value.id, command, confirmPassword)
    sshOutput.value = `$ ${command}\n${result.output}\n[exit ${result.exit_status}]`
  } catch (error) {
    if (isStepUpRequiredError(error)) {
      promptStepUp((password) => runSsh(password))
      return
    }
    const warning = fingerprintWarningFromError(error)
    if (warning) sshFingerprintWarning.value = warning
  } finally {
    sshRunning.value = false
  }
}

defineExpose({ open })
</script>

<template>
  <el-dialog
    v-model="sshVisible"
    :title="`SSH · ${sshNode?.hostname || sshNode?.node_uuid || ''}`"
    width="760px"
    destroy-on-close
  >
    <SshConfigPanel
      v-model:ssh-host="sshHost"
      v-model:ssh-port="sshPort"
      v-model:ssh-username="sshUsername"
      v-model:ssh-password="sshPassword"
      v-model:ssh-pin-fingerprint="sshPinFingerprint"
      v-model:ssh-command="sshCommand"
      :ssh-node="sshNode"
      :ssh-loading="sshLoading"
      :ssh-saving="sshSaving"
      :ssh-running="sshRunning"
      :ssh-fingerprint-confirming="sshFingerprintConfirming"
      :ssh-fingerprint-resetting="sshFingerprintResetting"
      :ssh-config="sshConfig"
      :ssh-fingerprint-warning="sshFingerprintWarning"
      :ssh-output="sshOutput"
      @save="saveSsh"
      @confirm-fingerprint="confirmSshFingerprint()"
      @reset-fingerprint="resetSshFingerprint"
      @open-terminal="openTerminal"
      @run-command="runSsh()"
    />
  </el-dialog>

  <el-dialog
    v-model="terminalVisible"
    :title="`SSH 终端 · ${sshNode?.hostname || sshNode?.node_uuid || ''}`"
    width="92vw"
    top="3vh"
    destroy-on-close
    @closed="closeTerminal"
  >
    <el-alert
      v-if="terminalFingerprintWarning"
      class="ssh-fingerprint-alert"
      type="error"
      :title="terminalFingerprintWarning"
      :closable="false"
      show-icon
    />
    <div ref="terminalHost" class="ssh-terminal" />
  </el-dialog>

  <el-dialog
    v-model="stepUpVisible"
    title="二次密码验证"
    width="420px"
    destroy-on-close
    @close="cancelStepUp"
  >
    <el-alert
      type="warning"
      :closable="false"
      show-icon
      title="当前操作涉及 SSH 高敏访问，请输入平台账号当前密码完成二次验证。"
      class="step-up-alert"
    />
    <el-form label-position="top" @submit.prevent="submitStepUp">
      <el-form-item label="登录密码">
        <el-input
          v-model="stepUpPassword"
          type="password"
          show-password
          autocomplete="current-password"
          placeholder="请输入当前登录密码"
          @keyup.enter="submitStepUp"
        />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="cancelStepUp">取消</el-button>
      <el-button type="primary" :loading="stepUpSubmitting" @click="submitStepUp">
        验证并继续
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.ssh-fingerprint-alert {
  margin-bottom: 12px;
}

.ssh-terminal {
  width: 100%;
  height: 72vh;
  padding: 8px;
  background: #1f2430;
  border-radius: 4px;
}

.ssh-terminal :deep(.xterm) {
  height: 100%;
}

.step-up-alert {
  margin-bottom: 12px;
}
</style>
