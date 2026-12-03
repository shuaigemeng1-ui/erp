<script setup lang="ts">
import { Refresh } from '@element-plus/icons-vue'
import { formatDateTime } from '@/utils/format'
import {
  componentStatusText,
  componentStatusType,
  formatCount,
  formatMs,
  formatRate,
  isHigh5xx,
  overallText,
  overallType,
  performanceDegradedText,
  performanceWindowText,
  probeLabel,
  probeStatusText,
  probeStatusType,
} from '@/composables/useMonitoringOverview'
import type {
  OpsMonitorComponent,
  OpsMonitoringOverall,
  OpsPerformanceRoute,
  OpsPerformanceSummary,
  OpsPublicProbeSummary,
} from '@/types/ops'

withDefaults(
  defineProps<{
    loading?: boolean
    overall: OpsMonitoringOverall
    checkedAt?: string | null
    components: OpsMonitorComponent[]
    derived?: boolean
    performance: OpsPerformanceSummary | null
    routes: OpsPerformanceRoute[]
    publicProbes: OpsPublicProbeSummary[]
    showMonitoring: boolean
    variant?: 'card' | 'drawer'
  }>(),
  {
    loading: false,
    checkedAt: null,
    derived: false,
    variant: 'card',
  },
)

const emit = defineEmits<{
  refresh: []
}>()
</script>

<template>
  <el-card
    v-if="variant === 'card' && showMonitoring"
    v-loading="loading"
    shadow="never"
    class="page-card monitor-card"
  >
    <div class="table-toolbar">
      <div class="section-title">
        监控总览
        <el-tag :type="overallType(overall)" size="small" disable-transitions>
          {{ overallText(overall) }}
        </el-tag>
        <span v-if="checkedAt" class="text-muted">
          检查时间 {{ formatDateTime(checkedAt) }}
        </span>
      </div>
      <div class="toolbar-actions">
        <el-button :icon="Refresh" :loading="loading" @click="emit('refresh')">
          刷新监控
        </el-button>
      </div>
    </div>

    <div v-if="components.length" class="monitor-grid">
      <div v-for="component in components" :key="component.key" class="monitor-card-item">
        <div class="monitor-card-head">
          <span class="monitor-card-name">{{ component.label }}</span>
          <el-tag :type="componentStatusType(component.status)" size="small" disable-transitions>
            {{ componentStatusText(component.status) }}
          </el-tag>
        </div>
        <div class="monitor-card-meta">
          <span
            v-if="component.latency_ms !== null && component.latency_ms !== undefined"
            class="mono"
          >
            {{ formatMs(component.latency_ms) }}
          </span>
          <span v-else-if="component.last_heartbeat_at" class="text-muted">
            心跳 {{ formatDateTime(component.last_heartbeat_at) }}
          </span>
          <span v-else class="text-muted">-</span>
        </div>
        <div v-if="component.message" class="monitor-card-detail" :title="component.message">
          {{ component.message }}
        </div>
      </div>
    </div>

    <div class="monitor-detail-grid">
      <div class="monitor-detail-card">
        <div class="monitor-detail-title">
          业务请求耗时
          <span class="text-muted">{{ performanceWindowText(performance) }}</span>
        </div>
        <template v-if="performance">
          <el-alert
            v-if="performance.degraded"
            class="monitor-alert"
            type="warning"
            :closable="false"
            show-icon
            :title="performanceDegradedText(performance)"
          />
          <div class="monitor-metric-grid">
            <div class="monitor-metric">
              <div class="monitor-metric-label">请求量</div>
              <div class="monitor-metric-value">{{ formatCount(performance.request_count) }}</div>
            </div>
            <div class="monitor-metric">
              <div class="monitor-metric-label">5xx 比例</div>
              <div
                class="monitor-metric-value"
                :class="{ 'is-danger': isHigh5xx(performance.rate_5xx) }"
              >
                {{ formatRate(performance.rate_5xx) }}
              </div>
              <div class="monitor-metric-sub">
                {{ formatCount(performance.error_5xx) }} 个 5xx
              </div>
            </div>
            <div class="monitor-metric">
              <div class="monitor-metric-label">P95 耗时</div>
              <div class="monitor-metric-value">{{ formatMs(performance.p95_ms) }}</div>
            </div>
            <div class="monitor-metric">
              <div class="monitor-metric-label">P99 耗时</div>
              <div class="monitor-metric-value">{{ formatMs(performance.p99_ms) }}</div>
            </div>
          </div>

          <el-table
            v-if="routes.length"
            :data="routes"
            border
            size="small"
            max-height="240"
            class="route-table"
          >
            <el-table-column label="路由" min-width="240" show-overflow-tooltip>
              <template #default="{ row }"><span class="mono">{{ row.route }}</span></template>
            </el-table-column>
            <el-table-column prop="method" label="方法" width="80" />
            <el-table-column label="请求量" width="95">
              <template #default="{ row }">{{ formatCount(row.request_count) }}</template>
            </el-table-column>
            <el-table-column label="5xx" width="80">
              <template #default="{ row }">{{ formatCount(row.error_5xx) }}</template>
            </el-table-column>
            <el-table-column label="P95" width="100">
              <template #default="{ row }">{{ formatMs(row.p95_ms) }}</template>
            </el-table-column>
            <el-table-column label="P99" width="100">
              <template #default="{ row }">{{ formatMs(row.p99_ms) }}</template>
            </el-table-column>
          </el-table>
          <el-empty v-else description="暂无路由级指标" :image-size="50" />
        </template>
        <el-empty v-else description="暂无业务请求性能数据" :image-size="50" />
      </div>

      <div class="monitor-detail-card">
        <div class="monitor-detail-title">公网探测耗时</div>
        <div v-if="publicProbes.length" class="probe-latency-list">
          <div
            v-for="probe in publicProbes"
            :key="`${probe.node_id ?? ''}-${probe.target}-${probe.domain ?? ''}`"
            class="probe-latency-row"
          >
            <div class="probe-latency-label">
              <span>{{ probeLabel(probe) }}</span>
              <el-tag :type="probeStatusType(probe)" size="small" disable-transitions>
                {{ probeStatusText(probe) }}
              </el-tag>
            </div>
            <div class="probe-latency-meta">
              <span class="mono">{{ formatMs(probe.latency_ms) }}</span>
              <span v-if="typeof probe.total_nodes === 'number'" class="text-muted">
                节点 {{ probe.ok_nodes ?? 0 }}/{{ probe.total_nodes }} 正常
              </span>
              <span v-else-if="probe.consecutive_failures" class="text-danger">
                连续失败 {{ probe.consecutive_failures }} 次
              </span>
              <span class="text-muted">{{ formatDateTime(probe.checked_at) }}</span>
            </div>
          </div>
        </div>
        <el-empty v-else description="暂无公网探测数据" :image-size="50" />
      </div>
    </div>
  </el-card>

  <template v-else-if="variant === 'drawer'">
    <div class="section-head">
      <span>
        监控分项与请求性能
        <el-tag
          v-if="components.length"
          :type="overallType(overall)"
          size="small"
          disable-transitions
        >
          {{ overallText(overall) }}
        </el-tag>
        <span v-if="checkedAt" class="text-muted">
          检查时间 {{ formatDateTime(checkedAt) }}
        </span>
      </span>
      <el-button text type="primary" size="small" :loading="loading" @click="emit('refresh')">
        刷新监控
      </el-button>
    </div>

    <template v-if="showMonitoring">
      <div v-if="components.length" class="monitor-grid">
        <div v-for="component in components" :key="component.key" class="monitor-card-item">
          <div class="monitor-card-head">
            <span class="monitor-card-name">{{ component.label }}</span>
            <el-tag :type="componentStatusType(component.status)" size="small" disable-transitions>
              {{ componentStatusText(component.status) }}
            </el-tag>
          </div>
          <div class="monitor-card-meta">
            <span
              v-if="component.latency_ms !== null && component.latency_ms !== undefined"
              class="mono"
            >
              {{ formatMs(component.latency_ms) }}
            </span>
            <span v-else-if="component.last_heartbeat_at" class="text-muted">
              心跳 {{ formatDateTime(component.last_heartbeat_at) }}
            </span>
            <span v-else class="text-muted">-</span>
          </div>
          <div v-if="component.message" class="monitor-card-detail" :title="component.message">
            {{ component.message }}
          </div>
        </div>
      </div>
      <div v-if="derived" class="form-tip">
        监控分项接口未返回数据，当前按节点 Docker 容器状态推导（点击「查看指标」后更新）。
      </div>

      <div class="monitor-detail-grid">
        <div class="monitor-detail-card">
          <div class="monitor-detail-title">
            业务请求耗时
            <span class="text-muted">{{ performanceWindowText(performance) }}</span>
          </div>
          <template v-if="performance">
            <el-alert
              v-if="performance.degraded"
              class="monitor-alert"
              type="warning"
              :closable="false"
              show-icon
              :title="performanceDegradedText(performance)"
            />
            <div class="monitor-metric-grid">
              <div class="monitor-metric">
                <div class="monitor-metric-label">请求量</div>
                <div class="monitor-metric-value">{{ formatCount(performance.request_count) }}</div>
              </div>
              <div class="monitor-metric">
                <div class="monitor-metric-label">5xx 比例</div>
                <div
                  class="monitor-metric-value"
                  :class="{ 'is-danger': isHigh5xx(performance.rate_5xx) }"
                >
                  {{ formatRate(performance.rate_5xx) }}
                </div>
                <div class="monitor-metric-sub">
                  {{ formatCount(performance.error_5xx) }} 个 5xx
                </div>
              </div>
              <div class="monitor-metric">
                <div class="monitor-metric-label">P95 耗时</div>
                <div class="monitor-metric-value">{{ formatMs(performance.p95_ms) }}</div>
              </div>
              <div class="monitor-metric">
                <div class="monitor-metric-label">P99 耗时</div>
                <div class="monitor-metric-value">{{ formatMs(performance.p99_ms) }}</div>
              </div>
            </div>
            <el-table
              v-if="routes.length"
              :data="routes"
              border
              size="small"
              max-height="220"
            >
              <el-table-column label="路由" min-width="220" show-overflow-tooltip>
                <template #default="{ row }"><span class="mono">{{ row.route }}</span></template>
              </el-table-column>
              <el-table-column prop="method" label="方法" width="80" />
              <el-table-column label="请求量" width="90">
                <template #default="{ row }">{{ formatCount(row.request_count) }}</template>
              </el-table-column>
              <el-table-column label="5xx" width="75">
                <template #default="{ row }">{{ formatCount(row.error_5xx) }}</template>
              </el-table-column>
              <el-table-column label="P95" width="95">
                <template #default="{ row }">{{ formatMs(row.p95_ms) }}</template>
              </el-table-column>
              <el-table-column label="P99" width="95">
                <template #default="{ row }">{{ formatMs(row.p99_ms) }}</template>
              </el-table-column>
            </el-table>
            <div v-else class="text-muted">暂无路由级指标</div>
          </template>
          <div v-else class="text-muted">暂无业务请求性能数据</div>
        </div>

        <div class="monitor-detail-card">
          <div class="monitor-detail-title">公网探测耗时</div>
          <div v-if="publicProbes.length" class="probe-latency-list">
            <div
              v-for="probe in publicProbes"
              :key="`${probe.node_id ?? ''}-${probe.target}-${probe.domain ?? ''}`"
              class="probe-latency-row"
            >
              <div class="probe-latency-label">
                <span>{{ probeLabel(probe) }}</span>
                <el-tag :type="probeStatusType(probe)" size="small" disable-transitions>
                  {{ probeStatusText(probe) }}
                </el-tag>
              </div>
              <div class="probe-latency-meta">
                <span class="mono">{{ formatMs(probe.latency_ms) }}</span>
                <span v-if="typeof probe.total_nodes === 'number'" class="text-muted">
                  节点 {{ probe.ok_nodes ?? 0 }}/{{ probe.total_nodes }} 正常
                </span>
                <span v-else-if="probe.consecutive_failures" class="text-danger">
                  连续失败 {{ probe.consecutive_failures }} 次
                </span>
                <span class="text-muted">{{ formatDateTime(probe.checked_at) }}</span>
              </div>
            </div>
          </div>
          <div v-else class="text-muted">暂无公网探测数据</div>
        </div>
      </div>
    </template>
    <el-empty
      v-else-if="!loading"
      description="后端未提供监控/性能接口，或暂无数据"
      :image-size="60"
    />
  </template>
</template>

<style scoped>
.section-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 15px;
  font-weight: 600;
}

.section-title .text-muted {
  font-weight: 400;
}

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

.monitor-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(195px, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

.monitor-card-item {
  min-width: 0;
  padding: 12px 14px;
  background: var(--app-surface-subtle);
  border: 1px solid var(--app-border);
  border-radius: 10px;
}

.monitor-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.monitor-card-name {
  overflow: hidden;
  font-size: 13px;
  font-weight: 600;
  color: var(--app-text);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.monitor-card-meta {
  margin-top: 6px;
  color: var(--app-muted);
  font-size: 12px;
}

.monitor-card-detail {
  margin-top: 4px;
  overflow: hidden;
  color: var(--app-muted);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.monitor-detail-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.monitor-detail-card {
  min-width: 0;
  padding: 14px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--app-surface);
}

.monitor-detail-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--app-text);
}

.monitor-detail-title .text-muted {
  font-weight: 400;
  font-size: 12px;
}

.monitor-metric-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 10px;
}

.monitor-metric {
  padding: 10px 12px;
  background: var(--app-surface-subtle);
  border: 1px solid var(--app-border-soft);
  border-radius: 8px;
}

.monitor-metric-label {
  color: var(--app-muted);
  font-size: 12px;
}

.monitor-metric-value {
  margin-top: 4px;
  font-size: 18px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  line-height: 1.2;
}

.monitor-metric-value.is-danger {
  color: var(--el-color-danger);
}

.monitor-metric-sub {
  margin-top: 2px;
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.monitor-alert {
  margin-bottom: 8px;
}

.route-table {
  margin-top: 8px;
}

.probe-latency-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.probe-latency-row {
  padding: 8px 10px;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;
}

.probe-latency-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}

.probe-latency-meta {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 4px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.text-danger {
  color: var(--el-color-danger);
}

@media (max-width: 900px) {
  .monitor-detail-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .monitor-metric-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
