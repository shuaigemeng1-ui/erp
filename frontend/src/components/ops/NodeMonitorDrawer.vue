<script setup lang="ts">
import { computed, ref } from 'vue'
import { opsApi, type OpsRelease } from '@/api/ops'
import { useMonitoringOverview } from '@/composables/useMonitoringOverview'
import MonitoringOverviewPanel from './MonitoringOverviewPanel.vue'
import NodeEnrollmentDialog from './NodeEnrollmentDialog.vue'
import NodeListTable from './NodeListTable.vue'
import NodeMaintenancePanel from './NodeMaintenancePanel.vue'
import NodeProbeResultDialog from './NodeProbeResultDialog.vue'
import NodeTrendCharts, { type TrendRangeKey } from './NodeTrendCharts.vue'
import IdCopy from '@/components/IdCopy.vue'
import { formatDateTime, textOrDash } from '@/utils/format'
import type {
  OpsInstance,
  OpsNodeAggregates,
  OpsNodeEnrollment,
  OpsNodeMetric,
  OpsNodeMetrics,
  OpsProbeLatency,
  OpsProbeResult,
  OpsServerNode,
} from '@/types/ops'
import {
  actualVersionFor,
  centerOperationsBlockedReason,
  deploymentModeText,
  deploymentModeType,
  environmentText,
  instanceStatusText,
  instanceTagType,
  migrationStatusText,
  migrationStatusType,
  upgradeStatusText,
  upgradeStatusType,
} from './opsFormatters'

const TREND_RANGE_MAP: Record<TrendRangeKey, { resolution: '5m' | '1h'; hours: number }> = {
  '1h': { resolution: '5m', hours: 1 },
  '24h': { resolution: '5m', hours: 24 },
  '7d': { resolution: '1h', hours: 168 },
  '30d': { resolution: '1h', hours: 720 },
}

const props = defineProps<{
  releases: OpsRelease[]
}>()

const emit = defineEmits<{
  edit: [instance: OpsInstance]
  'open-ssh': [node: OpsServerNode]
  changed: []
}>()

const drawerVisible = ref(false)
const detailLoading = ref(false)
const currentInstance = ref<OpsInstance | null>(null)
const nodes = ref<OpsServerNode[]>([])
const maintenancePanelRef = ref<InstanceType<typeof NodeMaintenancePanel> | null>(null)
let detailRequestSeq = 0

const drawerTitle = computed(() =>
  currentInstance.value ? `实例详情：${currentInstance.value.name}` : '实例详情',
)

const selectedNode = ref<OpsServerNode | null>(null)
const metricsData = ref<OpsNodeMetrics | null>(null)
const metricsLoading = ref(false)
const metricsMinutes = 60
let metricsRequestSeq = 0

const trendRangeKey = ref<TrendRangeKey>('1h')
const aggregatesData = ref<OpsNodeAggregates | null>(null)
const aggregatesLoading = ref(false)
let aggregatesRequestSeq = 0

const latestMetric = computed<OpsNodeMetric | null>(
  () => metricsData.value?.latest ?? selectedNode.value?.latest_metric ?? null,
)

const {
  monitoringLoading,
  monitoringComponents,
  monitoringDerived,
  monitoringOverall,
  businessPerformance,
  publicProbes,
  monitoringCheckedAt,
  showMonitoring,
  performanceRoutes,
  loadMonitoring,
  resetMonitoring,
} = useMonitoringOverview({
  instance: currentInstance,
  latestMetric,
})

function targetReleaseCommit(instance: OpsInstance): string {
  const release = instance.target_version
    ? props.releases.find((item) => item.version === instance.target_version) ?? null
    : props.releases.find((item) => item.status === 'active') ?? props.releases[0] ?? null
  const commit = (release?.commit_sha ?? '').trim()
  return commit || '-'
}

const enrollmentVisible = ref(false)
const enrollmentLoading = ref(false)
const enrollment = ref<OpsNodeEnrollment | null>(null)

async function generateEnrollment(): Promise<void> {
  const instance = currentInstance.value
  if (!instance) return
  enrollmentLoading.value = true
  try {
    enrollment.value = await opsApi.createNodeEnrollment(instance.id)
    enrollmentVisible.value = true
    emit('changed')
  } finally {
    enrollmentLoading.value = false
  }
}

const probingNodeId = ref('')
const probeVisible = ref(false)
const probeResult = ref<OpsProbeResult | null>(null)
const probeLatency = ref<OpsProbeLatency | null>(null)
const probeLatencyLoading = ref(false)

async function loadProbeLatency(node: OpsServerNode): Promise<void> {
  probeLatencyLoading.value = true
  try {
    probeLatency.value = await opsApi.probeLatency(node.id, 24, true)
  } catch {
    probeLatency.value = null
  } finally {
    probeLatencyLoading.value = false
  }
}

async function probeNode(node: OpsServerNode): Promise<void> {
  probingNodeId.value = node.id
  probeResult.value = null
  probeLatency.value = null
  try {
    probeResult.value = await opsApi.probeNode(node.id)
    probeVisible.value = true
    void loadProbeLatency(node)
    emit('changed')
  } finally {
    probingNodeId.value = ''
  }
}

async function loadAggregates(node: OpsServerNode): Promise<void> {
  const seq = ++aggregatesRequestSeq
  const range = TREND_RANGE_MAP[trendRangeKey.value]
  aggregatesLoading.value = true
  aggregatesData.value = null
  try {
    const data = await opsApi.nodeAggregates(node.id, range.resolution, range.hours)
    if (seq !== aggregatesRequestSeq) return
    aggregatesData.value = data
  } catch {
    if (seq === aggregatesRequestSeq) aggregatesData.value = null
  } finally {
    if (seq === aggregatesRequestSeq) aggregatesLoading.value = false
  }
}

function handleTrendRangeChange(key: TrendRangeKey): void {
  trendRangeKey.value = key
  if (selectedNode.value) void loadAggregates(selectedNode.value)
}

async function loadNodeMetrics(node: OpsServerNode): Promise<void> {
  const seq = ++metricsRequestSeq
  selectedNode.value = node
  metricsLoading.value = true
  metricsData.value = null
  void loadAggregates(node)
  try {
    const data = await opsApi.nodeMetrics(node.id, metricsMinutes)
    if (seq !== metricsRequestSeq) return
    metricsData.value = data
  } catch {
    // 统一请求层已经展示错误
  } finally {
    if (seq === metricsRequestSeq) metricsLoading.value = false
  }
}

async function loadDetail(instanceId: string): Promise<void> {
  const seq = ++detailRequestSeq
  detailLoading.value = true
  try {
    const [detail, nodeList] = await Promise.all([opsApi.instance(instanceId), opsApi.nodes(instanceId)])
    if (seq !== detailRequestSeq) return
    currentInstance.value = detail
    nodes.value = nodeList
    void maintenancePanelRef.value?.load(detail.id)
    if (selectedNode.value) {
      selectedNode.value = nodeList.find((node) => node.id === selectedNode.value?.id) ?? selectedNode.value
    }
  } catch {
    // 统一请求层已经展示错误，这里保留当前已加载内容
  } finally {
    if (seq === detailRequestSeq) detailLoading.value = false
  }
}

function open(row: OpsInstance): void {
  drawerVisible.value = true
  currentInstance.value = row
  nodes.value = []
  selectedNode.value = null
  metricsData.value = null
  metricsLoading.value = false
  aggregatesData.value = null
  resetMonitoring()
  void loadDetail(row.id)
  void loadMonitoring(row.id)
}

async function reload(): Promise<void> {
  if (!drawerVisible.value || !currentInstance.value) return
  await Promise.all([
    loadDetail(currentInstance.value.id),
    loadMonitoring(currentInstance.value.id),
  ])
}

defineExpose({ open, reload })
</script>

<template>
  <el-drawer v-model="drawerVisible" :title="drawerTitle" size="900px" destroy-on-close>
    <div v-loading="detailLoading" class="drawer-body">
      <template v-if="currentInstance">
        <div class="section-head">
          <span>基本信息</span>
          <el-button text type="primary" size="small" @click="emit('edit', currentInstance)">
            编辑实例
          </el-button>
        </div>

        <el-descriptions :column="2" border size="small" class="detail-descriptions">
          <el-descriptions-item label="实例 ID">
            <IdCopy :id="currentInstance.id" />
          </el-descriptions-item>
          <el-descriptions-item label="租户">
            <div>{{ textOrDash(currentInstance.tenant_name) }}</div>
            <IdCopy :id="currentInstance.tenant_id" />
          </el-descriptions-item>
          <el-descriptions-item label="实例名称">{{ currentInstance.name }}</el-descriptions-item>
          <el-descriptions-item label="域名">
            <span class="mono">{{ currentInstance.domain }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="环境">
            {{ environmentText(currentInstance.environment) }}
          </el-descriptions-item>
          <el-descriptions-item label="状态">
            <el-tag :type="instanceTagType(currentInstance.status)" size="small" disable-transitions>
              {{ instanceStatusText(currentInstance.status) }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="实际版本">
            {{ actualVersionFor(currentInstance) }}
          </el-descriptions-item>
          <el-descriptions-item label="创建时间">
            {{ formatDateTime(currentInstance.created_at) }}
          </el-descriptions-item>
          <el-descriptions-item label="服务器节点">
            {{ currentInstance.node_count }} 个（在线 {{ currentInstance.online_node_count }} 个）
          </el-descriptions-item>
          <el-descriptions-item label="未恢复告警">
            <el-tag v-if="currentInstance.open_alert_count" type="danger" size="small" disable-transitions>
              {{ currentInstance.open_alert_count }}
            </el-tag>
            <span v-else class="text-muted">0</span>
          </el-descriptions-item>
          <el-descriptions-item label="备注" :span="2">
            {{ textOrDash(currentInstance.notes) }}
          </el-descriptions-item>
        </el-descriptions>

        <div class="section-head">
          <span>部署与迁移</span>
        </div>
        <el-descriptions :column="2" border size="small" class="detail-descriptions">
          <el-descriptions-item label="部署模式">
            <el-tag
              v-if="currentInstance.deployment_mode"
              :type="deploymentModeType(currentInstance.deployment_mode)"
              size="small"
              disable-transitions
            >
              {{ deploymentModeText(currentInstance.deployment_mode) }}
            </el-tag>
            <span v-else class="text-muted">-</span>
          </el-descriptions-item>
          <el-descriptions-item label="迁移状态">
            <el-tag
              v-if="currentInstance.migration_status"
              :type="migrationStatusType(currentInstance.migration_status)"
              size="small"
              disable-transitions
            >
              {{ migrationStatusText(currentInstance.migration_status) }}
            </el-tag>
            <span v-else class="text-muted">-</span>
          </el-descriptions-item>
        </el-descriptions>
        <el-alert
          v-if="centerOperationsBlockedReason(currentInstance)"
          type="warning"
          :closable="false"
          show-icon
          :title="`${centerOperationsBlockedReason(currentInstance)}；升级与启用按钮已禁用。`"
        />

        <div class="section-head">
          <span>发布与升级</span>
        </div>
        <el-descriptions :column="2" border size="small" class="detail-descriptions">
          <el-descriptions-item label="目标版本">
            <span class="mono">{{ textOrDash(currentInstance.target_version) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="升级状态">
            <el-tag
              v-if="currentInstance.upgrade_status"
              :type="upgradeStatusType(currentInstance.upgrade_status)"
              size="small"
              disable-transitions
            >
              {{ upgradeStatusText(currentInstance.upgrade_status) }}
            </el-tag>
            <span v-else class="text-muted">-</span>
          </el-descriptions-item>
          <el-descriptions-item label="Agent 版本">
            {{ textOrDash(currentInstance.agent_version) }}
          </el-descriptions-item>
          <el-descriptions-item label="Executor 版本">
            {{ textOrDash(currentInstance.executor_version) }}
          </el-descriptions-item>
          <el-descriptions-item label="DB 版本">
            <span class="mono">{{ textOrDash(currentInstance.db_version) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="目标发布 commit">
            <span class="commit-full mono">{{ targetReleaseCommit(currentInstance) }}</span>
          </el-descriptions-item>
        </el-descriptions>

        <NodeMaintenancePanel
          ref="maintenancePanelRef"
          :instance-id="currentInstance.id"
          @changed="emit('changed')"
        />

        <MonitoringOverviewPanel
          variant="drawer"
          :loading="monitoringLoading"
          :overall="monitoringOverall"
          :checked-at="monitoringCheckedAt"
          :components="monitoringComponents"
          :derived="monitoringDerived"
          :performance="businessPerformance"
          :routes="performanceRoutes"
          :public-probes="publicProbes"
          :show-monitoring="showMonitoring"
          @refresh="loadMonitoring(currentInstance?.id)"
        />

        <NodeListTable
          :nodes="nodes"
          :instance-name="currentInstance.name"
          :probing-node-id="probingNodeId"
          :enrollment-loading="enrollmentLoading"
          @generate-enrollment="generateEnrollment"
          @probe="probeNode"
          @load-metrics="loadNodeMetrics"
          @open-ssh="emit('open-ssh', $event)"
        />

        <NodeTrendCharts
          :selected-node="selectedNode"
          :metrics-data="metricsData"
          :metrics-loading="metricsLoading"
          :metrics-minutes="metricsMinutes"
          :aggregates-data="aggregatesData"
          :aggregates-loading="aggregatesLoading"
          :trend-range-key="trendRangeKey"
          @refresh-metrics="selectedNode && loadNodeMetrics(selectedNode)"
          @range-change="handleTrendRangeChange"
        />
      </template>
      <el-empty v-else description="实例不存在或加载失败" />
    </div>
  </el-drawer>

  <NodeEnrollmentDialog v-model:visible="enrollmentVisible" :enrollment="enrollment" />

  <NodeProbeResultDialog
    v-model:visible="probeVisible"
    :probe-result="probeResult"
    :probe-latency="probeLatency"
    :probe-latency-loading="probeLatencyLoading"
    :business-performance="businessPerformance"
  />
</template>

<style scoped>
.drawer-body {
  min-height: 200px;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 16px 0 8px;
  font-weight: 600;
}

.commit-full {
  display: inline-block;
  max-width: 100%;
  line-height: 1.5;
  white-space: normal;
  word-break: break-all;
  font-size: 11px;
}
</style>
