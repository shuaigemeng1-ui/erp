<script setup lang="ts">
import { computed, reactive } from 'vue'
import { useRouter } from 'vue-router'
import {
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  CircleCheckFilled,
  CircleCloseFilled,
  InfoFilled,
  QuestionFilled,
  WarningFilled,
} from '@element-plus/icons-vue'
import StatCard from '@/components/common/StatCard.vue'
import StatusBarStrip from './StatusBarStrip.vue'
import { componentStatusText, componentStatusType } from '@/composables/useMonitoringOverview'
import { formatDateTime } from '@/utils/format'
import type { OpsMonitorComponentStatus, OpsStatusBoard, OpsStatusRange } from '@/types/ops'

const props = defineProps<{
  board: OpsStatusBoard | null
  range: OpsStatusRange
  loading: boolean
}>()

const emit = defineEmits<{
  'update:range': [value: OpsStatusRange]
  refresh: []
  'open-webhook': []
}>()

const router = useRouter()
const expanded = reactive<Record<string, boolean>>({
  webhook_pipeline: false,
  business_api: false,
  public_edge: false,
  server_nodes: false,
  core_infra: false,
})

function toggleExpand(key: string): void {
  expanded[key] = !expanded[key]
}

const rangeOrder: OpsStatusRange[] = ['24h', '7d', '30d']

function stepRange(delta: -1 | 1): void {
  const idx = rangeOrder.indexOf(props.range)
  const next = rangeOrder[idx + delta]
  if (next) emit('update:range', next)
}

function formatPeriodLabel(board: OpsStatusBoard | null): string {
  if (!board?.period_start || !board?.period_end) return '-'
  const s = new Date(board.period_start)
  const e = new Date(board.period_end)
  if (Number.isNaN(s.getTime()) || Number.isNaN(e.getTime())) return board.range_label
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${s.getFullYear()}年${pad(s.getMonth() + 1)}月${pad(s.getDate())}日 - ${e.getFullYear()}年${pad(e.getMonth() + 1)}月${pad(e.getDate())}日`
}

function formatPct(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '暂无数据'
  return `${value.toFixed(2)}%`
}

function statusColorClass(status: string | undefined): string {
  if (status === 'operational' || status === 'healthy') return 'is-ok'
  if (status === 'minor' || status === 'degraded') return 'is-warn'
  if (status === 'outage' || status === 'unhealthy') return 'is-err'
  return 'is-muted'
}

const kpis = computed(() => props.board?.kpis)

const bannerClass = computed(() => {
  const overall = props.board?.overall
  if (overall === 'unhealthy') return 'banner-unhealthy'
  if (overall === 'degraded') return 'banner-degraded'
  return 'banner-healthy'
})

function toneForPct(rate: number | null | undefined): 'default' | 'success' | 'warning' | 'danger' {
  if (rate === null || rate === undefined) return 'default'
  if (rate >= 99) return 'success'
  if (rate >= 95) return 'warning'
  return 'danger'
}

const webhookTone = computed(() => toneForPct(kpis.value?.webhook_success_rate))
const businessTone = computed(() => toneForPct(kpis.value?.business_success_rate))
const edgeTone = computed(() => toneForPct(kpis.value?.public_availability_pct))
</script>

<template>
  <div v-loading="loading" class="status-board">
    <!-- 顶部状态横幅 -->
    <div class="status-hero-banner" :class="bannerClass">
      <div class="hero-left">
        <el-icon class="hero-icon">
          <CircleCloseFilled v-if="board?.overall === 'unhealthy'" />
          <WarningFilled v-else-if="board?.overall === 'degraded'" />
          <CircleCheckFilled v-else />
        </el-icon>
        <div>
          <div class="hero-title">{{ board?.overall_title || '正在加载系统状态...' }}</div>
          <div class="hero-subtitle">
            {{ board?.overall_subtitle || '正在汇总全链路 Webhook、业务请求与节点探针指标。' }}
          </div>
        </div>
      </div>
      <div v-if="board?.checked_at" class="hero-meta num">
        更新于 {{ formatDateTime(board.checked_at) }}
      </div>
    </div>

    <!-- 核心 KPI 指标卡 -->
    <div v-if="kpis" class="stat-grid status-kpi-grid">
      <StatCard
        label="Webhook 成功率"
        :value="formatPct(kpis.webhook_success_rate)"
        :hint="`网关投递 ${kpis.webhook_delivered} · 失败 ${kpis.webhook_failed} · 写入订单 ${kpis.webhook_orders_written}`"
        :tone="webhookTone"
        clickable
        @click="emit('open-webhook')"
      />
      <StatCard
        label="业务请求成功率"
        :value="formatPct(kpis.business_success_rate)"
        :hint="`近24h 请求 ${kpis.business_requests} · 5xx ${kpis.business_5xx} · P95 ${kpis.business_p95_ms ?? '-'}ms`"
        :tone="businessTone"
      />
      <StatCard
        label="公网探测可用性"
        :value="formatPct(kpis.public_availability_pct)"
        :hint="`累计探测 ${kpis.probe_samples} 次 · 平均 ${kpis.probe_avg_ms ?? '-'}ms`"
        :tone="edgeTone"
      />
      <StatCard
        label="活跃告警 / 在线节点"
        :value="`${kpis.open_alerts} 条告警`"
        :hint="`在线节点 ${kpis.online_nodes}/${kpis.total_nodes} · 点击前往处理`"
        :tone="kpis.open_alerts > 0 ? 'danger' : 'primary'"
        clickable
        @click="router.push('/platform/instances?tab=alerts')"
      />
    </div>

    <!-- 主「系统状态」时间轴面板 -->
    <el-card shadow="never" class="page-card status-main-card">
      <div class="status-card-header">
        <div class="status-card-title">系统状态</div>
        <div class="status-card-controls">
          <div class="period-nav">
            <el-button
              text
              size="small"
              :icon="ArrowLeft"
              :disabled="range === '24h'"
              aria-label="缩短窗口"
              @click="stepRange(-1)"
            />
            <span class="period-text num">{{ formatPeriodLabel(board) }}</span>
            <el-button
              text
              size="small"
              :icon="ArrowRight"
              :disabled="range === '30d'"
              aria-label="拉长窗口"
              @click="stepRange(1)"
            />
          </div>
          <el-radio-group
            :model-value="range"
            size="small"
            @update:model-value="(val) => emit('update:range', val as OpsStatusRange)"
          >
            <el-radio-button value="24h">24小时</el-radio-button>
            <el-radio-button value="7d">7天</el-radio-button>
            <el-radio-button value="30d">30天</el-radio-button>
          </el-radio-group>
        </div>
      </div>

      <div v-if="board?.services?.length" class="service-list">
        <div
          v-for="svc in board.services"
          :key="svc.key"
          class="service-row"
        >
          <div class="service-head">
            <div class="service-title-group">
              <el-icon class="service-status-icon" :class="statusColorClass(svc.status)">
                <CircleCloseFilled v-if="svc.status === 'outage'" />
                <WarningFilled v-else-if="svc.status === 'minor' || svc.status === 'degraded'" />
                <QuestionFilled v-else-if="svc.status === 'unknown'" />
                <CircleCheckFilled v-else />
              </el-icon>
              <span class="service-name">{{ svc.name }}</span>
              <el-tooltip :content="svc.description" placement="top">
                <el-icon class="service-info-icon"><InfoFilled /></el-icon>
              </el-tooltip>
              <button
                v-if="svc.components?.length"
                type="button"
                class="component-toggle-btn"
                @click="toggleExpand(svc.key)"
              >
                <span>{{ svc.components.length }} 个组件</span>
                <el-icon class="toggle-chevron" :class="{ rotated: expanded[svc.key] }">
                  <ArrowDown />
                </el-icon>
              </button>
            </div>
            <div class="service-pct num">
              <template v-if="svc.availability_pct !== null">
                {{ svc.availability_pct.toFixed(2) }}% {{ svc.metric_label }}
              </template>
              <template v-else>暂无数据</template>
            </div>
          </div>

          <div class="service-summary-line">
            {{ svc.summary }}
          </div>

          <StatusBarStrip
            :buckets="svc.buckets"
            :metric-label="svc.metric_label"
          />

          <!-- 展开子组件详情 -->
          <div v-if="expanded[svc.key] && svc.components?.length" class="subcomponent-list">
            <div
              v-for="sub in svc.components"
              :key="sub.key"
              class="subcomponent-item"
            >
              <div class="subcomponent-head">
                <div class="subcomponent-left">
                  <el-icon class="sub-icon" :class="statusColorClass(sub.status)">
                    <CircleCloseFilled v-if="sub.status === 'outage'" />
                    <WarningFilled v-else-if="sub.status === 'minor' || sub.status === 'degraded'" />
                    <QuestionFilled v-else-if="sub.status === 'unknown'" />
                    <CircleCheckFilled v-else />
                  </el-icon>
                  <span class="sub-name">{{ sub.name }}</span>
                  <span class="sub-summary text-muted">{{ sub.summary }}</span>
                </div>
                <div class="sub-pct num text-muted">
                  {{ sub.availability_pct !== null ? `${sub.availability_pct.toFixed(2)}% ${svc.metric_label}` : '暂无数据' }}
                </div>
              </div>
              <StatusBarStrip
                :buckets="sub.buckets"
                :metric-label="svc.metric_label"
                compact
              />
            </div>
          </div>
        </div>
      </div>

      <el-empty v-else-if="!loading" description="暂无监控数据" :image-size="60" />

      <div class="status-legend">
        <span class="legend-item"><i class="dot is-op" />运行正常 (≥99%)</span>
        <span class="legend-item"><i class="dot is-min" />轻微波动 (95–99%)</span>
        <span class="legend-item"><i class="dot is-deg" />性能降级 (85–95%)</span>
        <span class="legend-item"><i class="dot is-out" />服务故障 (&lt;85%)</span>
        <span class="legend-item"><i class="dot is-nodata" />暂无采样</span>
        <span class="legend-tip text-muted">提示：鼠标悬停任意色条可查看该时段请求量、成功率与延迟明细</span>
      </div>
    </el-card>

    <!-- 底层辅助视图：高频业务路由耗时 + 核心组件实时心跳 -->
    <div class="detail-panels-grid">
      <el-card shadow="never" class="page-card">
        <div class="subpanel-header">
          <span>业务高频接口性能（近 24 小时）</span>
          <span class="text-muted num" style="font-size: 12px">
            P95 {{ kpis?.business_p95_ms ?? '-' }}ms
          </span>
        </div>
        <el-table
          v-if="board?.top_routes?.length"
          :data="board.top_routes"
          size="small"
          border
          max-height="300"
        >
          <el-table-column label="接口路由" min-width="210" show-overflow-tooltip>
            <template #default="{ row }">
              <el-tag size="small" type="info" style="margin-right: 6px">{{ row.method || 'GET' }}</el-tag>
              <span class="mono">{{ row.route }}</span>
            </template>
          </el-table-column>
          <el-table-column label="请求量" width="85" align="right">
            <template #default="{ row }"><span class="num">{{ row.request_count ?? 0 }}</span></template>
          </el-table-column>
          <el-table-column label="5xx" width="70" align="right">
            <template #default="{ row }">
              <span class="num" :style="{ color: (row.error_5xx ?? 0) > 0 ? 'var(--erp-danger)' : undefined }">
                {{ row.error_5xx ?? 0 }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="平均耗时" width="90" align="right">
            <template #default="{ row }"><span class="num">{{ row.avg_ms ?? '-' }}ms</span></template>
          </el-table-column>
          <el-table-column label="P95" width="90" align="right">
            <template #default="{ row }"><span class="num">{{ row.p95_ms ?? '-' }}ms</span></template>
          </el-table-column>
        </el-table>
        <el-empty v-else description="近 24 小时内暂无业务请求记录" :image-size="48" />
      </el-card>

      <el-card shadow="never" class="page-card">
        <div class="subpanel-header">
          <span>核心运行组件实时检查</span>
          <span class="text-muted" style="font-size: 12px">{{ board?.components?.length ?? 0 }} 项</span>
        </div>
        <div v-if="board?.components?.length" class="infra-list">
          <div
            v-for="comp in board.components"
            :key="String(comp.name || comp.key)"
            class="infra-item"
          >
            <div class="infra-item-main">
              <span class="infra-label">{{ comp.label || comp.name }}</span>
              <span class="infra-msg text-muted">{{ comp.message || '-' }}</span>
            </div>
            <div class="infra-item-right">
              <span v-if="comp.latency_ms !== null && comp.latency_ms !== undefined" class="mono text-muted" style="font-size: 12px">
                {{ comp.latency_ms }}ms
              </span>
              <el-tag :type="componentStatusType((comp.status || 'unknown') as OpsMonitorComponentStatus)" size="small" disable-transitions>
                {{ componentStatusText((comp.status || 'unknown') as OpsMonitorComponentStatus) }}
              </el-tag>
            </div>
          </div>
        </div>
        <el-empty v-else description="暂无组件状态" :image-size="48" />
      </el-card>
    </div>
  </div>
</template>

<style scoped>
.status-board {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.status-hero-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 18px 22px;
  border-radius: 12px;
  border: 1px solid transparent;
}

.status-hero-banner.banner-healthy {
  background: #dcfce7;
  border-color: #bbf7d0;
  color: #14532d;
}

.status-hero-banner.banner-degraded {
  background: #fef3c7;
  border-color: #fde68a;
  color: #78350f;
}

.status-hero-banner.banner-unhealthy {
  background: #fee2e2;
  border-color: #fecaca;
  color: #7f1d1d;
}

.hero-left {
  display: flex;
  align-items: center;
  gap: 14px;
}

.hero-icon {
  font-size: 28px;
  flex-shrink: 0;
}

.banner-healthy .hero-icon {
  color: #16a34a;
}
.banner-degraded .hero-icon {
  color: #d97706;
}
.banner-unhealthy .hero-icon {
  color: #dc2626;
}

.hero-title {
  font-size: 17px;
  font-weight: 700;
  line-height: 1.3;
}

.hero-subtitle {
  margin-top: 3px;
  font-size: 13px;
  opacity: 0.88;
}

.hero-meta {
  font-size: 12px;
  opacity: 0.8;
  white-space: nowrap;
}

.status-kpi-grid {
  margin-bottom: 0;
}

.status-card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--erp-border);
}

.status-card-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--erp-text);
}

.status-card-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.period-nav {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--erp-text-sub);
  font-size: 13px;
}

.period-text {
  min-width: 190px;
  text-align: center;
}

.service-list {
  display: flex;
  flex-direction: column;
}

.service-row {
  padding: 18px 4px;
  border-bottom: 1px solid var(--erp-border-subtle);
}

.service-row:last-child {
  border-bottom: none;
}

.service-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 4px;
}

.service-title-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.service-status-icon,
.sub-icon {
  font-size: 18px;
  flex-shrink: 0;
}

.sub-icon {
  font-size: 15px;
}

.is-ok {
  color: #16a34a;
}
.is-warn {
  color: #d97706;
}
.is-err {
  color: #dc2626;
}
.is-muted {
  color: #94a3b8;
}

.service-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--erp-text);
}

.service-info-icon {
  font-size: 14px;
  color: var(--erp-text-muted);
  cursor: help;
}

.component-toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 8px;
  border: 1px solid var(--erp-border);
  border-radius: 999px;
  background: var(--erp-surface-subtle);
  color: var(--erp-text-sub);
  font-size: 12px;
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.component-toggle-btn:hover {
  background: #e2e8f0;
  color: var(--erp-text);
}

.toggle-chevron {
  transition: transform 0.2s ease;
}

.toggle-chevron.rotated {
  transform: rotate(180deg);
}

.service-pct {
  font-size: 13px;
  font-weight: 600;
  color: var(--erp-text-sub);
  white-space: nowrap;
}

.service-summary-line {
  font-size: 12px;
  color: var(--erp-text-muted);
  margin: 0 0 8px 26px;
}

.subcomponent-list {
  margin-top: 12px;
  margin-left: 12px;
  padding: 10px 14px;
  border-left: 2px solid var(--erp-border);
  background: var(--erp-surface-subtle);
  border-radius: 0 8px 8px 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.subcomponent-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.subcomponent-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.subcomponent-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.sub-name {
  font-size: 13px;
  font-weight: 500;
  color: var(--erp-text);
}

.sub-summary {
  font-size: 12px;
}

.sub-pct {
  font-size: 12px;
  white-space: nowrap;
}

.status-legend {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 16px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--erp-border-subtle);
  font-size: 12px;
  color: var(--erp-text-sub);
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.dot {
  display: inline-block;
  width: 8px;
  height: 14px;
  border-radius: 2px;
}

.dot.is-op {
  background: #22c55e;
}
.dot.is-min {
  background: #eab308;
}
.dot.is-deg {
  background: #f97316;
}
.dot.is-out {
  background: #ef4444;
}
.dot.is-nodata {
  background: #e5e7eb;
}

.legend-tip {
  margin-left: auto;
  font-size: 12px;
}

.detail-panels-grid {
  display: grid;
  grid-template-columns: 1.4fr 1fr;
  gap: 16px;
}

@media (max-width: 1024px) {
  .detail-panels-grid {
    grid-template-columns: 1fr;
  }
}

.subpanel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 14px;
  font-weight: 600;
  color: var(--erp-text);
  margin-bottom: 12px;
}

.infra-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.infra-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--erp-border-subtle);
  border-radius: 8px;
  background: var(--erp-surface-subtle);
}

.infra-item-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.infra-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--erp-text);
}

.infra-msg {
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.infra-item-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
</style>
