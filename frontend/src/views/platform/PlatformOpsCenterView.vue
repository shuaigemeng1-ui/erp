<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { DataLine } from '@element-plus/icons-vue'
import { opsApi } from '@/api/ops'
import PageHeader from '@/components/common/PageHeader.vue'
import OpsReleasesTab from '@/components/ops/OpsReleasesTab.vue'
import OpsOperationsTab from '@/components/ops/OpsOperationsTab.vue'
import OpsBackupsTab from '@/components/ops/OpsBackupsTab.vue'
import type { OpsInstance } from '@/types/ops'

type OpsCenterTab = 'releases' | 'operations' | 'backups'

const route = useRoute()
const router = useRouter()

function tabFromQuery(): OpsCenterTab {
  if (route.query.tab === 'operations') return 'operations'
  if (route.query.tab === 'backups') return 'backups'
  return 'releases'
}

const activeTab = ref<OpsCenterTab>(tabFromQuery())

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

const backupsTabRef = ref<InstanceType<typeof OpsBackupsTab>>()

function handleBackupCreated(): void {
  backupsTabRef.value?.reloadIfInitialized()
}

onMounted(() => {
  void loadInstanceOptions()
})
</script>

<template>
  <div class="ops-center-page">
    <PageHeader
      title="发布与维护"
      subtitle="登记平台发布版本、下发远程运维命令（部署 / 升级 / 重启）与管理实例备份。"
    >
      <template #actions>
        <el-button plain :icon="DataLine" @click="router.push('/platform/monitoring')">
          监控与同步
        </el-button>
      </template>
    </PageHeader>

    <el-tabs v-model="activeTab" class="ops-center-tabs">
      <el-tab-pane label="发布版本" name="releases">
        <OpsReleasesTab />
      </el-tab-pane>

      <el-tab-pane label="远程运维任务" name="operations" lazy>
        <OpsOperationsTab
          :active="activeTab === 'operations'"
          :instance-options="instanceOptions"
          :instance-options-loading="instanceOptionsLoading"
          @ensure-instances="loadInstanceOptions"
          @backup-created="handleBackupCreated"
        />
      </el-tab-pane>

      <el-tab-pane label="数据备份" name="backups" lazy>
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

.ops-center-tabs :deep(.el-tabs__header) {
  margin-bottom: 14px;
}
</style>
