<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '@/components/common/PageHeader.vue'
import PlatformSystemSettingsView from './PlatformSystemSettingsView.vue'
import PlatformChannelAppsView from './PlatformChannelAppsView.vue'
import PlatformEmailView from './PlatformEmailView.vue'
import PlatformPlansView from './PlatformPlansView.vue'

type ConfigTab = 'storage' | 'channels' | 'email' | 'plans'

const route = useRoute()
const router = useRouter()

function tabFromQuery(): ConfigTab {
  if (route.query.tab === 'channels') return 'channels'
  if (route.query.tab === 'email') return 'email'
  if (route.query.tab === 'plans') return 'plans'
  return 'storage'
}

const activeTab = ref<ConfigTab>(tabFromQuery())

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
  <div class="system-config-page">
    <PageHeader
      title="系统配置"
      subtitle="统一管理对象存储、电商渠道应用密钥、通知邮件服务与租户套餐额度，保存后即时生效。"
    />

    <el-tabs v-model="activeTab" class="system-config-tabs">
      <el-tab-pane label="对象存储" name="storage" lazy>
        <PlatformSystemSettingsView />
      </el-tab-pane>
      <el-tab-pane label="渠道应用" name="channels" lazy>
        <PlatformChannelAppsView />
      </el-tab-pane>
      <el-tab-pane label="邮件服务" name="email" lazy>
        <PlatformEmailView />
      </el-tab-pane>
      <el-tab-pane label="套餐额度" name="plans" lazy>
        <PlatformPlansView />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<style scoped>
.system-config-page {
  min-width: 0;
}

.system-config-tabs :deep(.el-tabs__header) {
  margin-bottom: 14px;
}
</style>
