<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '@/components/common/PageHeader.vue'
import PlatformOperationLogView from './PlatformOperationLogView.vue'
import PlatformAuditView from './PlatformAuditView.vue'

type LogTab = 'operation' | 'audit'

const route = useRoute()
const router = useRouter()

function tabFromQuery(): LogTab {
  return route.query.tab === 'audit' ? 'audit' : 'operation'
}

const activeTab = ref<LogTab>(tabFromQuery())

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
</script>

<template>
  <div class="log-page">
    <PageHeader title="审计与日志" subtitle="追溯平台管理员日常操作记录与完整审计明细。" />

    <el-tabs v-model="activeTab" class="log-tabs">
      <el-tab-pane label="操作记录" name="operation" lazy>
        <PlatformOperationLogView />
      </el-tab-pane>
      <el-tab-pane label="审计明细" name="audit" lazy>
        <PlatformAuditView />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<style scoped>
.log-page {
  min-width: 0;
}

.log-tabs :deep(.el-tabs__header) {
  margin-bottom: 14px;
}
</style>
