<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { opsApi } from '@/api/ops'
import { useMonitoringOverview } from '@/composables/useMonitoringOverview'
import MonitoringOverviewPanel from '@/components/ops/MonitoringOverviewPanel.vue'
import OpsReleasesTab from '@/components/ops/OpsReleasesTab.vue'
import OpsOperationsTab from '@/components/ops/OpsOperationsTab.vue'
import OpsBackupsTab from '@/components/ops/OpsBackupsTab.vue'
import PlatformWebhookMonitorPanel from './PlatformWebhookMonitorPanel.vue'
import type { OpsInstance } from '@/types/ops'

type OpsCenterTab = 'releases' | 'operations' | 'backups'

const TAB_LABELS: Record<OpsCenterTab, string> = {
  releases: '发布版本',
  operations: '运维任务',
  backups: '备份记录',
}

const route = useRoute()
const router = useRouter()

function tabFromQuery(): OpsCenterTab {
  if (route.query.tab === 'operations') return 'operations'
  if (route.query.tab === 'backups') return 'backups'
  return 'releases'
}

const activeTab = ref<OpsCenterTab>(tabFromQuery())
const activeTabLabel = computed(() => TAB_LABELS[activeTab.value])

watch(activeTab, (tab) => {
  if (route.query.tab === tab) return
  void router.replace({ query: { ...route.query, tab } })
})

watch(
  () => route.query.tab,
  () => {
    const next = tabFromQuery()
    if (next !== activeTab.value) activeTab.value = next
  },
)

/* ------------------------------ 实例下拉 ------------------------------ */
const instanceOptions = ref<OpsInstance[]>([])
const instanceOptionsLoading = ref(false)

async function loadInstanceOptions(): Promise<void> {
  if (instanceOptionsLoading.value) return
  instanceOptionsLoading.value = true
  try {
    const data = await opsApi.instances({ page: 1, page_size: 100 })
    instanceOptions.value = data.items
  } catch {
    instanceOptions.value = []
  } finally {
    instanceOptionsLoading.value = false
  }
}

/* ------------------------------ 监控总览 ------------------------------ */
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
} = useMonitoringOverview()

const backupsTabRef = ref<InstanceType<typeof OpsBackupsTab>>()

function handleBackupCreated(): void {
  backupsTabRef.value?.reloadIfInitialized()
}

onMounted(() => {
  void loadInstanceOptions()
  void loadMonitoring()
})
</script>

<template>
  <div class="ops-center-page">
    <div class="ops-center-head">
      <div>
        <h2>运维中心</h2>
        <p>发布版本、远程运维任务与备份记录。</p>
      </div>
      <el-tag type="info" effect="plain">{{ activeTabLabel }}</el-tag>
    </div>

    <MonitoringOverviewPanel
      variant="card"
      :loading="monitoringLoading"
      :overall="monitoringOverall"
      :checked-at="monitoringCheckedAt"
      :components="monitoringComponents"
      :derived="monitoringDerived"
      :performance="businessPerformance"
      :routes="performanceRoutes"
      :public-probes="publicProbes"
      :show-monitoring="showMonitoring"
      @refresh="loadMonitoring()"
    />

    <PlatformWebhookMonitorPanel />

    <el-tabs v-model="activeTab" class="ops-center-tabs">
      <el-tab-pane label="发布版本" name="releases">
        <OpsReleasesTab />
      </el-tab-pane>

      <el-tab-pane label="运维任务" name="operations" lazy>
        <OpsOperationsTab
          :active="activeTab === 'operations'"
          :instance-options="instanceOptions"
          :instance-options-loading="instanceOptionsLoading"
          @ensure-instances="loadInstanceOptions"
          @backup-created="handleBackupCreated"
        />
      </el-tab-pane>

      <el-tab-pane label="备份记录" name="backups" lazy>
        <OpsBackupsTab
          ref="backupsTabRef"
          :active="activeTab === 'backups'"
          :instance-options="instanceOptions"
          :instance-options-loading="instanceOptionsLoading"
        />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<style scoped>
.ops-center-page {
  min-width: 0;
}

.ops-center-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 8px;
}

.ops-center-head h2 {
  margin: 0;
  font-size: 20px;
  line-height: 1.4;
}

.ops-center-head p {
  margin: 4px 0 0;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.ops-center-tabs :deep(.el-tabs__header) {
  margin-bottom: 12px;
}

@media (max-width: 900px) {
  .ops-center-head {
    flex-direction: column;
  }
}
</style>
