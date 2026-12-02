<script setup lang="ts">
import { computed } from 'vue'
import { ElMessage } from 'element-plus'
import { CopyDocument } from '@element-plus/icons-vue'
import IdCopy from '@/components/IdCopy.vue'
import type { OpsNodeEnrollment } from '@/types/ops'
import { formatDateTime } from '@/utils/format'

const props = defineProps<{
  visible: boolean
  enrollment: OpsNodeEnrollment | null
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
}>()

const enrollmentMinutes = computed(() => {
  const seconds = Number(props.enrollment?.expires_in ?? 0)
  return seconds > 0 ? Math.max(1, Math.ceil(seconds / 60)) : 30
})

async function copyText(value: string | null | undefined, label: string): Promise<void> {
  const text = (value ?? '').trim()
  if (!text) {
    ElMessage.warning(`暂无可复制的${label}`)
    return
  }
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      ElMessage.success(`${label}已复制`)
      return
    }
  } catch {
    // 非安全上下文继续走降级复制
  }
  try {
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'
    document.body.appendChild(textarea)
    textarea.focus()
    textarea.select()
    const copied = document.execCommand('copy')
    document.body.removeChild(textarea)
    if (copied) {
      ElMessage.success(`${label}已复制`)
      return
    }
  } catch {
    // 继续提示手动复制
  }
  ElMessage.warning('自动复制失败，请手动选择复制')
}
</script>

<template>
  <el-dialog
    :model-value="visible"
    title="服务器接入令牌"
    width="680px"
    destroy-on-close
    @update:model-value="emit('update:visible', $event)"
  >
    <template v-if="enrollment">
      <el-alert
        type="warning"
        :closable="false"
        show-icon
        title="令牌仅显示一次，请立即复制并妥善保管；有效期约 30 分钟，过期后需重新生成。"
      />
      <el-descriptions :column="1" border size="small" class="enrollment-detail">
        <el-descriptions-item label="节点 UUID">
          <IdCopy :id="enrollment.node_uuid" />
        </el-descriptions-item>
        <el-descriptions-item label="过期时间">
          {{ formatDateTime(enrollment.expires_at) }}（约 {{ enrollmentMinutes }} 分钟）
        </el-descriptions-item>
        <el-descriptions-item label="接入令牌">
          <div class="copy-row">
            <el-input :model-value="enrollment.enrollment_token" readonly class="copy-input" />
            <el-button :icon="CopyDocument" @click="copyText(enrollment.enrollment_token, '接入令牌')">
              复制
            </el-button>
          </div>
        </el-descriptions-item>
        <el-descriptions-item label="安装命令">
          <div class="install-command">{{ enrollment.install_command }}</div>
          <el-button
            :icon="CopyDocument"
            size="small"
            @click="copyText(enrollment.install_command, '安装命令')"
          >
            复制命令
          </el-button>
        </el-descriptions-item>
      </el-descriptions>
    </template>
    <template #footer>
      <el-button @click="emit('update:visible', false)">关闭</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.enrollment-detail {
  margin-top: 12px;
}

.copy-row {
  display: flex;
  width: 100%;
  gap: 8px;
}

.copy-input {
  flex: 1;
}

.install-command {
  width: 100%;
  margin-bottom: 8px;
  padding: 8px 10px;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  word-break: break-all;
  background: var(--el-fill-color-light);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;
  font-family: Consolas, 'SFMono-Regular', Menlo, monospace;
  font-size: 12px;
}
</style>
