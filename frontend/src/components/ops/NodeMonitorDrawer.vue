<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Edit, Refresh } from '@element-plus/icons-vue'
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
const activeTab = ref<'nodes' | 'metrics' | 'health' | 'maintenance'>('nodes')
const detailLoading = ref(false)
const currentInstance = ref<OpsInstance | null>(null)
const nodes = ref<OpsServerNode[]>([])
const maintenancePanelRef = ref<InstanceType<typeof NodeMaintenancePanel> | null>(null)
let detailRequestSeq = 0

const drawerTitle = computed(() =>
  currentInstance.value ? `实例管理：${currentInstance.value.name}` : '实例详情',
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
  activeTab.value = 'metrics'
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

function handleSelectMetricNode(nodeId: string): void {
  const found = nodes.value.find((item) => item.id === nodeId)
  if (found) void loadNodeMetrics(found)
}

function defaultPreferredNode(nodeList: OpsServerNode[]): OpsServerNode | null {
  return nodeList.find((item) => item.status === 'online') ?? nodeList[0] ?? null
}

watch(activeTab, (tab) => {
  if (tab === 'metrics' && !selectedNode.value && nodes.value.length) {
    const preferred = defaultPreferredNode(nodes.value)
    if (preferred) void loadNodeMetrics(preferred)
  }
})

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
    } else if (activeTab.value === 'metrics') {
      const preferred = defaultPreferredNode(nodeList)
      if (preferred) void loadNodeMetrics(preferred)
    }
  } catch {
    // 保留当前已加载内容
  } finally {
    if (seq === detailRequestSeq) detailLoading.value = false
  }
}

function open(row: OpsInstance): void {
  drawerVisible.value = true
  activeTab.value = 'nodes'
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
  <el-drawer v-model="drawerVisible" :title="drawerTitle" size="880px" destroy-on-close>
    <div v-loading="detailLoading" class="drawer-body">
      <template v-if="currentInstance">
        <div class="drawer-summary">
          <div class="drawer-summary-left">
            <div class="drawer-summary-tags">
              <el-tag :type="instanceTagType(currentInstance.status)" size="small" disable-transitions>
                {{ instanceStatusText(currentInstance.status) }}
              </el-tag>
              <el-tag
                v-if="currentInstance.deployment_mode"
                :type="deploymentModeType(currentInstance.deployment_mode)"
                size="small"
                effect="plain"
                disable-transitions
              >
                {{ deploymentModeText(currentInstance.deployment_mode) }}
              </el-tag>
              <span class="mono text-sub">{{ currentInstance.domain }}</span>
            </div>
            <div class="drawer-summary-meta text-sub">
              <span>租户：{{ textOrDash(currentInstance.tenant_name) }}</span>
              <span>版本：{{ actualVersionFor(currentInstance) }}</span>
              <span>节点：在线 {{ currentInstance.online_node_count }}/{{ currentInstance.node_count }}</span>
              <span v-if="currentInstance.open_alert_count" class="text-danger">
                告警：{{ currentInstance.open_alert_count }} 条
              </span>
            </div>
          </div>

          <div class="drawer-summary-actions">
            <el-button size="small" :icon="Refresh" @click="reload">刷新</el-button>
            <el-button size="small" type="primary" plain :icon="Edit" @click="emit('edit', currentInstance)">
              编辑实例
            </el-button>
          </div>
        </div>

        <el-tabs v-model="activeTab" class="drawer-tabs">
          <el-tab-pane label="节点与接入" name="nodes">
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
          </el-tab-pane>

          <el-tab-pane label="资源监控" name="metrics">
            <div v-if="nodes.length > 1" class="node-selector-bar">
              <span class="text-sub">选择节点：</span>
              <el-select
                :model-value="selectedNode?.id ?? ''"
                size="small"
                style="width: 260px"
                @change="handleSelectMetricNode"
              >
                <el-option
                  v-for="node in nodes"
                  :key="node.id"
                  :label="`${node.hostname || node.node_uuid} (${node.status})`"
                  :value="node.id"
                />
              </el-select>
            </div>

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
          </el-tab-pane>

          <el-tab-pane label="服务健康" name="health">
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
          </el-tab-pane>

          <el-tab-pane label="升级与维护" name="maintenance">
            <el-alert
              v-if="centerOperationsBlockedReason(currentInstance)"
              type="warning"
              :closable="false"
              show-icon
              style="margin-bottom: 14px"
              :title="`${centerOperationsBlockedReason(currentInstance)}；中心侧写操作与一键升级已禁用。`"
            />

            <el-descriptions :column="2" border size="small" class="detail-descriptions">
              <el-descriptions-item label="实例 ID"><IdCopy :id="currentInstance.id" /></el-descriptions-item>
              <el-descriptions-item label="租户 ID"><IdCopy :id="currentInstance.tenant_id" /></el-descriptions-item>
              <el-descriptions-item label="环境">{{ environmentText(currentInstance.environment) }}</el-descriptions-item>
              <el-descriptions-item label="创建时间">{{ formatDateTime(currentInstance.created_at) }}</el-descriptions-item>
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
              <el-descriptions-item label="Agent / Executor">
                {{ textOrDash(currentInstance.agent_version) }} / {{ textOrDash(currentInstance.executor_version) }}
              </el-descriptions-item>
              <el-descriptions-item label="DB 版本">
                <span class="mono">{{ textOrDash(currentInstance.db_version) }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="目标发布 commit" :span="2">
                <span class="commit-full mono">{{ targetReleaseCommit(currentInstance) }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="备注" :span="2">
                {{ textOrDash(currentInstance.notes) }}
              </el-descriptions-item>
            </el-descriptions>

            <NodeMaintenancePanel
              ref="maintenancePanelRef"
              :instance-id="currentInstance.id"
              @changed="emit('changed')"
            />
          </el-tab-pane>
        </el-tabs>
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
  min-height: 220px;
}

.drawer-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--app-border);
  background-color: var(--app-surface-subtle);
  margin-bottom: 14px;
}

.drawer-summary-tags {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 4px;
}

.drawer-summary-meta {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.drawer-summary-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.drawer-tabs :deep(.el-tabs__header) {
  margin-bottom: 14px;
}

.node-selector-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.text-danger {
  color: #dc2626;
  font-weight: 500;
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
