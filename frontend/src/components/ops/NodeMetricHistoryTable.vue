<script setup lang="ts">
import { diskSummary, numberText, percentText } from '@/composables/useNodeTrendSeries'
import type { OpsNodeMetric } from '@/types/ops'
import { formatDateTime } from '@/utils/format'

defineProps<{
  metricRows: OpsNodeMetric[]
  metricsLoading: boolean
}>()
</script>

<template>
  <template v-if="metricRows.length">
    <div class="metric-list-head">最近样本（新 → 旧，最多 30 条）</div>
    <el-table :data="metricRows" border size="small" max-height="280">
      <el-table-column label="采样时间" width="170">
        <template #default="{ row }">{{ formatDateTime(row.sampled_at) }}</template>
      </el-table-column>
      <el-table-column label="CPU" width="90">
        <template #default="{ row }">{{ percentText(row.cpu_percent) }}</template>
      </el-table-column>
      <el-table-column label="内存" width="145">
        <template #default="{ row }">
          <div>{{ percentText(row.memory_percent) }}</div>
          <div class="text-muted">
            {{ row.memory_used_mb }} / {{ row.memory_total_mb }} MB
          </div>
        </template>
      </el-table-column>
      <el-table-column label="负载 1 / 5 / 15" width="160">
        <template #default="{ row }">
          {{ numberText(row.load1) }} / {{ numberText(row.load5) }} /
          {{ numberText(row.load15) }}
        </template>
      </el-table-column>
      <el-table-column label="磁盘" min-width="150">
        <template #default="{ row }">{{ diskSummary(row as OpsNodeMetric) }}</template>
      </el-table-column>
    </el-table>
  </template>
  <el-empty
    v-else-if="!metricsLoading"
    description="最近 60 分钟暂无历史样本"
    :image-size="60"
  />
</template>

<style scoped>
.metric-list-head {
  margin: 4px 0 8px;
  font-size: 12px;
  font-weight: 600;
}
</style>
