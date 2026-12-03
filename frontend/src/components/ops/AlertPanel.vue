<script setup lang="ts">
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { opsApi } from '@/api/ops'
import IdCopy from '@/components/IdCopy.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import type { OpsAlert } from '@/types/ops'
import { formatDateTime, textOrDash } from '@/utils/format'
import {
  alertSeverityText,
  alertSeverityType,
  alertStatusText,
  alertStatusType,
  alertTypeText,
} from './opsFormatters'

defineProps<{
  statusFilter: string
  rows: OpsAlert[]
  total: number
  page: number
  pageSize: number
  loading: boolean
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

function handleStatusChange(value: string): void {
  emit('update:statusFilter', value || '')
  emit('search')
}

function alertSuppressTitle(alert: OpsAlert): string {
  if (!alert.suppress_until) return '告警处于抑制状态'
  return `抑制至 ${formatDateTime(alert.suppress_until)}`
}

async function acknowledgeAlert(alert: OpsAlert): Promise<void> {
  ackLoadingId.value = alert.id
  try {
    await opsApi.acknowledgeAlert(alert.id, '平台管理员在控制台确认告警')
    ElMessage.success('告警已确认')
    emit('acknowledged')
  } finally {
    ackLoadingId.value = ''
  }
}
</script>

<template>
  <el-card shadow="never" class="page-card">
    <div class="filter-bar">
      <el-select
        :model-value="statusFilter"
        placeholder="全部告警状态"
        clearable
        style="width: 155px"
        @change="handleStatusChange"
      >
        <el-option label="未恢复" value="open" />
        <el-option label="已确认" value="acknowledged" />
        <el-option label="已恢复" value="resolved" />
      </el-select>
      <el-button :icon="Refresh" :loading="loading" @click="emit('reload')">刷新告警</el-button>
      <div class="filter-spacer" />
      <span class="text-sub num">共 {{ total }} 条告警</span>
    </div>

    <el-table v-loading="loading" :data="rows" size="small" row-key="id">
      <el-table-column label="节点与实例" min-width="175">
        <template #default="{ row }">
          <div class="cell-title">{{ textOrDash(row.hostname) }}</div>
          <div class="text-sub">实例 #{{ row.instance_id }}</div>
        </template>
      </el-table-column>

      <el-table-column label="级别与状态" width="185">
        <template #default="{ row }">
          <div class="alert-status-tags">
            <el-tag :type="alertSeverityType(row.severity)" size="small" disable-transitions>
              {{ alertSeverityText(row.severity) }}
            </el-tag>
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
          <div class="text-sub" style="margin-top: 2px">{{ alertTypeText(row.alert_type) }}</div>
        </template>
      </el-table-column>

      <el-table-column label="告警详情与阈值" min-width="250">
        <template #default="{ row }">
          <div>{{ row.message }}</div>
          <div class="text-sub mono">
            实测 {{ textOrDash(row.metric_value) }} / 阈值 {{ textOrDash(row.threshold) }}
          </div>
        </template>
      </el-table-column>

      <el-table-column label="时间" width="175">
        <template #default="{ row }">
          <div>最近 {{ formatDateTime(row.last_seen_at || row.first_seen_at) }}</div>
          <div v-if="row.resolved_at" class="text-sub">恢复 {{ formatDateTime(row.resolved_at) }}</div>
          <div v-else class="text-sub">ID <IdCopy :id="row.id" /></div>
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
        <el-empty description="当前筛选条件下暂无告警" :image-size="68" />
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
.alert-status-tags {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}
</style>
