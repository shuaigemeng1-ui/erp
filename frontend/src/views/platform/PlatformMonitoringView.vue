<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { useMonitoringOverview } from '@/composables/useMonitoringOverview'
import PageHeader from '@/components/common/PageHeader.vue'
import MonitoringOverviewPanel from '@/components/ops/MonitoringOverviewPanel.vue'
import PlatformWebhookMonitorPanel from './PlatformWebhookMonitorPanel.vue'

type MonitoringTab = 'overview' | 'webhook'

const route = useRoute()
const router = useRouter()

function tabFromQuery(): MonitoringTab {
  return route.query.tab === 'webhook' ? 'webhook' : 'overview'
}

const activeTab = ref<MonitoringTab>(tabFromQuery())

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

onMounted(() => {
  void loadMonitoring()
})
</script>

<template>
  <div class="monitoring-page">
    <PageHeader
      title="监控与同步"
      subtitle="查看全平台基础组件健康、接口响应性能，以及 TikTok Webhook 全链路同步状态。"
    >
      <template #actions>
        <el-button
          v-if="activeTab === 'overview'"
          :icon="Refresh"
          :loading="monitoringLoading"
          @click="loadMonitoring()"
        >
          刷新监控
        </el-button>
      </template>
    </PageHeader>

    <el-tabs v-model="activeTab" class="monitoring-tabs">
      <el-tab-pane label="系统健康与性能" name="overview">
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
      </el-tab-pane>

      <el-tab-pane label="TikTok Webhook 同步" name="webhook" lazy>
        <PlatformWebhookMonitorPanel />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<style scoped>
.monitoring-page {
  min-width: 0;
}

.monitoring-tabs :deep(.el-tabs__header) {
  margin-bottom: 14px;
}
</style>
