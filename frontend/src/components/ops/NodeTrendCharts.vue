<script setup lang="ts">
import { toRef } from 'vue'
import {
  CHART_LEFT,
  CHART_RIGHT,
  CHART_VIEW_BOX,
  CHART_WIDTH,
  TREND_RANGES,
  type TrendRangeKey,
  useNodeTrendSeries,
} from '@/composables/useNodeTrendSeries'
import NodeMetricHistoryTable from './NodeMetricHistoryTable.vue'
import NodeMetricSummaryCards from './NodeMetricSummaryCards.vue'
import type { OpsNodeAggregates, OpsNodeMetrics, OpsServerNode } from '@/types/ops'

export type { TrendRangeKey }

const props = withDefaults(
  defineProps<{
    selectedNode: OpsServerNode | null
    metricsData: OpsNodeMetrics | null
    metricsLoading: boolean
    metricsMinutes?: number
    aggregatesData: OpsNodeAggregates | null
    aggregatesLoading: boolean
    trendRangeKey: TrendRangeKey
  }>(),
  {
    metricsMinutes: 60,
  },
)

const emit = defineEmits<{
  'refresh-metrics': []
  'range-change': [key: TrendRangeKey]
}>()

const {
  activeTrendRange,
  latestMetric,
  metricRows,
  trendPoints,
  trendTotalSamples,
  trendExpectedBuckets,
  trendRangeText,
  trendNotice,
  trendGranularityText,
  trendChart,
} = useNodeTrendSeries({
  selectedNode: toRef(props, 'selectedNode'),
  metricsData: toRef(props, 'metricsData'),
  aggregatesData: toRef(props, 'aggregatesData'),
  trendRangeKey: toRef(props, 'trendRangeKey'),
})

function handleRangeChange(value?: string | number | boolean): void {
  const key = String(value)
  if (!TREND_RANGES.some((range) => range.key === key)) return
  if (key === props.trendRangeKey) return
  emit('range-change', key as TrendRangeKey)
}
</script>

<template>
  <div class="section-head metrics-head">
    <span>
      节点指标
      <span v-if="selectedNode" class="text-muted">
        · {{ selectedNode.hostname || selectedNode.node_uuid }} · 最近 {{ metricsMinutes }} 分钟
      </span>
    </span>
    <el-button
      v-if="selectedNode"
      text
      type="primary"
      size="small"
      :loading="metricsLoading"
      @click="emit('refresh-metrics')"
    >
      刷新指标
    </el-button>
  </div>

  <el-empty
    v-if="!selectedNode"
    description="点击节点行的「查看指标」加载最近 60 分钟样本"
    :image-size="60"
  />
  <div v-else v-loading="metricsLoading" class="metrics-body">
    <template v-if="latestMetric">
      <NodeMetricSummaryCards :selected-node="selectedNode" :latest-metric="latestMetric" />

      <div class="trend-panel">
        <div class="trend-head">
          <div>
            <div class="trend-title">CPU / 内存平均趋势</div>
            <div class="trend-subtitle">
              {{ trendGranularityText }}聚合 · {{ activeTrendRange.label }}
            </div>
          </div>
          <el-radio-group
            :model-value="trendRangeKey"
            size="small"
            class="trend-range-switch"
            @change="handleRangeChange"
          >
            <el-radio-button
              v-for="range in TREND_RANGES"
              :key="range.key"
              :value="range.key"
            >
              {{ range.label }}
            </el-radio-button>
          </el-radio-group>
        </div>

        <div class="trend-legend">
          <span class="trend-legend-item">
            <span class="trend-swatch trend-swatch-cpu"></span>
            CPU 平均
          </span>
          <span class="trend-legend-item">
            <span class="trend-swatch trend-swatch-memory"></span>
            内存平均
          </span>
        </div>

        <div v-loading="aggregatesLoading" class="trend-chart-wrap">
          <el-empty
            v-if="!aggregatesLoading && !trendPoints.length"
            :description="`${activeTrendRange.label}暂无聚合数据`"
            :image-size="60"
          />
          <template v-else-if="trendPoints.length">
            <el-alert
              v-if="trendNotice"
              class="trend-notice"
              type="warning"
              :title="trendNotice"
              :closable="false"
              show-icon
            />
            <svg
              class="trend-svg"
              :viewBox="CHART_VIEW_BOX"
              role="img"
              :aria-label="'CPU 与内存平均使用率趋势，' + activeTrendRange.label"
              preserveAspectRatio="xMidYMid meet"
            >
              <title>CPU 与内存平均使用率趋势，{{ activeTrendRange.label }}</title>
              <g class="trend-grid">
                <line
                  v-for="tick in trendChart.yTicks"
                  :key="`grid-${tick.value}`"
                  :x1="CHART_LEFT"
                  :x2="CHART_WIDTH - CHART_RIGHT"
                  :y1="tick.y"
                  :y2="tick.y"
                />
              </g>
              <g class="trend-y-axis">
                <text
                  v-for="tick in trendChart.yTicks"
                  :key="`y-${tick.value}`"
                  :x="CHART_LEFT - 6"
                  :y="tick.y + 3"
                  text-anchor="end"
                >
                  {{ tick.value }}%
                </text>
              </g>
              <g class="trend-x-axis">
                <text
                  v-for="tick in trendChart.xTicks"
                  :key="`x-${tick.x}-${tick.label}`"
                  :x="tick.x"
                  :y="tick.y"
                  :text-anchor="tick.anchor"
                >
                  {{ tick.label }}
                </text>
              </g>
              <path
                v-if="trendPoints.length > 1"
                class="trend-line trend-cpu-line"
                :d="trendChart.cpuPath"
              />
              <path
                v-if="trendPoints.length > 1"
                class="trend-line trend-memory-line"
                :d="trendChart.memoryPath"
              />
              <g class="trend-dots">
                <circle
                  v-for="dot in trendChart.dots"
                  :key="`cpu-dot-${dot.timestamp}`"
                  class="trend-dot trend-cpu-dot"
                  :cx="dot.x"
                  :cy="dot.cpuY"
                  r="2.5"
                />
                <circle
                  v-for="dot in trendChart.dots"
                  :key="`memory-dot-${dot.timestamp}`"
                  class="trend-dot trend-memory-dot"
                  :cx="dot.x"
                  :cy="dot.memoryY"
                  r="2.5"
                />
              </g>
            </svg>
            <div class="trend-foot">
              <span>{{ trendRangeText }}</span>
              <span>
                共 {{ trendPoints.length }} 个聚合桶 / {{ trendTotalSamples }} 个样本
                <span v-if="trendPoints.length < trendExpectedBuckets" class="text-muted">
                  （预期 {{ trendExpectedBuckets }} 桶）
                </span>
              </span>
            </div>
          </template>
        </div>
      </div>

      <NodeMetricHistoryTable :metric-rows="metricRows" :metrics-loading="metricsLoading" />
    </template>
    <el-empty
      v-else-if="!metricsLoading"
      description="暂无指标样本，Agent 上报后将自动展示"
      :image-size="60"
    />
  </div>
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

.metrics-head {
  margin-top: 20px;
}

.metrics-body {
  min-height: 120px;
}

.trend-panel {
  margin: 12px 0 16px;
  padding: 12px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
}

.trend-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.trend-title {
  font-size: 13px;
  font-weight: 600;
}

.trend-subtitle {
  margin-top: 4px;
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.trend-legend {
  display: flex;
  align-items: center;
  gap: 16px;
  margin: 10px 0 4px;
  color: var(--el-text-color-regular);
  font-size: 12px;
}

.trend-legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.trend-swatch {
  display: inline-block;
  width: 18px;
  height: 2px;
  border-radius: 1px;
}

.trend-swatch-cpu {
  background: var(--el-color-primary);
}

.trend-swatch-memory {
  background: var(--el-color-warning);
}

.trend-chart-wrap {
  min-height: 150px;
}

.trend-notice {
  margin-bottom: 8px;
}

.trend-svg {
  display: block;
  width: 100%;
  height: auto;
}

.trend-grid line {
  stroke: var(--el-border-color-lighter);
  stroke-width: 1;
}

.trend-y-axis text,
.trend-x-axis text {
  fill: var(--el-text-color-secondary);
  font-size: 10px;
}

.trend-line {
  fill: none;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 2;
}

.trend-cpu-line {
  stroke: var(--el-color-primary);
}

.trend-memory-line {
  stroke: var(--el-color-warning);
}

.trend-dot {
  stroke: var(--el-bg-color);
  stroke-width: 1;
}

.trend-cpu-dot {
  fill: var(--el-color-primary);
}

.trend-memory-dot {
  fill: var(--el-color-warning);
}

.trend-foot {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 6px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

@media (max-width: 900px) {
  .trend-head {
    flex-direction: column;
  }
}
</style>
