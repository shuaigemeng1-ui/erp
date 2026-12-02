<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { opsApi } from '@/api/ops'
import type { TagType } from '@/composables/useMonitoringOverview'
import type { OpsMaintenanceWindow } from '@/types/ops'
import { formatDateTime, textOrDash } from '@/utils/format'

const props = defineProps<{
  instanceId?: string | null
}>()

const emit = defineEmits<{
  changed: []
}>()

type MaintenanceWindowStatus = 'active' | 'upcoming' | 'past' | 'unknown'

const maintenanceWindows = ref<OpsMaintenanceWindow[]>([])
const maintenanceLoading = ref(false)
const maintenanceDialogVisible = ref(false)
const maintenanceSubmitting = ref(false)
const maintenanceWindowFormRef = ref<FormInstance>()
const maintenanceWindowForm = ref({
  starts_at: '',
  ends_at: '',
  reason: '',
})
const maintenanceRules: FormRules = {
  starts_at: [{ required: true, message: '请选择开始时间', trigger: 'change' }],
  ends_at: [{ required: true, message: '请选择结束时间', trigger: 'change' }],
}

function maintenanceWindowStatus(window: OpsMaintenanceWindow): MaintenanceWindowStatus {
  if (!window.starts_at || !window.ends_at) return 'unknown'
  const start = Date.parse(window.starts_at)
  const end = Date.parse(window.ends_at)
  if (!Number.isFinite(start) || !Number.isFinite(end)) return 'unknown'
  const now = Date.now()
  if (now < start) return 'upcoming'
  if (now <= end) return 'active'
  return 'past'
}

function maintenanceWindowStatusType(window: OpsMaintenanceWindow): TagType {
  const status = maintenanceWindowStatus(window)
  if (status === 'active') return 'warning'
  if (status === 'upcoming') return 'info'
  if (status === 'past') return 'success'
  return 'info'
}

function maintenanceWindowStatusText(window: OpsMaintenanceWindow): string {
  const status = maintenanceWindowStatus(window)
  if (status === 'active') return '进行中'
  if (status === 'upcoming') return '未开始'
  if (status === 'past') return '已结束'
  return '未知'
}

const activeMaintenanceWindow = computed(
  () =>
    maintenanceWindows.value.find((window) => maintenanceWindowStatus(window) === 'active') ?? null,
)

async function load(instanceId?: string | null): Promise<void> {
  const target = instanceId ?? props.instanceId
  if (!target) {
    maintenanceWindows.value = []
    return
  }
  maintenanceLoading.value = true
  try {
    maintenanceWindows.value = await opsApi.maintenanceWindows(target)
  } catch {
    maintenanceWindows.value = []
  } finally {
    maintenanceLoading.value = false
  }
}

function openCreate(): void {
  maintenanceWindowForm.value.starts_at = ''
  maintenanceWindowForm.value.ends_at = ''
  maintenanceWindowForm.value.reason = ''
  maintenanceDialogVisible.value = true
}

async function submitMaintenanceWindow(): Promise<void> {
  const target = props.instanceId
  const formInstance = maintenanceWindowFormRef.value
  if (!target || !formInstance) return
  const valid = await formInstance.validate().catch(() => false)
  if (!valid) return
  const start = Date.parse(maintenanceWindowForm.value.starts_at)
  const end = Date.parse(maintenanceWindowForm.value.ends_at)
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
    ElMessage.warning('结束时间必须晚于开始时间')
    return
  }
  maintenanceSubmitting.value = true
  try {
    await opsApi.createMaintenanceWindow(target, {
      starts_at: maintenanceWindowForm.value.starts_at,
      ends_at: maintenanceWindowForm.value.ends_at,
      reason: maintenanceWindowForm.value.reason.trim(),
    })
    ElMessage.success('维护窗口已创建')
    maintenanceDialogVisible.value = false
    await load(target)
    emit('changed')
  } finally {
    maintenanceSubmitting.value = false
  }
}

async function deleteMaintenanceWindow(window: OpsMaintenanceWindow): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除 ${formatDateTime(window.starts_at)} 至 ${formatDateTime(window.ends_at)} 的维护窗口？`,
      '删除维护窗口',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await opsApi.deleteMaintenanceWindow(window.id)
  ElMessage.success('维护窗口已删除')
  await load()
  emit('changed')
}

watch(
  () => props.instanceId,
  (id) => {
    void load(id)
  },
  { immediate: true },
)

defineExpose({ load })
</script>

<template>
  <div class="section-head">
    <span>
      维护窗口
      <span class="text-muted">（{{ maintenanceWindows.length }} 个）</span>
    </span>
    <div class="section-actions">
      <el-button size="small" :icon="Refresh" :loading="maintenanceLoading" @click="load()">
        刷新
      </el-button>
      <el-button type="primary" size="small" @click="openCreate">
        新建维护窗口
      </el-button>
    </div>
  </div>
  <el-alert
    v-if="activeMaintenanceWindow"
    class="maintenance-active-alert"
    type="warning"
    :closable="false"
    show-icon
    :title="`当前处于维护窗口${activeMaintenanceWindow.reason ? `：${activeMaintenanceWindow.reason}` : ''}（至 ${formatDateTime(activeMaintenanceWindow.ends_at)}）`"
  />
  <el-table
    v-loading="maintenanceLoading"
    :data="maintenanceWindows"
    border
    size="small"
    row-key="id"
    max-height="240"
  >
    <el-table-column label="开始时间" width="170">
      <template #default="{ row }">{{ formatDateTime(row.starts_at) }}</template>
    </el-table-column>
    <el-table-column label="结束时间" width="170">
      <template #default="{ row }">{{ formatDateTime(row.ends_at) }}</template>
    </el-table-column>
    <el-table-column label="状态" width="95">
      <template #default="{ row }">
        <el-tag
          :type="maintenanceWindowStatusType(row as OpsMaintenanceWindow)"
          size="small"
          disable-transitions
        >
          {{ maintenanceWindowStatusText(row as OpsMaintenanceWindow) }}
        </el-tag>
      </template>
    </el-table-column>
    <el-table-column label="原因" min-width="200" show-overflow-tooltip>
      <template #default="{ row }">{{ textOrDash(row.reason) }}</template>
    </el-table-column>
    <el-table-column label="操作" width="80" fixed="right">
      <template #default="{ row }">
        <el-button
          text
          type="danger"
          size="small"
          @click="deleteMaintenanceWindow(row as OpsMaintenanceWindow)"
        >
          删除
        </el-button>
      </template>
    </el-table-column>
    <template #empty>
      <el-empty description="暂无维护窗口" :image-size="60" />
    </template>
  </el-table>

  <el-dialog v-model="maintenanceDialogVisible" title="新建维护窗口" width="560px" destroy-on-close>
    <el-form
      ref="maintenanceWindowFormRef"
      :model="maintenanceWindowForm"
      :rules="maintenanceRules"
      label-width="90px"
    >
      <el-form-item label="开始时间" prop="starts_at">
        <el-date-picker
          v-model="maintenanceWindowForm.starts_at"
          type="datetime"
          format="YYYY-MM-DD HH:mm"
          value-format="YYYY-MM-DDTHH:mm:ssZ"
          placeholder="选择开始时间"
          style="width: 100%"
        />
      </el-form-item>
      <el-form-item label="结束时间" prop="ends_at">
        <el-date-picker
          v-model="maintenanceWindowForm.ends_at"
          type="datetime"
          format="YYYY-MM-DD HH:mm"
          value-format="YYYY-MM-DDTHH:mm:ssZ"
          placeholder="选择结束时间"
          style="width: 100%"
        />
      </el-form-item>
      <el-form-item label="维护原因">
        <el-input
          v-model="maintenanceWindowForm.reason"
          maxlength="255"
          placeholder="如 版本升级 / 数据库维护"
        />
      </el-form-item>
      <div class="form-tip">
        维护窗口内暂停告警邮件，告警列表会标记「维护中」；升级等变更任务不受影响。
      </div>
    </el-form>
    <template #footer>
      <el-button @click="maintenanceDialogVisible = false">取消</el-button>
      <el-button type="primary" :loading="maintenanceSubmitting" @click="submitMaintenanceWindow">
        保存
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 16px 0 8px;
  font-weight: 600;
}

.section-head .text-muted {
  font-weight: 400;
}

.section-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.maintenance-active-alert {
  margin-bottom: 8px;
}
</style>
