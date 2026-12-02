<script setup lang="ts">
import { computed } from 'vue'
import {
  formatCount,
  formatMs,
  formatRate,
  performanceWindowText,
  probeTargetText,
} from '@/composables/useMonitoringOverview'
import type { OpsPerformanceSummary, OpsProbeLatency, OpsProbeResult } from '@/types/ops'
import { formatDateTime, textOrDash } from '@/utils/format'

const props = defineProps<{
  visible: boolean
  probeResult: OpsProbeResult | null
  probeLatency: OpsProbeLatency | null
  probeLatencyLoading: boolean
  businessPerformance: OpsPerformanceSummary | null
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
}>()

const probeAllOk = computed(() => {
  const checks = props.probeResult?.checks ?? []
  return checks.length > 0 && checks.every((check) => check.ok)
})

const probeApiFailed = computed(() => {
  const result = props.probeResult
  if (!result) return false
  return result.targets?.api?.ok === false || result.api_ok === false
})

const probeApiFailures = computed(() =>
  Number(
    props.probeResult?.targets?.api?.consecutive_failures ??
      props.probeResult?.api_consecutive_failures ??
      0,
  ),
)

const probeSummary = computed(() => {
  const result = props.probeResult
  if (!result) return ''
  const home = result.targets?.root?.ok ?? result.home_ok ?? null
  const api = result.targets?.api?.ok ?? result.api_ok ?? null
  if (home !== null || api !== null) {
    const parts: string[] = []
    if (home !== null) parts.push(home ? '首页正常' : '首页异常')
    if (api !== null) {
      parts.push(api ? 'API 正常' : `API 异常（连续失败 ${probeApiFailures.value} 次）`)
    }
    return `公网探测：${parts.join('，')}`
  }
  if (!result.checks.length) return '探测未返回检查项'
  return probeAllOk.value
    ? `公网访问正常，${result.checks.length} 项检查全部通过`
    : '公网访问异常，请检查域名解析、证书与服务状态'
})

function probeTargetConsecutiveFailures(target?: string | null): string {
  if (!target) return '-'
  const value = props.probeResult?.targets?.[target]?.consecutive_failures
  return value === null || value === undefined ? '-' : String(value)
}
</script>

<template>
  <el-dialog
    :model-value="visible"
    title="节点探测结果"
    width="820px"
    destroy-on-close
    @update:model-value="emit('update:visible', $event)"
  >
    <template v-if="probeResult">
      <el-alert :type="probeAllOk ? 'success' : 'error'" :title="probeSummary" :closable="false" show-icon />
      <el-alert
        v-if="probeApiFailed"
        class="probe-api-alert"
        type="error"
        :closable="false"
        show-icon
        :title="`API 探测连续失败 ${probeApiFailures} 次；首页成功不会消除 API 告警。`"
      />
      <div class="probe-domain text-muted">探测域名：<span class="mono">{{ probeResult.domain }}</span></div>
      <el-table :data="probeResult.checks" border size="small">
        <el-table-column label="目标" width="120">
          <template #default="{ row }">{{ probeTargetText(row.target) }}</template>
        </el-table-column>
        <el-table-column label="URL" min-width="200" show-overflow-tooltip>
          <template #default="{ row }"><span class="mono">{{ row.url }}</span></template>
        </el-table-column>
        <el-table-column label="结果" width="80">
          <template #default="{ row }">
            <el-tag :type="row.ok ? 'success' : 'danger'" size="small" disable-transitions>
              {{ row.ok ? '通过' : '失败' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态码" width="80">
          <template #default="{ row }">{{ row.status_code ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="90">
          <template #default="{ row }">{{ row.latency_ms }} ms</template>
        </el-table-column>
        <el-table-column label="连续失败" width="90">
          <template #default="{ row }">{{ probeTargetConsecutiveFailures(row.target) }}</template>
        </el-table-column>
        <el-table-column label="错误" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">{{ textOrDash(row.error) }}</template>
        </el-table-column>
        <el-table-column label="检测时间" width="170">
          <template #default="{ row }">{{ formatDateTime(row.checked_at) }}</template>
        </el-table-column>
      </el-table>

      <div class="section-head probe-latency-head">近 24 小时探测耗时</div>
      <div v-loading="probeLatencyLoading">
        <el-table v-if="probeLatency?.targets?.length" :data="probeLatency.targets" border size="small">
          <el-table-column label="目标" width="120">
            <template #default="{ row }">{{ probeTargetText(row.target) }}</template>
          </el-table-column>
          <el-table-column label="样本数" width="85">
            <template #default="{ row }">{{ formatCount(row.samples) }}</template>
          </el-table-column>
          <el-table-column label="成功率" width="90">
            <template #default="{ row }">{{ formatRate(row.ok_rate) }}</template>
          </el-table-column>
          <el-table-column label="平均" width="95">
            <template #default="{ row }">{{ formatMs(row.avg_ms) }}</template>
          </el-table-column>
          <el-table-column label="P95" width="95">
            <template #default="{ row }">{{ formatMs(row.p95_ms) }}</template>
          </el-table-column>
          <el-table-column label="最大" width="95">
            <template #default="{ row }">{{ formatMs(row.max_ms) }}</template>
          </el-table-column>
          <el-table-column label="最近" width="95">
            <template #default="{ row }">{{ formatMs(row.last_latency_ms) }}</template>
          </el-table-column>
          <el-table-column label="最后检测" width="170">
            <template #default="{ row }">{{ formatDateTime(row.last_checked_at) }}</template>
          </el-table-column>
        </el-table>
        <el-empty
          v-else-if="!probeLatencyLoading"
          description="暂无探测耗时聚合数据"
          :image-size="50"
        />
      </div>
      <div v-if="businessPerformance" class="probe-compare">
        业务请求耗时：P95 {{ formatMs(businessPerformance?.p95_ms) }} / P99
        {{ formatMs(businessPerformance?.p99_ms) }}（{{ performanceWindowText(businessPerformance) }}）；
        公网探测耗时见上表。
      </div>
    </template>
    <template #footer>
      <el-button @click="emit('update:visible', false)">关闭</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.probe-api-alert {
  margin-top: 8px;
}

.probe-latency-head {
  margin: 12px 0 8px;
  font-weight: 600;
}

.probe-compare {
  margin-top: 8px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.6;
}

.probe-domain {
  margin: 10px 0;
  font-size: 12px;
}
</style>
