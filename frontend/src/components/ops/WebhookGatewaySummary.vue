<script setup lang="ts">
import type {
  OpsWebhookGatewayMetrics,
  OpsWebhookRedisMemory,
  OpsWebhookRedisMetrics,
  OpsWebhookTotals,
} from '@/types/ops'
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
  const max = memory.maxmemory_bytes
    ? memory.maxmemory_human || formatBytes(memory.maxmemory_bytes)
    : '不限'
  return `${used} / ${max}`
}
</script>

<template>
  <div class="webhook-flow">
    <div class="webhook-flow-card">
      <div class="webhook-flow-label">1. 收到平台事件</div>
      <div class="webhook-flow-value num">{{ formatCount(totals.events_received) }}</div>
      <div class="webhook-flow-sub">待处理事件 {{ formatCount(totals.events_pending) }}</div>
    </div>
    <div class="webhook-flow-arrow">→</div>
    <div class="webhook-flow-card">
      <div class="webhook-flow-label">2. 订单待刷新</div>
      <div class="webhook-flow-value num">{{ formatCount(totals.orders_pending) }}</div>
      <div
        class="webhook-flow-sub"
        :class="{ 'webhook-danger-text': isPendingStale(totals.oldest_pending_age_seconds) }"
      >
        最老等待 {{ formatAge(totals.oldest_pending_age_seconds) }}
        <span v-if="isPendingStale(totals.oldest_pending_age_seconds)">（已超时）</span>
      </div>
    </div>
    <div class="webhook-flow-arrow">→</div>
    <div class="webhook-flow-card">
      <div class="webhook-flow-label">3. 已写入系统订单</div>
      <div class="webhook-flow-value num">{{ formatCount(totals.orders_written) }}</div>
      <div class="webhook-flow-sub">
        刷新完成 {{ formatCount(totals.refresh_completed) }} · 失败 {{ formatCount(totals.orders_dead) }}
      </div>
    </div>
  </div>

  <div class="webhook-secondary-grid">
    <div class="webhook-metric">
      <div class="webhook-metric-label">刷新成功率</div>
      <div class="webhook-metric-value num">{{ formatPercent(totals.refresh_success_rate) }}</div>
      <div class="webhook-metric-sub">完成任务占比</div>
    </div>
    <div class="webhook-metric">
      <div class="webhook-metric-label">端到端延迟 (P95)</div>
      <div class="webhook-metric-value num">{{ formatMs(totals.end_to_end_p95_ms) }}</div>
      <div class="webhook-metric-sub">样本 {{ formatCount(totals.end_to_end_samples) }}（告警阈值 120s）</div>
    </div>
    <div class="webhook-metric">
      <div class="webhook-metric-label">定时补拉进度</div>
      <div class="webhook-metric-value webhook-metric-small">
        {{ totals.backfill_watermark ? formatDateTime(totals.backfill_watermark) : '-' }}
      </div>
      <div class="webhook-metric-sub">最近订单同步水位</div>
    </div>
    <div class="webhook-metric">
      <div class="webhook-metric-label">消息发布异常</div>
      <div
        class="webhook-metric-value num"
        :class="{ 'webhook-danger-text': numberOrZero(totals.outbox_failed) > 0 }"
      >
        {{ formatCount(totals.outbox_failed) }}
      </div>
      <div class="webhook-metric-sub">内部事件投递失败计数</div>
    </div>
  </div>

  <div class="webhook-columns">
    <div class="webhook-panel">
      <div class="mini-title">
        <span>网关投递状态</span>
        <span class="text-muted">{{ gateway?.windowed ? '按筛选窗口' : '网关累计' }}</span>
      </div>
      <template v-if="gateway">
        <el-alert
          v-if="!gateway.available || gateway.source !== 'gateway_admin_webhook_stats'"
          type="warning"
          :closable="false"
          show-icon
          style="margin-bottom: 10px"
          :title="gateway.reason || '网关 Webhook 统计不可用，仅展示健康状态'"
        />
        <div class="webhook-gateway-grid">
          <div>
            <span class="webhook-label">已接收</span>
            <span class="mono num">{{ formatCount(gateway.received_total) }}</span>
          </div>
          <div>
            <span class="webhook-label">已成功投递</span>
            <span class="mono num">{{ formatCount(gateway.delivered) }}</span>
          </div>
          <div>
            <span class="webhook-label">排队待投递</span>
            <span class="mono num">{{ formatCount(gateway.pending) }}</span>
          </div>
          <div>
            <span class="webhook-label">投递失败(死信)</span>
            <span class="mono num">{{ formatCount(gateway.dead) }}</span>
          </div>
          <div>
            <span class="webhook-label">无法路由</span>
            <span class="mono num">{{ formatCount(gateway.unroutable) }}</span>
          </div>
          <div>
            <span class="webhook-label">窗口未路由</span>
            <span class="mono num">{{ formatCount(gateway.unroutable_recent) }}</span>
          </div>
          <div>
            <span class="webhook-label">投递成功率</span>
            <span class="mono num">{{ formatPercent(gateway.success_rate) }}</span>
          </div>
          <div>
            <span class="webhook-label">最近投递耗时</span>
            <span class="mono num">{{ formatMs(gateway.last_delivery_latency_ms) }}</span>
          </div>
          <div>
            <span class="webhook-label">最老待投递</span>
            <span class="mono num">{{ formatAge(gateway.oldest_pending_age_seconds) }}</span>
          </div>
          <div>
            <span class="webhook-label">投递延迟 P95</span>
            <span class="mono num">{{ formatMs(gateway.p95_ms) }}</span>
          </div>
        </div>
        <div v-if="gateway.unavailable_fields?.length" class="webhook-unavailable">
          <span class="text-muted">网关未上报：</span>
          <el-tag
            v-for="field in gateway.unavailable_fields"
            :key="field"
            type="info"
            size="small"
            effect="plain"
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
      </template>
    </div>

    <div class="webhook-panel">
      <div class="mini-title">
        <span>Redis 缓存与队列</span>
      </div>
      <template v-if="redis">
        <div class="webhook-redis-grid">
          <div>
            <span class="webhook-label">缓存内存</span>
            <span class="mono num">{{ redisMemoryText(redis.cache) }}</span>
          </div>
          <div>
            <span class="webhook-label">队列内存</span>
            <span class="mono num">{{ redisMemoryText(redis.queue) }}</span>
          </div>
          <div>
            <span class="webhook-label">发布异常数</span>
            <span class="mono num">{{ formatCount(redis.publish_failed) }}</span>
          </div>
          <div>
            <span class="webhook-label">限流状态</span>
            <span class="mono">—</span>
          </div>
        </div>
        <div class="webhook-note text-muted">
          {{ redis.publish_failed_source || '发布异常取自业务事件代理计数' }}；{{
            redis.rate_limited_reason || '限流未单独统计'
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
  gap: 10px;
  margin-bottom: 12px;
}

.webhook-flow-card {
  padding: 14px 16px;
  background: var(--app-surface-subtle);
  border: 1px solid var(--app-border);
  border-radius: 10px;
}

.webhook-flow-label {
  color: var(--app-muted);
  font-size: 12.5px;
  font-weight: 500;
}

.webhook-flow-value {
  margin-top: 6px;
  font-size: 26px;
  font-weight: 700;
  line-height: 1.2;
  color: var(--app-text);
}

.webhook-flow-sub {
  margin-top: 6px;
  color: var(--app-muted);
  font-size: 12px;
}

.webhook-flow-arrow {
  display: flex;
  align-items: center;
  color: #94a3b8;
  font-size: 18px;
}

.webhook-secondary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 12px;
}

.webhook-metric {
  padding: 12px 14px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--app-surface);
}

.webhook-metric-label {
  color: var(--app-muted);
  font-size: 12px;
}

.webhook-metric-value {
  margin-top: 4px;
  font-size: 20px;
  font-weight: 700;
  line-height: 1.2;
  color: var(--app-text);
}

.webhook-metric-value.webhook-metric-small {
  font-size: 13px;
  font-weight: 600;
}

.webhook-metric-sub {
  margin-top: 4px;
  color: var(--app-muted);
  font-size: 11.5px;
}

.webhook-columns {
  display: grid;
  grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr);
  gap: 12px;
}

.webhook-panel {
  min-width: 0;
  padding: 14px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--app-surface);
}

.mini-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--app-text);
}

.mini-title .text-muted {
  font-weight: 400;
  font-size: 12px;
}

.webhook-gateway-grid,
.webhook-redis-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  font-size: 12.5px;
}

.webhook-gateway-grid > div,
.webhook-redis-grid > div {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 10px;
  background: var(--app-surface-subtle);
  border-radius: 6px;
}

.webhook-label {
  color: var(--app-text-secondary);
}

.webhook-unavailable {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 10px;
  font-size: 12px;
}

.webhook-note {
  margin-top: 8px;
  font-size: 11.5px;
  line-height: 1.5;
}

.webhook-danger-text {
  color: #dc2626;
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
