<script setup lang="ts">
import { watch } from 'vue'
import { salesApi } from '@/api/sales'
import { useAsyncSection } from '@/composables/useAsyncSection'
import CollapsibleSection from '@/components/common/CollapsibleSection.vue'
import IdCopy from '@/components/IdCopy.vue'
import StatusTag from '@/components/StatusTag.vue'
import { formatDecimal, textOrDash } from '@/utils/format'
import type { EntityId, OrderStockEffectDetail } from '@/types'

const props = defineProps<{
  tenantId: EntityId
  orderId: EntityId
}>()

const expanded = defineModel<boolean>('expanded', { default: true })

const {
  data: effects,
  loading,
  error,
  load,
  reload,
} = useAsyncSection<OrderStockEffectDetail[]>(
  () => salesApi.orderStockEffects(props.tenantId, props.orderId),
  { initialData: [] },
)

watch(
  () => [props.tenantId, props.orderId],
  ([tid, oid]) => {
    if (tid && oid) void load()
  },
  { immediate: true },
)

defineExpose({ reload })
</script>

<template>
  <CollapsibleSection
    v-model="expanded"
    title="库存扣减与预占"
    subtitle="关联本地仓库的库存差额扣减记录与执行状态"
    :count="effects.length"
    :loading="loading"
    :error="error"
    @refresh="reload()"
    @retry="reload()"
  >
    <el-table :data="effects" border size="small" empty-text="暂未触发库存扣减或预占（常见于待付款或 SKU 未映射）">
      <el-table-column label="本地 SKU" min-width="180">
        <template #default="{ row }">
          <div class="mono" style="font-weight: 500">{{ textOrDash(row.sku_code || row.sku_id) }}</div>
          <div v-if="row.product_name" class="text-muted" style="font-size: 12px">{{ row.product_name }}</div>
        </template>
      </el-table-column>
      <el-table-column label="库存地点" min-width="140">
        <template #default="{ row }">
          {{ textOrDash(row.stock_place_name || row.stock_place_id) }}
        </template>
      </el-table-column>
      <el-table-column label="已扣数量" width="95" align="right">
        <template #default="{ row }">
          <span class="num" style="font-weight: 600">{{ formatDecimal(row.applied_quantity) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="应扣数量" width="95" align="right">
        <template #default="{ row }">
          <span class="num">{{ formatDecimal(row.target_quantity) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="110">
        <template #default="{ row }">
          <StatusTag :status="row.status" />
        </template>
      </el-table-column>
      <el-table-column label="最近任务" width="120">
        <template #default="{ row }">
          <IdCopy v-if="row.last_task_id" :id="row.last_task_id" />
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
    </el-table>
  </CollapsibleSection>
</template>
