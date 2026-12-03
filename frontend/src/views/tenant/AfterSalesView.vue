<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { Download, Refresh } from '@element-plus/icons-vue'
import { useTenantStore } from '@/stores/tenant'
import PageHeader from '@/components/common/PageHeader.vue'
import TikTokReturnsPanel from '@/components/sales/TikTokReturnsPanel.vue'
import AfterSalesTicketsPanel from '@/components/sales/AfterSalesTicketsPanel.vue'

type AfterSalesTab = 'tiktok-returns' | 'after-sales'

const route = useRoute()
const tenant = useTenantStore()

const activeTab = ref<AfterSalesTab>(
  route.query.tab === 'after-sales' ? 'after-sales' : 'tiktok-returns',
)
const canManageTikTok = computed(() => tenant.has('after_sales.tiktok.manage'))

const tiktokPanelRef = ref<InstanceType<typeof TikTokReturnsPanel> | null>(null)
const ticketsPanelRef = ref<InstanceType<typeof AfterSalesTicketsPanel> | null>(null)

const refreshing = ref(false)
const syncing = ref(false)

async function handleRefresh(): Promise<void> {
  if (refreshing.value) return
  refreshing.value = true
  try {
    if (activeTab.value === 'tiktok-returns') {
      await tiktokPanelRef.value?.reload()
    } else {
      await ticketsPanelRef.value?.reload()
    }
  } finally {
    refreshing.value = false
  }
}

async function handleSyncTikTok(): Promise<void> {
  if (syncing.value) return
  syncing.value = true
  try {
    await tiktokPanelRef.value?.handleSync()
  } finally {
    syncing.value = false
  }
}
</script>

<template>
  <PageHeader
    title="售后管理"
    subtitle="统一管理 TikTok 平台退款退货/买家取消申请与内部订单售后审批工单。"
  >
    <template #actions>
      <el-button :icon="Refresh" :loading="refreshing" @click="handleRefresh">刷新</el-button>
      <el-button
        v-if="activeTab === 'tiktok-returns' && canManageTikTok"
        type="primary"
        :icon="Download"
        :loading="syncing"
        @click="handleSyncTikTok"
      >
        同步 TikTok 退款退货
      </el-button>
    </template>
  </PageHeader>

  <el-card shadow="never" class="page-card">
    <el-tabs v-model="activeTab">
      <el-tab-pane label="TikTok 退款退货" name="tiktok-returns" />
      <el-tab-pane label="售后处理" name="after-sales" />
    </el-tabs>

    <TikTokReturnsPanel v-if="activeTab === 'tiktok-returns'" ref="tiktokPanelRef" />
    <AfterSalesTicketsPanel v-else ref="ticketsPanelRef" />
  </el-card>
</template>
