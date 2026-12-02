<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh, Search } from '@element-plus/icons-vue'
import { opsApi, type OpsBackup } from '@/api/ops'
import type { TagType } from '@/composables/useMonitoringOverview'
import { useTableQuery } from '@/composables/useTableQuery'
import PaginationBar from '@/components/PaginationBar.vue'
import IdCopy from '@/components/IdCopy.vue'
import { formatDateTime, stringOrUndefined, textOrDash } from '@/utils/format'
import type { OpsInstance } from '@/types/ops'

const BACKUP_STAGE_META: Array<{ key: string; label: string; fields: string[] }> = [
  { key: 'local', label: '本地生成', fields: ['local_status', 'local_generated_status', 'generate_status'] },
  { key: 'verify', label: '校验', fields: ['checksum_status', 'verify_status', 'checksum_verify_status'] },
  { key: 'offsite', label: '异地上传', fields: ['offsite_status', 'upload_status', 'remote_status'] },
  { key: 'restore', label: '恢复验证', fields: ['restore_status', 'restore_verify_status'] },
]

interface BackupStageView {
  key: string
  label: string
  status: string
  statusText: string
  message: string
  at?: string | null
}

const props = defineProps<{
  active: boolean
  instanceOptions: OpsInstance[]
  instanceOptionsLoading: boolean
}>()

const instanceNameMap = computed<Record<string, string>>(() => {
  const map: Record<string, string> = {}
  for (const instance of props.instanceOptions) map[instance.id] = instance.name
  return map
})

function instanceLabel(instance: OpsInstance): string {
  return instance.domain ? `${instance.name}（${instance.domain}）` : instance.name
}

function instanceName(instanceId?: string | null): string {
  if (!instanceId) return ''
  return instanceNameMap.value[instanceId] ?? ''
}

function backupStatusType(status?: string | null): TagType {
  if (status === 'succeeded') return 'success'
  if (status === 'running') return 'warning'
  if (status === 'failed') return 'danger'
  return 'info'
}

function backupStatusText(status?: string | null): string {
  if (status === 'succeeded') return '成功'
  if (status === 'running') return '执行中'
  if (status === 'failed') return '失败'
  return textOrDash(status)
}

function formatSize(bytes?: number | null): string {
  const value = Number(bytes ?? 0)
  if (!Number.isFinite(value) || value <= 0) return '-'
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`
  return `${(value / (1024 * 1024 * 1024)).toFixed(1)} GB`
}

function backupField(row: OpsBackup, field: string): string {
  const record = row as unknown as Record<string, unknown>
  const value = record[field]
  return typeof value === 'string' ? value.trim() : ''
}

function backupStageStatusText(status: string): string {
  const normalized = status.trim().toLowerCase()
  if (['succeeded', 'ok', 'success', 'passed'].includes(normalized)) return '成功'
  if (normalized === 'generated') return '已生成'
  if (normalized === 'verified') return '已校验'
  if (normalized === 'uploaded') return '已上传'
  if (normalized === 'restored') return '已恢复'
  if (normalized === 'not_tested') return '未验证'
  if (['running', 'uploading', 'verifying', 'processing'].includes(normalized)) return '进行中'
  if (['pending', 'queued'].includes(normalized)) return '待执行'
  if (['failed', 'error', 'fail'].includes(normalized)) return '失败'
  if (['skipped', 'disabled'].includes(normalized)) return '跳过'
  return status || '-'
}

function backupStageType(status: string): TagType {
  const normalized = status.trim().toLowerCase()
  if (
    ['succeeded', 'ok', 'success', 'passed', 'generated', 'verified', 'uploaded', 'restored'].includes(
      normalized,
    )
  ) {
    return 'success'
  }
  if (['running', 'uploading', 'verifying', 'processing', 'pending', 'queued'].includes(normalized)) {
    return 'warning'
  }
  if (['failed', 'error', 'fail'].includes(normalized)) return 'danger'
  return 'info'
}

function backupStages(row: OpsBackup): BackupStageView[] {
  const explicit = Array.isArray(row.stages) ? row.stages : []
  if (explicit.length) {
    return explicit.map((stage, index) => {
      const key = stage.key ?? stage.name ?? `stage-${index + 1}`
      const label = stage.label ?? stage.name ?? stage.key ?? `阶段 ${index + 1}`
      const status = stage.status ?? ''
      return {
        key: String(key),
        label: String(label),
        status,
        statusText: backupStageStatusText(status),
        message: stage.message ?? '',
        at: stage.at ?? stage.finished_at ?? stage.started_at ?? null,
      }
    })
  }
  const stages: BackupStageView[] = []
  for (const meta of BACKUP_STAGE_META) {
    const status = meta.fields.map((field) => backupField(row, field)).find(Boolean)
    if (!status) continue
    stages.push({
      key: meta.key,
      label: meta.label,
      status,
      statusText: backupStageStatusText(status),
      message: '',
    })
  }
  return stages
}

function backupFailureReason(row: OpsBackup): string {
  return row.failure_reason?.trim() || row.error?.trim() || ''
}

function backupEncryptionText(row: OpsBackup): string {
  const encryption = (row.encryption ?? '').trim()
  if (encryption) return encryption
  if (typeof row.encrypted === 'boolean') return row.encrypted ? '已加密' : '未加密'
  return '-'
}

/* ------------------------------ 备份列表 ------------------------------ */
const backupQuery = reactive({
  instance_id: '',
})

const {
  rows: backupRows,
  total: backupTotal,
  page: backupPage,
  pageSize: backupPageSize,
  loading: backupLoading,
  load: loadBackups,
  search: searchBackups,
  reload: reloadBackups,
  handlePageChange: handleBackupPageChange,
  handleSizeChange: handleBackupSizeChange,
} = useTableQuery<OpsBackup>(
  (params) =>
    opsApi.backups({
      page: params.page,
      page_size: params.page_size,
      instance_id: stringOrUndefined(backupQuery.instance_id),
    }),
  { immediate: false },
)

const initialized = ref(false)
watch(
  () => props.active,
  (isActive) => {
    if (isActive && !initialized.value) {
      initialized.value = true
      void loadBackups()
    }
  },
  { immediate: true },
)

/* ------------------------------ 备份详情与恢复演练记录 ------------------------------ */
const backupDetailVisible = ref(false)
const backupDetail = ref<OpsBackup | null>(null)

function openBackupDetail(row: OpsBackup): void {
  backupDetail.value = row
  backupDetailVisible.value = true
}

const restoreDialogVisible = ref(false)
const restoreTarget = ref<OpsBackup | null>(null)
const restoreSubmitting = ref(false)
const restoreForm = reactive({
  status: 'verified' as 'verified' | 'failed',
  notes: '',
})

function openRestoreCheck(row: OpsBackup): void {
  restoreTarget.value = row
  restoreForm.status = row.restore_status === 'failed' ? 'failed' : 'verified'
  restoreForm.notes = row.restore_notes ?? ''
  restoreDialogVisible.value = true
}

async function submitRestoreCheck(): Promise<void> {
  if (!restoreTarget.value) return
  restoreSubmitting.value = true
  try {
    const updated = await opsApi.restoreCheck(restoreTarget.value.id, {
      status: restoreForm.status,
      notes: restoreForm.notes.trim(),
    })
    ElMessage.success('恢复演练结果已记录')
    restoreDialogVisible.value = false
    if (backupDetail.value && backupDetail.value.id === updated.id) {
      backupDetail.value = updated
    }
    await reloadBackups()
  } finally {
    restoreSubmitting.value = false
  }
}

function reloadIfInitialized(): void {
  if (initialized.value) void reloadBackups()
}

defineExpose({ reloadIfInitialized })
</script>

<template>
  <el-card shadow="never" class="page-card">
    <div class="filter-bar">
      <el-select
        v-model="backupQuery.instance_id"
        placeholder="全部实例"
        clearable
        filterable
        :loading="instanceOptionsLoading"
        style="width: 260px"
        @change="searchBackups()"
      >
        <el-option
          v-for="instance in instanceOptions"
          :key="instance.id"
          :label="instanceLabel(instance)"
          :value="instance.id"
        />
      </el-select>
      <el-button type="primary" :icon="Search" @click="searchBackups()">查询</el-button>
      <div class="filter-spacer" />
      <span class="text-muted">共 {{ backupTotal }} 条</span>
      <el-button :icon="Refresh" @click="reloadBackups()">刷新</el-button>
    </div>

    <el-table v-loading="backupLoading" :data="backupRows" border size="small" row-key="id">
      <el-table-column label="ID" width="110">
        <template #default="{ row }"><IdCopy :id="row.id" /></template>
      </el-table-column>
      <el-table-column label="实例" min-width="160">
        <template #default="{ row }">
          <div>{{ instanceName(row.instance_id) || '-' }}</div>
          <IdCopy :id="row.instance_id" />
        </template>
      </el-table-column>
      <el-table-column label="状态" width="95">
        <template #default="{ row }">
          <el-tag :type="backupStatusType(row.status)" size="small" disable-transitions>
            {{ backupStatusText(row.status) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="备份阶段" min-width="300">
        <template #default="{ row }">
          <div v-if="backupStages(row as OpsBackup).length" class="backup-stages">
            <el-tag
              v-for="stage in backupStages(row as OpsBackup)"
              :key="stage.key"
              :type="backupStageType(stage.status)"
              size="small"
              disable-transitions
              :title="stage.message || ''"
            >
              {{ stage.label }} · {{ stage.statusText }}
            </el-tag>
          </div>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="存储键" min-width="240" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="mono">{{ textOrDash(row.storage_key) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="大小" width="100">
        <template #default="{ row }">{{ formatSize(row.size_bytes) }}</template>
      </el-table-column>
      <el-table-column label="开始时间" width="170">
        <template #default="{ row }">{{ formatDateTime(row.started_at) }}</template>
      </el-table-column>
      <el-table-column label="完成时间" width="170">
        <template #default="{ row }">{{ formatDateTime(row.finished_at) }}</template>
      </el-table-column>
      <el-table-column label="失败原因" min-width="200" show-overflow-tooltip>
        <template #default="{ row }">{{ textOrDash(backupFailureReason(row as OpsBackup)) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="160" fixed="right">
        <template #default="{ row }">
          <el-button
            text
            type="primary"
            size="small"
            @click="openBackupDetail(row as OpsBackup)"
          >
            详情
          </el-button>
          <el-button
            text
            type="warning"
            size="small"
            @click="openRestoreCheck(row as OpsBackup)"
          >
            恢复演练
          </el-button>
        </template>
      </el-table-column>
      <template #empty>
        <el-empty description="暂无备份记录，可新建 backup 运维任务" :image-size="72" />
      </template>
    </el-table>

    <PaginationBar
      :total="backupTotal"
      :page="backupPage"
      :page-size="backupPageSize"
      @page-change="handleBackupPageChange"
      @size-change="handleBackupSizeChange"
    />
  </el-card>

  <!-- 备份详情 -->
  <el-dialog v-model="backupDetailVisible" title="备份详情" width="760px" destroy-on-close>
    <template v-if="backupDetail">
      <el-descriptions :column="2" border size="small" class="detail-descriptions">
        <el-descriptions-item label="备份 ID">
          <IdCopy :id="backupDetail.id" />
        </el-descriptions-item>
        <el-descriptions-item label="实例">
          <div>{{ instanceName(backupDetail.instance_id) || '-' }}</div>
          <IdCopy :id="backupDetail.instance_id" />
        </el-descriptions-item>
        <el-descriptions-item label="状态">
          <el-tag :type="backupStatusType(backupDetail.status)" size="small" disable-transitions>
            {{ backupStatusText(backupDetail.status) }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="触发方式">
          {{ textOrDash(backupDetail.trigger) }}
        </el-descriptions-item>
        <el-descriptions-item label="大小">
          {{ formatSize(backupDetail.size_bytes) }}
        </el-descriptions-item>
        <el-descriptions-item label="开始时间">
          {{ formatDateTime(backupDetail.started_at) }}
        </el-descriptions-item>
        <el-descriptions-item label="完成时间">
          {{ formatDateTime(backupDetail.finished_at) }}
        </el-descriptions-item>
        <el-descriptions-item label="保留到期">
          {{ formatDateTime(backupDetail.retention_until) }}
        </el-descriptions-item>
        <el-descriptions-item label="加密">
          <span :class="backupEncryptionText(backupDetail) === '-' ? 'text-muted' : 'mono'">
            {{ backupEncryptionText(backupDetail) }}
          </span>
        </el-descriptions-item>
        <el-descriptions-item label="存储键" :span="2">
          <span class="mono">{{ textOrDash(backupDetail.storage_key) }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="本地路径" :span="2">
          <span class="mono">{{ textOrDash(backupDetail.local_path) }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="校验摘要" :span="2">
          <span class="mono">{{ textOrDash(backupDetail.checksum) }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="校验时间">
          {{ formatDateTime(backupDetail.verified_at) }}
        </el-descriptions-item>
        <el-descriptions-item label="异地存储桶">
          <span class="mono">{{ textOrDash(backupDetail.offsite_bucket) }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="异地备份键" :span="2">
          <span class="mono">{{ textOrDash(backupDetail.offsite_key) }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="恢复验证时间">
          {{ formatDateTime(backupDetail.restore_verified_at) }}
        </el-descriptions-item>
        <el-descriptions-item label="恢复说明">
          {{ textOrDash(backupDetail.restore_notes) }}
        </el-descriptions-item>
        <el-descriptions-item label="失败原因" :span="2">
          {{ textOrDash(backupFailureReason(backupDetail)) }}
        </el-descriptions-item>
      </el-descriptions>

      <div class="section-head">阶段状态</div>
      <el-table :data="backupStages(backupDetail)" border size="small">
        <el-table-column label="阶段" width="120">
          <template #default="{ row }">{{ row.label }}</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="backupStageType(row.status)" size="small" disable-transitions>
              {{ row.statusText }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="时间" width="170">
          <template #default="{ row }">{{ formatDateTime(row.at) }}</template>
        </el-table-column>
        <el-table-column label="说明" min-width="220">
          <template #default="{ row }">{{ textOrDash(row.message) }}</template>
        </el-table-column>
        <template #empty>
          <el-empty description="旧备份记录未返回分阶段状态" :image-size="60" />
        </template>
      </el-table>
    </template>
    <template #footer>
      <el-button v-if="backupDetail" type="warning" @click="openRestoreCheck(backupDetail)">
        记录恢复演练
      </el-button>
      <el-button @click="backupDetailVisible = false">关闭</el-button>
    </template>
  </el-dialog>

  <!-- 记录隔离环境恢复演练结果 -->
  <el-dialog v-model="restoreDialogVisible" title="记录恢复演练结果" width="520px" destroy-on-close>
    <el-form label-width="96px">
      <el-form-item v-if="restoreTarget" label="备份 ID">
        <IdCopy :id="restoreTarget.id" />
      </el-form-item>
      <el-form-item label="演练结果">
        <el-radio-group v-model="restoreForm.status">
          <el-radio value="verified">验证通过</el-radio>
          <el-radio value="failed">验证失败</el-radio>
        </el-radio-group>
      </el-form-item>
      <el-form-item label="演练说明">
        <el-input
          v-model="restoreForm.notes"
          type="textarea"
          :rows="3"
          maxlength="500"
          show-word-limit
          placeholder="填写隔离环境恢复演练结论/证据摘要（脱敏，不含凭据）"
        />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="restoreDialogVisible = false">取消</el-button>
      <el-button type="primary" :loading="restoreSubmitting" @click="submitRestoreCheck">
        保存记录
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.filter-spacer {
  flex: 1;
}

.section-head {
  margin: 14px 0 8px;
  font-weight: 600;
}

.backup-stages {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}
</style>
