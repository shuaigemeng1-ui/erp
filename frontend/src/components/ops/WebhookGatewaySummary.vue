<script setup lang="ts">
import type { OpsWebhookGatewayMetrics, OpsWebhookRedisMetrics, OpsWebhookRedisMemory, OpsWebhookTotals } from '@/types/ops'
import { formatDateTime } from '@/utils/format'

defineProps<{
  totals: OpsWebhookTotals
  gateway: OpsWebhookGatewayMetrics | null
  redis: OpsWebhookRedisMetrics | null
}>()

function numberOrZero(value: number | null | undefined): number {
  const parsed = Number(value ?? 0)
  return Number.isFinite(parsed) ? parsed : 0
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

function gatewayFieldLabel(field: string): string {
  const labels: Record<string, string> = {
    signature_failed: '验签失败',
    duplicate: '重复事件',
    p95_ms: '投递 P95',
  }
  return labels[field] ?? field
}

function formatBytes(value?: number | null): string {
  const bytes = Number(value ?? 0)
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`
}

function redisMemoryText(memory?: OpsWebhookRedisMemory | null): string {
  if (!memory?.available) return memory?.error ? '不可用' : '-'
  const used = memory.used_memory_human || formatBytes(memory.used_memory_bytes)
  const max = memory.maxmemory_bytes ? memory.maxmemory_human || formatBytes(memory.maxmemory_bytes) : '不限'
  return `${used} / ${max}`
}
</script>

<template>
  <div class="webhook-flow">
    <div class="webhook-flow-card">
      <div class="webhook-flow-label">事件已接收</div>
      <div class="webhook-flow-value">{{ formatCount(totals.events_received) }}</div>
      <div class="webhook-flow-sub">
        窗口内 webhook_events；待处理 {{ formatCount(totals.events_pending) }}
      </div>
    </div>
    <div class="webhook-flow-arrow">→</div>
    <div class="webhook-flow-card">
      <div class="webhook-flow-label">订单待刷新</div>
      <div class="webhook-flow-value">{{ formatCount(totals.orders_pending) }}</div>
      <div
        class="webhook-flow-sub"
        :class="{ 'webhook-danger-text': isPendingStale(totals.oldest_pending_age_seconds) }"
      >
        最老待刷新 {{ formatAge(totals.oldest_pending_age_seconds) }}
        <span v-if="isPendingStale(totals.oldest_pending_age_seconds)">（超过 120 秒）</span>
      </div>
    </div>
    <div class="webhook-flow-arrow">→</div>
    <div class="webhook-flow-card">
      <div class="webhook-flow-label">订单已写入</div>
      <div class="webhook-flow-value">{{ formatCount(totals.orders_written) }}</div>
      <div class="webhook-flow-sub">
        刷新完成 {{ formatCount(totals.refresh_completed) }}；dead
        {{ formatCount(totals.orders_dead) }}
      </div>
    </div>
  </div>

  <div class="webhook-secondary-grid">
    <div class="webhook-metric">
      <div class="webhook-metric-label">刷新成功率</div>
      <div class="webhook-metric-value">{{ formatPercent(totals.refresh_success_rate) }}</div>
      <div class="webhook-metric-sub">完成 /（完成 + dead）</div>
    </div>
    <div class="webhook-metric">
      <div class="webhook-metric-label">端到端 P95</div>
      <div class="webhook-metric-value">{{ formatMs(totals.end_to_end_p95_ms) }}</div>
      <div class="webhook-metric-sub">
        样本 {{ formatCount(totals.end_to_end_samples) }}；阈值 120 秒
      </div>
    </div>
    <div class="webhook-metric">
      <div class="webhook-metric-label">最近补拉水位</div>
      <div class="webhook-metric-value webhook-metric-small">
        {{ totals.backfill_watermark ? formatDateTime(totals.backfill_watermark) : '-' }}
      </div>
      <div class="webhook-metric-sub">order_sync_checkpoints.watermark</div>
    </div>
    <div class="webhook-metric">
      <div class="webhook-metric-label">Redis 发布失败</div>
      <div
        class="webhook-metric-value"
        :class="{ 'webhook-danger-text': numberOrZero(totals.outbox_failed) > 0 }"
      >
        {{ formatCount(totals.outbox_failed) }}
      </div>
      <div class="webhook-metric-sub">租户 outbox failed 代理指标</div>
    </div>
  </div>

  <div class="webhook-columns">
    <div class="webhook-panel">
      <div class="mini-title">
        Gateway 事件
        <span class="text-muted">
          {{ gateway?.windowed ? '窗口统计' : '累计统计' }}
        </span>
      </div>
      <template v-if="gateway">
        <el-alert
          v-if="!gateway.available || gateway.source !== 'gateway_admin_webhook_stats'"
          type="warning"
          :closable="false"
          show-icon
          :title="gateway.reason || '网关 Webhook 统计不可用，仅展示健康信息'"
        />
        <div class="webhook-gateway-grid">
          <div>
            <span class="webhook-label">已接收</span>
            <span class="mono">{{ formatCount(gateway.received_total) }}</span>
          </div>
          <div>
            <span class="webhook-label">验签失败</span>
            <span class="mono">{{ formatCount(gateway.signature_failed) }}</span>
          </div>
          <div>
            <span class="webhook-label">重复事件</span>
            <span class="mono">{{ formatCount(gateway.duplicate) }}</span>
          </div>
          <div>
            <span class="webhook-label">pending</span>
            <span class="mono">{{ formatCount(gateway.pending) }}</span>
          </div>
          <div>
            <span class="webhook-label">delivered</span>
            <span class="mono">{{ formatCount(gateway.delivered) }}</span>
          </div>
          <div>
            <span class="webhook-label">dead</span>
            <span class="mono">{{ formatCount(gateway.dead) }}</span>
          </div>
          <div>
            <span class="webhook-label">unroutable</span>
            <span class="mono">{{ formatCount(gateway.unroutable) }}</span>
          </div>
          <div>
            <span class="webhook-label">窗口 unroutable</span>
            <span class="mono">{{ formatCount(gateway.unroutable_recent) }}</span>
          </div>
          <div>
            <span class="webhook-label">最老 pending</span>
            <span class="mono">{{ formatAge(gateway.oldest_pending_age_seconds) }}</span>
          </div>
          <div>
            <span class="webhook-label">成功率</span>
            <span class="mono">{{ formatPercent(gateway.success_rate) }}</span>
          </div>
          <div>
            <span class="webhook-label">最近投递耗时</span>
            <span class="mono">{{ formatMs(gateway.last_delivery_latency_ms) }}</span>
          </div>
          <div>
            <span class="webhook-label">投递 P95</span>
            <span class="mono">{{ formatMs(gateway.p95_ms) }}</span>
          </div>
        </div>
        <div v-if="gateway.unavailable_fields?.length" class="webhook-unavailable">
          <span class="text-muted">网关未提供：</span>
          <el-tag
            v-for="field in gateway.unavailable_fields"
            :key="field"
            type="info"
            size="small"
          >
            {{ gatewayFieldLabel(field) }}
          </el-tag>
        </div>
        <div
          v-if="gateway.failure_classes && Object.keys(gateway.failure_classes).length"
          class="webhook-unavailable"
        >
          <span class="text-muted">失败分类：</span>
          <el-tag
            v-for="(count, key) in gateway.failure_classes"
            :key="key"
            type="danger"
            size="small"
          >
            {{ key }} {{ count }}
          </el-tag>
        </div>
        <div v-if="gateway.unavailable_reason" class="webhook-note text-muted">
          {{ gateway.unavailable_reason }}
        </div>
      </template>
    </div>

    <div class="webhook-panel">
      <div class="mini-title">Redis / 发布</div>
      <template v-if="redis">
        <div class="webhook-redis-grid">
          <div>
            <span class="webhook-label">缓存 Redis</span>
            <span class="mono">{{ redisMemoryText(redis.cache) }}</span>
          </div>
          <div>
            <span class="webhook-label">队列 Redis</span>
            <span class="mono">{{ redisMemoryText(redis.queue) }}</span>
          </div>
          <div>
            <span class="webhook-label">发布失败</span>
            <span class="mono">{{ formatCount(redis.publish_failed) }}</span>
          </div>
          <div>
            <span class="webhook-label">429 限流</span>
            <span class="mono">—</span>
          </div>
        </div>
        <div class="webhook-note text-muted">
          {{ redis.publish_failed_source || '发布失败来自租户 outbox 代理指标' }}；{{
            redis.rate_limited_reason || '429 未单独计数'
          }}
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.webhook-flow {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: stretch;
  gap: 8px;
  margin-bottom: 10px;
}

.webhook-flow-card {
  padding: 12px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
}

.webhook-flow-label {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.webhook-flow-value {
  margin-top: 4px;
  font-size: 26px;
  font-weight: 600;
  line-height: 1.2;
}

.webhook-flow-sub {
  margin-top: 4px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.webhook-flow-arrow {
  display: flex;
  align-items: center;
  color: var(--el-text-color-secondary);
  font-size: 20px;
}

.webhook-secondary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 10px;
}

.webhook-metric {
  padding: 10px 12px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
}

.webhook-metric-label {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.webhook-metric-value {
  margin-top: 4px;
  font-size: 20px;
  font-weight: 600;
  line-height: 1.2;
}

.webhook-metric-value.webhook-metric-small {
  font-size: 13px;
  font-weight: 500;
}

.webhook-metric-sub {
  margin-top: 4px;
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.webhook-columns {
  display: grid;
  grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr);
  gap: 10px;
  margin-bottom: 4px;
}

.webhook-panel {
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
}

.mini-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 600;
}

.mini-title .text-muted {
  font-weight: 400;
}

.webhook-gateway-grid,
.webhook-redis-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  font-size: 12px;
}

.webhook-gateway-grid > div,
.webhook-redis-grid > div {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  background: var(--el-fill-color-lighter);
  border-radius: 4px;
}

.webhook-label {
  color: var(--el-text-color-secondary);
}

.webhook-unavailable {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
  margin-top: 8px;
  font-size: 12px;
}

.webhook-note {
  margin-top: 6px;
  font-size: 11px;
  line-height: 1.5;
}

.webhook-danger-text {
  color: var(--el-color-danger);
}

@media (max-width: 1100px) {
  .webhook-secondary-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .webhook-columns {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 900px) {
  .webhook-flow {
    grid-template-columns: minmax(0, 1fr);
  }

  .webhook-flow-arrow {
    display: none;
  }
}
</style>
