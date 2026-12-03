<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { opsApi } from '@/api/ops'
import PageHeader from '@/components/common/PageHeader.vue'
import StatusBoardPanel from '@/components/ops/StatusBoardPanel.vue'
import PlatformWebhookMonitorPanel from './PlatformWebhookMonitorPanel.vue'
import type { OpsStatusBoard, OpsStatusRange } from '@/types/ops'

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

const statusRange = ref<OpsStatusRange>('7d')
const boardLoading = ref(false)
const board = ref<OpsStatusBoard | null>(null)

async function loadBoard(): Promise<void> {
  boardLoading.value = true
  try {
    board.value = await opsApi.statusBoard(statusRange.value)
  } finally {
    boardLoading.value = false
  }
}

function onRangeChange(next: OpsStatusRange): void {
  statusRange.value = next
  void loadBoard()
}

onMounted(() => {
  void loadBoard()
})
</script>

<template>
  <div class="monitoring-page">
    <PageHeader
      title="监控与同步"
      subtitle="可视化查看服务可用性时间轴、TikTok Webhook 成功率、业务 HTTP 请求性能与核心节点健康。"
    >
      <template #actions>
        <el-button
          v-if="activeTab === 'overview'"
          :icon="Refresh"
          :loading="boardLoading"
          @click="loadBoard()"
        >
          刷新状态
        </el-button>
      </template>
    </PageHeader>

    <el-tabs v-model="activeTab" class="monitoring-tabs">
      <el-tab-pane label="服务状态总览" name="overview">
        <StatusBoardPanel
          :board="board"
          :range="statusRange"
          :loading="boardLoading"
          @update:range="onRangeChange"
          @refresh="loadBoard()"
          @open-webhook="activeTab = 'webhook'"
        />
      </el-tab-pane>

      <el-tab-pane label="TikTok Webhook 同步明细" name="webhook" lazy>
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
