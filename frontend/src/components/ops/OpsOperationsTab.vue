<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Plus, Refresh, Search } from '@element-plus/icons-vue'
import { opsApi, type OpsJobType, type OpsOperation } from '@/api/ops'
import type { TagType } from '@/composables/useMonitoringOverview'
import { useTableQuery } from '@/composables/useTableQuery'
import PaginationBar from '@/components/PaginationBar.vue'
import IdCopy from '@/components/IdCopy.vue'
import { formatDateTime, parseJsonObject, stringOrUndefined, textOrDash } from '@/utils/format'
import type { OpsInstance } from '@/types/ops'

const JOB_TYPE_LABELS: Record<string, string> = {
  deploy: '部署',
  upgrade: '升级',
  restart: '重启服务',
  backup: '备份',
  logs: '查看日志',
  config: '更新配置',
}

const JOB_TYPE_OPTIONS: Array<{ value: OpsJobType; label: string }> = [
  { value: 'deploy', label: '部署（拉取镜像并更新服务）' },
  { value: 'upgrade', label: '升级（拉取镜像并更新服务）' },
  { value: 'restart', label: '重启服务' },
  { value: 'backup', label: '备份' },
  { value: 'logs', label: '查看日志' },
  { value: 'config', label: '更新配置' },
]

const DEFAULT_JOB_PAYLOADS: Record<string, string> = {
  restart: '{"service":"api"}',
  logs: '{"service":"api","tail":200}',
  backup: '{}',
}

const JOB_PAYLOAD_TIPS: Record<string, string> = {
  deploy: '参数可留空；任务会拉取镜像并更新 compose 服务，目标版本用于登记发布版本号。',
  upgrade: '参数可留空；任务会拉取镜像并更新 compose 服务，目标版本用于登记发布版本号。',
  restart: '参数示例：{"service":"api"}；service 仅支持 api / worker / scheduler / nginx。',
  backup: '参数可留空；任务执行部署目录内固定的 backup.sh，完成后生成备份记录。',
  logs: '参数示例：{"service":"api","tail":200}；tail 取 10-500，后端会脱敏输出。',
  config: '参数为配置键值 JSON 对象，留空表示不下发配置变更。',
}

function defaultJobPayload(jobType: string): string {
  return DEFAULT_JOB_PAYLOADS[jobType] ?? '{}'
}

const props = defineProps<{
  active: boolean
  instanceOptions: OpsInstance[]
  instanceOptionsLoading: boolean
}>()

const emit = defineEmits<{
  'ensure-instances': []
  'backup-created': []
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

function operationStatusType(status?: string | null): TagType {
  if (status === 'succeeded') return 'success'
  if (status === 'leased' || status === 'running') return 'warning'
  if (status === 'failed') return 'danger'
  return 'info'
}

function operationStatusText(status?: string | null): string {
  if (status === 'pending') return '待执行'
  if (status === 'leased') return '已下发'
  if (status === 'running') return '执行中'
  if (status === 'succeeded') return '成功'
  if (status === 'failed') return '失败'
  if (status === 'unknown') return '未知'
  return textOrDash(status)
}

function jobTypeText(jobType?: string | null): string {
  if (!jobType) return '-'
  return JOB_TYPE_LABELS[jobType] ?? jobType
}

const operationQuery = reactive({
  instance_id: '',
})

const {
  rows: operationRows,
  total: operationTotal,
  page: operationPage,
  pageSize: operationPageSize,
  loading: operationLoading,
  load: loadOperations,
  search: searchOperations,
  reload: reloadOperations,
  handlePageChange: handleOperationPageChange,
  handleSizeChange: handleOperationSizeChange,
} = useTableQuery<OpsOperation>(
  (params) =>
    opsApi.operations({
      page: params.page,
      page_size: params.page_size,
      instance_id: stringOrUndefined(operationQuery.instance_id),
    }),
  { immediate: false },
)

const initialized = ref(false)
watch(
  () => props.active,
  (isActive) => {
    if (isActive && !initialized.value) {
      initialized.value = true
      void loadOperations()
    }
  },
  { immediate: true },
)

const operationDialogVisible = ref(false)
const operationSubmitting = ref(false)
const operationFormRef = ref<FormInstance>()
const operationForm = reactive({
  instance_id: '',
  job_type: 'restart' as OpsJobType,
  target_version: '',
  payload: defaultJobPayload('restart'),
})
const operationRules: FormRules = {
  instance_id: [{ required: true, message: '请选择实例', trigger: 'change' }],
  job_type: [{ required: true, message: '请选择任务类型', trigger: 'change' }],
}
const operationPayloadTip = computed(
  () => JOB_PAYLOAD_TIPS[operationForm.job_type] ?? '请输入 JSON 对象，留空表示无参数。',
)

async function retryOperation(row: OpsOperation): Promise<void> {
  await opsApi.retryOperation(row.id)
  ElMessage.success('已创建重试任务')
  searchOperations()
}

function openOperationCreate(): void {
  operationForm.instance_id = operationQuery.instance_id
  operationForm.job_type = 'restart'
  operationForm.target_version = ''
  operationForm.payload = defaultJobPayload('restart')
  operationDialogVisible.value = true
  if (!props.instanceOptions.length) emit('ensure-instances')
}

function handleJobTypeChange(value: string): void {
  operationForm.payload = defaultJobPayload(value)
}

async function submitOperation(): Promise<void> {
  const formInstance = operationFormRef.value
  if (!formInstance) return
  const valid = await formInstance.validate().catch(() => false)
  if (!valid) return
  const payload = parseJsonObject(operationForm.payload)
  if (operationForm.payload.trim() && !payload) {
    ElMessage.warning('参数必须是合法的 JSON 对象')
    return
  }
  operationSubmitting.value = true
  try {
    await opsApi.createOperation(operationForm.instance_id, {
      job_type: operationForm.job_type,
      target_version: operationForm.target_version.trim(),
      payload: payload ?? {},
    })
    ElMessage.success('运维任务已创建')
    operationDialogVisible.value = false
    await reloadOperations()
    if (operationForm.job_type === 'backup') emit('backup-created')
  } finally {
    operationSubmitting.value = false
  }
}
</script>

<template>
  <el-card shadow="never" class="page-card">
    <div class="filter-bar">
      <el-select
        v-model="operationQuery.instance_id"
        placeholder="全部实例"
        clearable
        filterable
        :loading="instanceOptionsLoading"
        style="width: 260px"
        @change="searchOperations()"
      >
        <el-option
          v-for="instance in instanceOptions"
          :key="instance.id"
          :label="instanceLabel(instance)"
          :value="instance.id"
        />
      </el-select>
      <el-button type="primary" :icon="Search" @click="searchOperations()">查询</el-button>
      <div class="filter-spacer" />
      <span class="text-muted">共 {{ operationTotal }} 条</span>
      <el-button :icon="Refresh" @click="reloadOperations()">刷新</el-button>
      <el-button type="primary" :icon="Plus" @click="openOperationCreate">新建任务</el-button>
    </div>

    <el-table v-loading="operationLoading" :data="operationRows" border size="small" row-key="id">
      <el-table-column label="ID" width="110">
        <template #default="{ row }"><IdCopy :id="row.id" /></template>
      </el-table-column>
      <el-table-column label="实例" min-width="160">
        <template #default="{ row }">
          <div>{{ instanceName(row.instance_id) || '-' }}</div>
          <IdCopy :id="row.instance_id" />
        </template>
      </el-table-column>
      <el-table-column label="类型" width="110">
        <template #default="{ row }">{{ jobTypeText(row.job_type) }}</template>
      </el-table-column>
      <el-table-column label="状态" width="95">
        <template #default="{ row }">
          <el-tag :type="operationStatusType(row.status)" size="small" disable-transitions>
            {{ operationStatusText(row.status) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="目标版本" width="120">
        <template #default="{ row }">
          <span class="mono">{{ textOrDash(row.target_version) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="尝试" width="70">
        <template #default="{ row }">{{ row.attempts ?? 0 }}</template>
      </el-table-column>
      <el-table-column label="错误" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ textOrDash(row.error) }}</template>
      </el-table-column>
      <el-table-column label="创建时间" width="170">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="执行时间" width="190">
        <template #default="{ row }">
          <div>开始 {{ formatDateTime(row.started_at) }}</div>
          <div class="text-muted">完成 {{ formatDateTime(row.finished_at) }}</div>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="90" fixed="right">
        <template #default="{ row }">
          <el-button
            v-if="row.status === 'failed' || row.status === 'unknown'"
            text
            type="primary"
            size="small"
            @click="retryOperation(row as OpsOperation)"
          >
            重试
          </el-button>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <template #empty>
        <el-empty description="暂无运维任务，请新建任务" :image-size="72" />
      </template>
    </el-table>

    <PaginationBar
      :total="operationTotal"
      :page="operationPage"
      :page-size="operationPageSize"
      @page-change="handleOperationPageChange"
      @size-change="handleOperationSizeChange"
    />
  </el-card>

  <!-- 新建运维任务 -->
  <el-dialog v-model="operationDialogVisible" title="新建运维任务" width="640px" destroy-on-close>
    <el-form ref="operationFormRef" :model="operationForm" :rules="operationRules" label-width="90px">
      <el-form-item label="实例" prop="instance_id">
        <el-select
          v-model="operationForm.instance_id"
          filterable
          :loading="instanceOptionsLoading"
          placeholder="请选择实例"
          no-data-text="暂无可选实例，请先在「服务器与实例」登记"
          style="width: 100%"
        >
          <el-option
            v-for="instance in instanceOptions"
            :key="instance.id"
            :label="instanceLabel(instance)"
            :value="instance.id"
          />
        </el-select>
        <div class="form-tip">同一实例同时只允许一个未完成运维任务，重复提交会提示冲突。</div>
      </el-form-item>
      <el-form-item label="任务类型" prop="job_type">
        <el-select v-model="operationForm.job_type" style="width: 100%" @change="handleJobTypeChange">
          <el-option
            v-for="jobType in JOB_TYPE_OPTIONS"
            :key="jobType.value"
            :label="jobType.label"
            :value="jobType.value"
          />
        </el-select>
      </el-form-item>
      <el-form-item label="目标版本">
        <el-input
          v-model="operationForm.target_version"
          maxlength="64"
          placeholder="如 v1.2.3，部署 / 升级时填写"
        />
      </el-form-item>
      <el-form-item label="参数 JSON">
        <el-input
          v-model="operationForm.payload"
          type="textarea"
          :rows="5"
          class="payload-input"
          placeholder='如 {"service":"api"}'
        />
        <div class="form-tip">{{ operationPayloadTip }}</div>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="operationDialogVisible = false">取消</el-button>
      <el-button type="primary" :loading="operationSubmitting" @click="submitOperation">创建</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.filter-spacer {
  flex: 1;
}

.payload-input :deep(.el-textarea__inner) {
  font-family: Consolas, 'SFMono-Regular', Menlo, monospace;
  font-size: 12px;
}
</style>
