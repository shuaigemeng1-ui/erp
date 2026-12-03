<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Plus, Refresh } from '@element-plus/icons-vue'
import { opsApi, type OpsRelease } from '@/api/ops'
import { useTableQuery } from '@/composables/useTableQuery'
import PageHeader from '@/components/common/PageHeader.vue'
import InstanceTable from '@/components/ops/InstanceTable.vue'
import AlertPanel from '@/components/ops/AlertPanel.vue'
import NodeMonitorDrawer from '@/components/ops/NodeMonitorDrawer.vue'
import SshTerminalModal from '@/components/ops/SshTerminalModal.vue'
import { stringOrUndefined } from '@/utils/format'
import type { OpsAlert, OpsInstance, OpsServerNode } from '@/types/ops'

const route = useRoute()
const router = useRouter()

function tabFromQuery(): 'servers' | 'alerts' {
  return route.query.tab === 'alerts' ? 'alerts' : 'servers'
}

const activePageTab = ref<'servers' | 'alerts'>(tabFromQuery())

watch(activePageTab, (tab) => {
  if (tab === 'servers' && !route.query.tab) return
  if (route.query.tab === tab) return
  void router.replace({ query: { ...route.query, tab } })
})

watch(
  () => route.query.tab,
  () => {
    const next = tabFromQuery()
    if (next !== activePageTab.value) activePageTab.value = next
  },
)

const instanceTableRef = ref<InstanceType<typeof InstanceTable>>()
const monitorDrawerRef = ref<InstanceType<typeof NodeMonitorDrawer>>()
const sshModalRef = ref<InstanceType<typeof SshTerminalModal>>()

const releases = ref<OpsRelease[]>([])
const releasesLoading = ref(false)

async function loadReleases(): Promise<void> {
  releasesLoading.value = true
  try {
    releases.value = await opsApi.releases()
  } catch {
    releases.value = []
  } finally {
    releasesLoading.value = false
  }
}

/* ------------------------------ 实例列表 ------------------------------ */
const instanceQuery = reactive({
  q: '',
  status: '',
  deployment_mode: '',
  migration_status: '',
})

const {
  rows: instanceRows,
  total: instanceTotal,
  page: instancePage,
  pageSize: instancePageSize,
  loading: instanceLoading,
  search: searchInstances,
  reload: reloadInstances,
  handlePageChange: handleInstancePageChange,
  handleSizeChange: handleInstanceSizeChange,
} = useTableQuery<OpsInstance>((params) =>
  opsApi.instances({
    page: params.page,
    page_size: params.page_size,
    q: stringOrUndefined(instanceQuery.q),
    status: stringOrUndefined(instanceQuery.status),
    deployment_mode: stringOrUndefined(instanceQuery.deployment_mode),
    migration_status: stringOrUndefined(instanceQuery.migration_status),
  }),
)

/* ------------------------------ 告警中心 ------------------------------ */
const alertStatusFilter = ref('')

const {
  rows: alertRows,
  total: alertTotal,
  page: alertPage,
  pageSize: alertPageSize,
  loading: alertLoading,
  search: searchAlerts,
  reload: reloadAlerts,
  handlePageChange: handleAlertPageChange,
  handleSizeChange: handleAlertSizeChange,
} = useTableQuery<OpsAlert>(
  (params) =>
    opsApi.alerts({
      page: params.page,
      page_size: params.page_size,
      status: stringOrUndefined(alertStatusFilter.value),
    }),
  { pageSize: 10 },
)

const openAlertCount = computed(() =>
  instanceRows.value.reduce((sum, item) => sum + Number(item.open_alert_count ?? 0), 0),
)

/* ------------------------------ 交互协调 ------------------------------ */
function handleCreateInstance(): void {
  instanceTableRef.value?.openCreate()
}

function handleSelectInstance(instance: OpsInstance): void {
  monitorDrawerRef.value?.open(instance)
}

function handleEditInstance(instance: OpsInstance): void {
  instanceTableRef.value?.openEdit(instance)
}

function handleOpenSsh(node: OpsServerNode): void {
  void sshModalRef.value?.open(node)
}

async function refreshPage(): Promise<void> {
  await Promise.all([
    monitorDrawerRef.value?.reload(),
    reloadInstances(),
    reloadAlerts(),
    loadReleases(),
  ])
}

onMounted(() => {
  void loadReleases()
})
</script>

<template>
  <div class="ops-page">
    <PageHeader
      title="实例与服务器"
      subtitle="管理租户部署实例、接入服务器节点、连接交互 SSH 终端并处理主机告警。"
    >
      <template #actions>
        <el-button :icon="Refresh" :loading="instanceLoading" @click="refreshPage">刷新</el-button>
        <el-button type="primary" :icon="Plus" @click="handleCreateInstance">新建实例</el-button>
      </template>
    </PageHeader>

    <el-tabs v-model="activePageTab" class="page-tabs">
      <el-tab-pane label="实例列表" name="servers">
        <InstanceTable
          ref="instanceTableRef"
          :rows="instanceRows"
          :total="instanceTotal"
          :page="instancePage"
          :page-size="instancePageSize"
          :loading="instanceLoading"
          :query="instanceQuery"
          :releases="releases"
          :releases-loading="releasesLoading"
          @search="searchInstances()"
          @page-change="handleInstancePageChange"
          @size-change="handleInstanceSizeChange"
          @select="handleSelectInstance"
          @changed="refreshPage"
        />
      </el-tab-pane>

      <el-tab-pane name="alerts">
        <template #label>
          <span class="tab-label-with-badge">
            告警中心
            <el-tag
              v-if="openAlertCount > 0"
              type="danger"
              size="small"
              round
              disable-transitions
            >
              {{ openAlertCount }}
            </el-tag>
          </span>
        </template>
        <AlertPanel
          v-model:status-filter="alertStatusFilter"
          :rows="alertRows"
          :total="alertTotal"
          :page="alertPage"
          :page-size="alertPageSize"
          :loading="alertLoading"
          @search="searchAlerts()"
          @reload="reloadAlerts()"
          @page-change="handleAlertPageChange"
          @size-change="handleAlertSizeChange"
          @acknowledged="refreshPage"
        />
      </el-tab-pane>
    </el-tabs>

    <NodeMonitorDrawer
      ref="monitorDrawerRef"
      :releases="releases"
      @edit="handleEditInstance"
      @open-ssh="handleOpenSsh"
      @changed="refreshPage"
    />

    <SshTerminalModal ref="sshModalRef" />
  </div>
</template>

<style scoped>
.ops-page {
  min-width: 0;
}

.page-tabs :deep(.el-tabs__header) {
  margin-bottom: 14px;
}

.tab-label-with-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
</style>
