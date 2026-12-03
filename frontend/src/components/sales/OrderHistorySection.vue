<script setup lang="ts">
import { watch } from 'vue'
import { salesApi } from '@/api/sales'
import { useAsyncSection } from '@/composables/useAsyncSection'
import CollapsibleSection from '@/components/common/CollapsibleSection.vue'
import { formatDateTime, textOrDash } from '@/utils/format'
import { orderStatusLabel, orderStatusType } from '@/utils/orderStatus'
import type { EntityId, OrderStatusHistory } from '@/types'

const props = defineProps<{
  tenantId: EntityId
  orderId: EntityId
}>()

const expanded = defineModel<boolean>('expanded', { default: true })

const {
  data: history,
  loading,
  error,
  load,
  reload,
} = useAsyncSection<OrderStatusHistory[]>(
  () => salesApi.orderHistory(props.tenantId, props.orderId),
  { initialData: [] },
)

watch(
  () => [props.tenantId, props.orderId],
  ([tid, oid]) => {
    if (tid && oid) void load()
  },
  { immediate: true },
)

const SOURCE_LABELS: Record<string, string> = {
  webhook: 'Webhook 推送',
  manual: '手动同步',
  sync: '自动同步',
  system: '系统内部',
}

defineExpose({ reload })
</script>

<template>
  <CollapsibleSection
    v-model="expanded"
    title="状态流转历史"
    subtitle="系统与平台订单状态变更轨迹"
    :count="history.length"
    :loading="loading"
    :error="error"
    @refresh="reload()"
    @retry="reload()"
  >
    <el-timeline v-if="history.length" class="history-timeline">
      <el-timeline-item
        v-for="(row, idx) in history"
        :key="row.id"
        :type="idx === 0 ? 'primary' : 'info'"
        :timestamp="formatDateTime(row.changed_at)"
        placement="top"
      >
        <div class="history-card">
          <div class="history-states">
            <span v-if="row.from_status" class="from-status">
              {{ orderStatusLabel(row.from_status) }} →
            </span>
            <el-tag :type="orderStatusType(row.to_status)" size="small" disable-transitions>
              {{ orderStatusLabel(row.to_status) }}
            </el-tag>
            <el-tag v-if="row.source" size="small" effect="plain" type="info" disable-transitions>
              {{ SOURCE_LABELS[row.source] ?? row.source }}
            </el-tag>
          </div>
          <div v-if="row.platform_status" class="text-muted mono" style="font-size: 12px; margin-top: 4px">
            平台状态：{{ textOrDash(row.platform_status) }}
          </div>
        </div>
      </el-timeline-item>
    </el-timeline>
    <el-empty v-else-if="!loading" description="暂无状态流转记录" :image-size="48" />
  </CollapsibleSection>
</template>

<style scoped>
.history-timeline {
  padding-left: 4px;
}

.history-card {
  padding: 2px 0;
}

.history-states {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.from-status {
  font-size: 12px;
  color: var(--erp-text-muted);
}
</style>
