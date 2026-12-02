<script setup lang="ts">
import type { TagType } from '@/composables/useMonitoringOverview'
import type { OpsNodeSshConfig, OpsServerNode } from '@/types/ops'
import { formatDateTime, textOrDash } from '@/utils/format'

defineProps<{
  sshNode: OpsServerNode | null
  sshLoading: boolean
  sshSaving: boolean
  sshRunning: boolean
  sshFingerprintConfirming: boolean
  sshFingerprintResetting: boolean
  sshConfig: OpsNodeSshConfig | null
  sshFingerprintWarning: string
  sshHost: string
  sshPort: number
  sshUsername: string
  sshPassword: string
  sshPinFingerprint: string
  sshCommand: string
  sshOutput: string
}>()

const emit = defineEmits<{
  'update:sshHost': [value: string]
  'update:sshPort': [value: number]
  'update:sshUsername': [value: string]
  'update:sshPassword': [value: string]
  'update:sshPinFingerprint': [value: string]
  'update:sshCommand': [value: string]
  save: []
  'confirm-fingerprint': []
  'reset-fingerprint': []
  'open-terminal': []
  'run-command': []
}>()

function sshFingerprintStatusType(status?: string | null): TagType {
  return status === 'verified' ? 'success' : 'warning'
}

function sshFingerprintStatusText(status?: string | null): string {
  if (status === 'verified') return '已验证'
  if (status === 'unverified') return '未验证'
  return textOrDash(status)
}
</script>

<template>
  <div v-loading="sshLoading">
    <el-alert
      v-if="sshFingerprintWarning"
      class="ssh-fingerprint-alert"
      type="error"
      :title="sshFingerprintWarning"
      :closable="false"
      show-icon
    />
    <el-descriptions v-if="sshConfig" :column="2" border size="small" class="ssh-fingerprint">
      <el-descriptions-item label="连接目标">
        <span class="mono">{{ textOrDash(sshConfig.host) }}</span>
      </el-descriptions-item>
      <el-descriptions-item label="探测 IP">
        <span class="mono">{{ textOrDash(sshConfig.detected_host) }}</span>
        <span class="form-tip">（仅展示，不用于连接）</span>
      </el-descriptions-item>
      <el-descriptions-item label="指纹状态">
        <el-tag
          v-if="sshConfig.fingerprint_status"
          :type="sshFingerprintStatusType(sshConfig.fingerprint_status)"
          size="small"
          disable-transitions
        >
          {{ sshFingerprintStatusText(sshConfig.fingerprint_status) }}
        </el-tag>
        <span v-else class="text-muted">-</span>
      </el-descriptions-item>
      <el-descriptions-item label="指纹确认时间">
        {{ formatDateTime(sshConfig.ssh_host_fingerprint_verified_at) }}
      </el-descriptions-item>
      <el-descriptions-item label="算法">
        {{ textOrDash(sshConfig.ssh_fingerprint_algorithm) }}
      </el-descriptions-item>
      <el-descriptions-item label="主机指纹" :span="2">
        <span v-if="sshConfig.ssh_host_fingerprint" class="ssh-fingerprint-value mono">
          {{ sshConfig.ssh_host_fingerprint }}
        </span>
        <span v-else class="text-muted">未记录（可预固定或首次成功连接后自动记录并验证）</span>
      </el-descriptions-item>
      <el-descriptions-item label="指纹操作" :span="2">
        <div class="fingerprint-actions">
          <el-button
            size="small"
            type="primary"
            :loading="sshFingerprintConfirming"
            @click="emit('confirm-fingerprint')"
          >
            确认主机指纹
          </el-button>
          <el-button
            size="small"
            type="warning"
            :loading="sshFingerprintResetting"
            :disabled="!sshConfig.ssh_host_fingerprint"
            @click="emit('reset-fingerprint')"
          >
            重置主机指纹
          </el-button>
        </div>
        <span class="form-tip">
          确认操作会固定核对后的主机指纹；重置后下次连接将重新记录，请先核对服务器密钥。
        </span>
      </el-descriptions-item>
    </el-descriptions>
    <el-form label-width="110px" size="small">
      <el-form-item label="SSH 地址">
        <el-input
          :model-value="sshHost"
          placeholder="留空表示禁用 SSH；不会自动使用 Agent 上报 IP"
          @update:model-value="emit('update:sshHost', $event)"
        />
      </el-form-item>
      <el-form-item label="端口">
        <el-input-number
          :model-value="sshPort"
          :min="1"
          :max="65535"
          controls-position="right"
          @update:model-value="emit('update:sshPort', Number($event || 22))"
        />
      </el-form-item>
      <el-form-item label="用户名">
        <el-input
          :model-value="sshUsername"
          autocomplete="off"
          @update:model-value="emit('update:sshUsername', $event)"
        />
      </el-form-item>
      <el-form-item label="密码">
        <el-input
          :model-value="sshPassword"
          type="password"
          show-password
          autocomplete="new-password"
          placeholder="留空表示不修改"
          @update:model-value="emit('update:sshPassword', $event)"
        />
      </el-form-item>
      <el-form-item label="预固定主机指纹">
        <el-input
          :model-value="sshPinFingerprint"
          class="mono-input"
          placeholder="可选：如 SHA256:...，保存时直接固定指纹"
          @update:model-value="emit('update:sshPinFingerprint', $event)"
        />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" :loading="sshSaving" @click="emit('save')">保存 SSH 配置</el-button>
        <el-button :disabled="!sshNode" @click="emit('open-terminal')">打开交互终端</el-button>
      </el-form-item>
    </el-form>
    <el-divider content-position="left">执行命令</el-divider>
    <el-input
      :model-value="sshCommand"
      type="textarea"
      :rows="3"
      placeholder="例如：df -h"
      @update:model-value="emit('update:sshCommand', $event)"
    />
    <div class="ssh-actions">
      <el-button
        type="primary"
        :loading="sshRunning"
        :disabled="!sshCommand.trim()"
        @click="emit('run-command')"
      >
        执行
      </el-button>
    </div>
    <pre class="ssh-output">{{ sshOutput || '命令输出会显示在这里' }}</pre>
  </div>
</template>

<style scoped>
.ssh-fingerprint-alert {
  margin-bottom: 12px;
}

.ssh-fingerprint {
  margin-bottom: 12px;
}

.ssh-fingerprint-value {
  display: block;
  overflow-wrap: anywhere;
  word-break: break-all;
  font-size: 12px;
}

.ssh-fingerprint .form-tip {
  display: block;
  margin-top: 4px;
}

.fingerprint-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.mono-input :deep(.el-input__inner) {
  font-family: Consolas, 'SFMono-Regular', Menlo, monospace;
}

.ssh-actions {
  margin: 10px 0;
}

.ssh-output {
  max-height: 320px;
  padding: 10px;
  overflow: auto;
  white-space: pre-wrap;
  background: #1f2430;
  color: #d8dee9;
  border-radius: 4px;
  font-family: Consolas, 'SFMono-Regular', Menlo, monospace;
  font-size: 12px;
}
</style>
