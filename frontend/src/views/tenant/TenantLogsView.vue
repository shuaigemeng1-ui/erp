<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '@/components/common/PageHeader.vue'
import TenantOperationLogView from './TenantOperationLogView.vue'
import AuditLogsView from './AuditLogsView.vue'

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
    <PageHeader title="操作日志" subtitle="查看租户日常业务操作记录与完整审计明细。" />

    <el-tabs v-model="activeTab" class="log-tabs">
      <el-tab-pane label="操作日志" name="operation" lazy>
        <TenantOperationLogView />
      </el-tab-pane>
      <el-tab-pane label="审计日志" name="audit" lazy>
        <AuditLogsView />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<style scoped>
.log-page {
  min-width: 0;
}

.log-tabs :deep(.el-tabs__header) {
  margin-bottom: 12px;
}
</style>
