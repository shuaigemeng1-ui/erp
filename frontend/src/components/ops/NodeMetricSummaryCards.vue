<script setup lang="ts">
import { computed } from 'vue'
import { formatThroughput } from '@/composables/useMonitoringOverview'
import { maxDiskPercent, numberText, percentText } from '@/composables/useNodeTrendSeries'
import type { OpsNodeMetric, OpsServerNode } from '@/types/ops'
import { formatDateTime } from '@/utils/format'

const props = defineProps<{
  selectedNode: OpsServerNode
  latestMetric: OpsNodeMetric
}>()

const latestDiskPercent = computed(() => maxDiskPercent(props.latestMetric))
const latestDataDisk = computed(() => props.latestMetric.data_disk ?? null)
const networkRate = computed(() => {
  const network = props.latestMetric.network
  if (!network || typeof network !== 'object') return null
  const record = network as Record<string, unknown>
  const rx = Number(record.rx_bytes_per_sec ?? NaN)
  const tx = Number(record.tx_bytes_per_sec ?? NaN)
  if (!Number.isFinite(rx) && !Number.isFinite(tx)) return null
  return {
    rx: Number.isFinite(rx) ? rx : 0,
    tx: Number.isFinite(tx) ? tx : 0,
    interval: Number(record.interval_seconds ?? 0) || null,
  }
})
</script>

<template>
  <div class="metric-grid">
    <div class="metric-card">
      <div class="metric-label">CPU 使用率</div>
      <div class="metric-value" :class="{ 'is-danger': Number(latestMetric.cpu_percent) >= 85 }">
        {{ percentText(latestMetric.cpu_percent) }}
      </div>
    </div>
    <div class="metric-card">
      <div class="metric-label">内存使用率</div>
      <div class="metric-value" :class="{ 'is-danger': Number(latestMetric.memory_percent) >= 90 }">
        {{ percentText(latestMetric.memory_percent) }}
      </div>
      <div class="metric-sub">
        {{ latestMetric.memory_used_mb }} / {{ latestMetric.memory_total_mb }} MB
      </div>
    </div>
    <div class="metric-card">
      <div class="metric-label">1 分钟负载</div>
      <div class="metric-value">{{ numberText(latestMetric.load1) }}</div>
      <div class="metric-sub">
        {{ numberText(latestMetric.load5) }} / {{ numberText(latestMetric.load15) }}（5m / 15m）
      </div>
    </div>
    <div class="metric-card">
      <div class="metric-label">磁盘最高使用率</div>
      <div
        class="metric-value"
        :class="{ 'is-danger': latestDiskPercent !== null && Number(latestDiskPercent) >= 85 }"
      >
        {{ percentText(latestDiskPercent) }}
      </div>
      <div class="metric-sub">
        {{ selectedNode.latest_metric ? '节点最近上报' : '本次样本' }}
      </div>
    </div>
    <div v-if="latestDataDisk" class="metric-card">
      <div class="metric-label">数据盘使用率</div>
      <div
        class="metric-value"
        :class="{ 'is-danger': Number(latestDataDisk.percent ?? 0) >= 85 }"
      >
        {{ percentText(latestDataDisk.percent) }}
      </div>
      <div class="metric-sub">
        {{ latestDataDisk.mount || '/' }} ·
        {{ numberText(latestDataDisk.used_gb, 1) }} / {{ numberText(latestDataDisk.total_gb, 1) }} GB
      </div>
    </div>
    <div v-if="networkRate" class="metric-card">
      <div class="metric-label">网络入站速率</div>
      <div class="metric-value">{{ formatThroughput(networkRate.rx) }}</div>
      <div class="metric-sub">
        出站 {{ formatThroughput(networkRate.tx) }}
        <span v-if="networkRate.interval"> · {{ networkRate.interval }}s</span>
      </div>
    </div>
  </div>
  <div class="metric-meta">
    采样时间 {{ formatDateTime(latestMetric.sampled_at) }}
    <span v-if="latestMetric.public_ip"> · 公网 IP {{ latestMetric.public_ip }}</span>
  </div>
</template>

<style scoped>
.metric-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.metric-card {
  min-width: 0;
  padding: 10px 12px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
}

.metric-label {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.metric-value {
  margin-top: 6px;
  font-size: 22px;
  font-weight: 600;
  line-height: 1.2;
}

.metric-value.is-danger {
  color: var(--el-color-danger);
}

.metric-sub {
  margin-top: 4px;
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.metric-meta {
  margin: 8px 0 12px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

@media (max-width: 900px) {
  .metric-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
