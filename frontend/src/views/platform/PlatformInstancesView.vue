<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { Plus, Refresh } from '@element-plus/icons-vue'
import { opsApi, type OpsRelease } from '@/api/ops'
import { useTableQuery } from '@/composables/useTableQuery'
import InstanceTable from '@/components/ops/InstanceTable.vue'
import AlertPanel from '@/components/ops/AlertPanel.vue'
import NodeMonitorDrawer from '@/components/ops/NodeMonitorDrawer.vue'
import SshTerminalModal from '@/components/ops/SshTerminalModal.vue'
import { stringOrUndefined } from '@/utils/format'
import type { OpsAlert, OpsInstance, OpsServerNode } from '@/types/ops'

const activePageTab = ref<'servers' | 'alerts'>('servers')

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
    <div class="ops-head">
      <div>
        <h2>服务器与实例</h2>
        <p>统一查看租户实例、服务器节点、公网探测、实时指标与未恢复告警。</p>
      </div>
      <div class="ops-actions">
        <el-button :icon="Refresh" :loading="instanceLoading" @click="refreshPage">刷新</el-button>
        <el-button type="primary" :icon="Plus" @click="handleCreateInstance">新建实例</el-button>
      </div>
    </div>

    <el-tabs v-model="activePageTab" class="page-tabs">
      <el-tab-pane label="服务器" name="servers">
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

      <el-tab-pane label="告警中心" name="alerts">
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

.ops-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}

.ops-head h2 {
  margin: 0;
  font-size: 20px;
  line-height: 1.4;
}

.ops-head p {
  margin: 4px 0 0;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.ops-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

@media (max-width: 900px) {
  .ops-head {
    flex-direction: column;
  }
}
</style>
