<script setup lang="ts">
import { computed } from 'vue'
import type { OpsWebhookStoreMetrics, OpsWebhookTenantMetrics } from '@/types/ops'
import { formatDateTime } from '@/utils/format'

const props = defineProps<{
  tenants: OpsWebhookTenantMetrics[]
  notes: string[]
}>()

interface DrillRow {
  key: string
  tenant_id: string
  tenant_name: string
  instance_name: string
  deployment_mode: string
  data_source: string
  reported_at: string | null
  stale: boolean
  status_notice: string
  store_id: string
  store_name: string
  external_store_id: string
  events_received: number | null
  events_pending: number | null
  orders_pending: number | null
  oldest_pending_age_seconds: number | null
  orders_written: number | null
  refresh_completed: number | null
  orders_dead: number | null
  refresh_success_rate: number | null
  end_to_end_p95_ms: number | null
  backfill_watermark: string | null
  error: string
}

function formatCount(value?: number | null): string {
  if (value === null || value === undefined) return '-'
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed.toLocaleString('zh-CN') : '-'
}

function formatPercent(value?: number | null): string {
  if (value === null || value === undefined) return '-'
  const parsed = Number(value)
  return Number.isFinite(parsed) ? `${(parsed * 100).toFixed(1)}%` : '-'
}

function formatMs(value?: number | null): string {
  if (value === null || value === undefined) return '-'
  const parsed = Number(value)
  return Number.isFinite(parsed) ? `${parsed.toFixed(0)} ms` : '-'
}

function formatAge(value?: number | null): string {
  if (value === null || value === undefined) return '-'
  const seconds = Math.max(0, Math.round(Number(value) || 0))
  if (seconds < 60) return `${seconds} 秒`
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
  return `${Math.floor(seconds / 3600)} 小时 ${Math.floor((seconds % 3600) / 60)} 分`
}

function isPendingStale(value?: number | null): boolean {
  return value !== null && value !== undefined && Number(value) > 120
}

function storeRow(tenant: OpsWebhookTenantMetrics, store: OpsWebhookStoreMetrics): DrillRow {
  const storeId = store.store_id ?? ''
  return {
    key: `${tenant.tenant_id}-${storeId}`,
    tenant_id: tenant.tenant_id,
    tenant_name: tenant.tenant_name ?? '',
    instance_name: tenant.instance_name ?? '',
    deployment_mode: tenant.deployment_mode ?? '',
    data_source: tenant.data_source ?? '',
    reported_at: tenant.reported_at ?? null,
    stale: Boolean(tenant.stale),
    status_notice: tenant.status_notice ?? '',
    store_id: storeId,
    store_name: store.store_name ?? '',
    external_store_id: store.external_store_id ?? '',
    events_received: store.events_received ?? 0,
    events_pending: store.events_pending ?? 0,
    orders_pending: store.orders_pending ?? 0,
    oldest_pending_age_seconds: store.oldest_pending_age_seconds ?? null,
    orders_written: store.orders_written ?? 0,
    refresh_completed: store.refresh_completed ?? 0,
    orders_dead: store.orders_dead ?? 0,
    refresh_success_rate: store.refresh_success_rate ?? null,
    end_to_end_p95_ms: store.end_to_end_p95_ms ?? null,
    backfill_watermark: store.backfill_watermark ?? null,
    error: '',
  }
}

function tenantRow(tenant: OpsWebhookTenantMetrics): DrillRow {
  const unreported = tenant.data_source === 'independent_unreported'
  return {
    key: `tenant-${tenant.tenant_id}`,
    tenant_id: tenant.tenant_id,
    tenant_name: tenant.tenant_name ?? '',
    instance_name: tenant.instance_name ?? '',
    deployment_mode: tenant.deployment_mode ?? '',
    data_source: tenant.data_source ?? '',
    reported_at: tenant.reported_at ?? null,
    stale: Boolean(tenant.stale),
    status_notice: tenant.status_notice ?? '',
    store_id: '',
    store_name: unreported ? '（等待独立实例上报）' : '（全部店铺）',
    external_store_id: '',
    events_received: tenant.events_received ?? null,
    events_pending: tenant.events_pending ?? null,
    orders_pending: tenant.orders_pending ?? null,
    oldest_pending_age_seconds: tenant.oldest_pending_age_seconds ?? null,
    orders_written: tenant.orders_written ?? null,
    refresh_completed: tenant.refresh_completed ?? null,
    orders_dead: tenant.orders_dead ?? null,
    refresh_success_rate: tenant.refresh_success_rate ?? null,
    end_to_end_p95_ms: tenant.end_to_end_p95_ms ?? null,
    backfill_watermark: tenant.backfill_watermark ?? null,
    error: tenant.error ?? '',
  }
}

const drillRows = computed<DrillRow[]>(() => {
  const rows: DrillRow[] = []
  for (const tenant of props.tenants) {
    if (tenant.error) {
      rows.push({ ...tenantRow(tenant), error: tenant.error })
      continue
    }
    const stores = tenant.stores ?? []
    if (stores.length === 0) {
      rows.push(tenantRow(tenant))
      continue
    }
    for (const store of stores) rows.push(storeRow(tenant, store))
  }
  return rows
})
</script>

<template>
  <div class="webhook-table-head">
    <span class="section-heading">租户 / 店铺明细</span>
    <span class="text-sub">（事件已接收不代表订单已完成落库，需经过异步拉单刷新）</span>
  </div>
  <el-table :data="drillRows" size="small" row-key="key">
    <el-table-column label="租户 / 实例" min-width="195">
      <template #default="{ row }">
        <div class="cell-title">{{ row.tenant_name || `租户 ${row.tenant_id}` }}</div>
        <div class="webhook-instance-meta">
          <span class="text-sub">{{ row.instance_name || '-' }}</span>
          <el-tag
            v-if="row.deployment_mode === 'independent'"
            size="small"
            type="info"
            effect="plain"
            disable-transitions
          >
            独立部署
          </el-tag>
        </div>
      </template>
    </el-table-column>
    <el-table-column label="店铺" min-width="160">
      <template #default="{ row }">
        <div class="cell-title">{{ row.store_name || '-' }}</div>
        <div v-if="row.external_store_id" class="text-sub mono">
          {{ row.external_store_id }}
        </div>
      </template>
    </el-table-column>
    <el-table-column label="事件接收" width="90">
      <template #default="{ row }"><span class="num">{{ formatCount(row.events_received) }}</span></template>
    </el-table-column>
    <el-table-column label="待刷新" width="80">
      <template #default="{ row }"><span class="num">{{ formatCount(row.orders_pending) }}</span></template>
    </el-table-column>
    <el-table-column label="最老等待" width="115">
      <template #default="{ row }">
        <span class="num" :class="{ 'webhook-danger-text': isPendingStale(row.oldest_pending_age_seconds) }">
          {{ formatAge(row.oldest_pending_age_seconds) }}
        </span>
      </template>
    </el-table-column>
    <el-table-column label="已写入" width="80">
      <template #default="{ row }"><span class="num">{{ formatCount(row.orders_written) }}</span></template>
    </el-table-column>
    <el-table-column label="成功率" width="85">
      <template #default="{ row }"><span class="num">{{ formatPercent(row.refresh_success_rate) }}</span></template>
    </el-table-column>
    <el-table-column label="端到端 P95" width="105">
      <template #default="{ row }"><span class="num">{{ formatMs(row.end_to_end_p95_ms) }}</span></template>
    </el-table-column>
    <el-table-column label="状态" min-width="175">
      <template #default="{ row }">
        <el-tag v-if="row.error" type="danger" size="small" disable-transitions>
          {{ row.error }}
        </el-tag>
        <el-tag
          v-else-if="row.status_notice"
          :type="row.stale ? 'warning' : 'info'"
          size="small"
          disable-transitions
        >
          {{ row.status_notice }}
        </el-tag>
        <span v-else-if="row.orders_dead" class="text-danger">
          失败 {{ formatCount(row.orders_dead) }}
        </span>
        <span v-else class="text-muted">正常</span>
        <div
          v-if="row.data_source === 'agent_report' && row.reported_at && !row.error"
          class="text-sub webhook-reported-at"
        >
          Agent {{ formatDateTime(row.reported_at) }}
        </div>
      </template>
    </el-table-column>
    <template #empty>
      <el-empty description="当前筛选窗口内暂无 Webhook 同步数据" :image-size="60" />
    </template>
  </el-table>

  <el-collapse v-if="notes.length" class="webhook-notes-collapse">
    <el-collapse-item title="查看指标统计口径说明" name="notes">
      <div class="webhook-notes text-muted">
        <div v-for="note in notes" :key="note">· {{ note }}</div>
      </div>
    </el-collapse-item>
  </el-collapse>
</template>

<style scoped>
.webhook-table-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 18px;
  margin-bottom: 10px;
}

.webhook-danger-text,
.text-danger {
  color: #dc2626;
}

.webhook-instance-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.webhook-reported-at {
  font-size: 11px;
}

.webhook-notes-collapse {
  margin-top: 14px;
  border: none;
}

.webhook-notes {
  font-size: 12px;
  line-height: 1.7;
}
</style>
