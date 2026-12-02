<script setup lang="ts">
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { opsApi } from '@/api/ops'
import type { TagType } from '@/composables/useMonitoringOverview'
import PaginationBar from '@/components/PaginationBar.vue'
import IdCopy from '@/components/IdCopy.vue'
import { formatDateTime, textOrDash } from '@/utils/format'
import type { OpsAlert } from '@/types/ops'

const ALERT_TYPE_LABELS: Record<string, string> = {
  cpu_high: 'CPU 过高',
  memory_high: '内存过高',
  disk_high: '磁盘过高',
  agent_offline: 'Agent 离线',
  public_unreachable: '公网不可达',
  api_unreachable: 'API 不可达',
  cert_expiring: '证书即将过期',
  backup_overdue: '备份超期',
  webhook_e2e_p95_high: 'Webhook 端到端 P95 过高',
  webhook_pending_stale: 'Webhook 待刷新积压',
  webhook_refresh_dead: 'Webhook 刷新 dead',
  webhook_unroutable: 'Webhook unroutable',
  webhook_redis_publish_failed: 'Webhook Redis 发布失败',
}

defineProps<{
  rows: OpsAlert[]
  total: number
  page: number
  pageSize: number
  loading: boolean
  statusFilter: string
}>()

const emit = defineEmits<{
  'update:statusFilter': [value: string]
  search: []
  reload: []
  'page-change': [page: number]
  'size-change': [size: number]
  acknowledged: []
}>()

const ackLoadingId = ref('')

function alertSeverityType(severity?: string | null): TagType {
  return severity === 'critical' ? 'danger' : 'warning'
}

function alertSeverityText(severity?: string | null): string {
  if (severity === 'critical') return '严重'
  if (severity === 'warning') return '警告'
  return textOrDash(severity)
}

function alertStatusType(status?: string | null): TagType {
  if (status === 'resolved') return 'success'
  if (status === 'acknowledged') return 'warning'
  return 'danger'
}

function alertStatusText(status?: string | null): string {
  if (status === 'open') return '未恢复'
  if (status === 'acknowledged') return '已确认'
  if (status === 'resolved') return '已恢复'
  return textOrDash(status)
}

function alertTypeText(alertType?: string | null): string {
  if (!alertType) return '-'
  return ALERT_TYPE_LABELS[alertType] ?? alertType
}

function alertSuppressTitle(alert: OpsAlert): string {
  const parts: string[] = []
  if (alert.maintenance_reason) parts.push(`维护原因：${alert.maintenance_reason}`)
  if (alert.suppress_until) parts.push(`下次可通知：${formatDateTime(alert.suppress_until)}`)
  return parts.join('；') || '处于维护窗口或重复告警抑制期'
}

function handleStatusChange(val: string | number | boolean | undefined): void {
  emit('update:statusFilter', val ? String(val) : '')
  emit('search')
}

async function acknowledgeAlert(alert: OpsAlert): Promise<void> {
  ackLoadingId.value = alert.id
  try {
    await opsApi.acknowledgeAlert(alert.id, '平台管理员确认')
    ElMessage.success('告警已确认')
    emit('acknowledged')
  } finally {
    ackLoadingId.value = ''
  }
}
</script>

<template>
  <el-card shadow="never" class="page-card">
    <div class="table-toolbar">
      <div class="section-title">告警中心</div>
      <div class="toolbar-actions">
        <el-select
          :model-value="statusFilter"
          placeholder="告警状态"
          clearable
          style="width: 150px"
          @change="handleStatusChange"
        >
          <el-option label="未恢复" value="open" />
          <el-option label="已确认" value="acknowledged" />
          <el-option label="已恢复" value="resolved" />
        </el-select>
        <el-button :icon="Refresh" @click="emit('reload')">刷新告警</el-button>
      </div>
    </div>

    <el-table v-loading="loading" :data="rows" border size="small" row-key="id">
      <el-table-column label="ID" width="105">
        <template #default="{ row }"><IdCopy :id="row.id" /></template>
      </el-table-column>
      <el-table-column label="节点" min-width="150">
        <template #default="{ row }">
          <div>{{ textOrDash(row.hostname) }}</div>
          <IdCopy :id="row.node_id" />
        </template>
      </el-table-column>
      <el-table-column label="实例" width="105">
        <template #default="{ row }"><IdCopy :id="row.instance_id" /></template>
      </el-table-column>
      <el-table-column label="类型" width="120">
        <template #default="{ row }">{{ alertTypeText(row.alert_type) }}</template>
      </el-table-column>
      <el-table-column label="级别" width="85">
        <template #default="{ row }">
          <el-tag :type="alertSeverityType(row.severity)" size="small" disable-transitions>
            {{ alertSeverityText(row.severity) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="170">
        <template #default="{ row }">
          <div class="alert-status-tags">
            <el-tag :type="alertStatusType(row.status)" size="small" disable-transitions>
              {{ alertStatusText(row.status) }}
            </el-tag>
            <el-tag
              v-if="row.in_maintenance"
              type="info"
              size="small"
              disable-transitions
              :title="row.maintenance_reason || '处于维护窗口'"
            >
              维护中
            </el-tag>
            <el-tag
              v-if="row.suppressed"
              type="warning"
              size="small"
              disable-transitions
              :title="alertSuppressTitle(row as OpsAlert)"
            >
              已抑制
            </el-tag>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="message" label="告警内容" min-width="220" show-overflow-tooltip />
      <el-table-column label="指标 / 阈值" width="130">
        <template #default="{ row }">
          <span class="mono">{{ textOrDash(row.metric_value) }} / {{ textOrDash(row.threshold) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="触发时间" width="180">
        <template #default="{ row }">
          <div>首次 {{ formatDateTime(row.first_seen_at) }}</div>
          <div class="text-muted">最近 {{ formatDateTime(row.last_seen_at) }}</div>
        </template>
      </el-table-column>
      <el-table-column label="恢复" width="180">
        <template #default="{ row }">
          <div v-if="row.resolved_at">恢复 {{ formatDateTime(row.resolved_at) }}</div>
          <div v-else class="text-muted">未恢复</div>
          <div v-if="row.recovery_notified_at" class="text-muted">
            通知 {{ formatDateTime(row.recovery_notified_at) }}
          </div>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="90" fixed="right">
        <template #default="{ row }">
          <el-popconfirm
            v-if="row.status === 'open'"
            title="确认该告警？确认后状态将更新为已确认。"
            confirm-button-text="确认"
            cancel-button-text="取消"
            @confirm="acknowledgeAlert(row as OpsAlert)"
          >
            <template #reference>
              <el-button text type="primary" size="small" :loading="ackLoadingId === row.id">
                确认
              </el-button>
            </template>
          </el-popconfirm>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <template #empty>
        <el-empty description="暂无告警" :image-size="72" />
      </template>
    </el-table>

    <PaginationBar
      :total="total"
      :page="page"
      :page-size="pageSize"
      @page-change="(val) => emit('page-change', val)"
      @size-change="(val) => emit('size-change', val)"
    />
  </el-card>
</template>

<style scoped>
.section-title {
  font-size: 15px;
  font-weight: 600;
}

.alert-status-tags {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}
</style>
