<script setup lang="ts">
import { watch } from 'vue'
import { useRouter } from 'vue-router'
import { salesApi } from '@/api/sales'
import { useAsyncSection } from '@/composables/useAsyncSection'
import CollapsibleSection from '@/components/common/CollapsibleSection.vue'
import StatusTag from '@/components/StatusTag.vue'
import { formatDecimal, textOrDash } from '@/utils/format'
import type { EntityId, OrderItemDetail } from '@/types'

const props = defineProps<{
  tenantId: EntityId
  orderId: EntityId
  currency?: string
}>()

const expanded = defineModel<boolean>('expanded', { default: true })
const router = useRouter()

const {
  data: items,
  loading,
  error,
  load,
  reload,
} = useAsyncSection<OrderItemDetail[]>(
  () => salesApi.orderItems(props.tenantId, props.orderId),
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
    title="商品明细"
    subtitle="平台商品规格、本地 SKU 映射状态与单品成交流水"
    :count="items.length"
    :loading="loading"
    :error="error"
    @refresh="reload()"
    @retry="reload()"
  >
    <el-table :data="items" border size="small" empty-text="暂无商品明细">
      <el-table-column label="商品信息" min-width="260">
        <template #default="{ row }">
          <div class="item-product-cell">
            <el-popover v-if="row.sku_image" trigger="hover" :width="260" placement="right">
              <template #reference>
                <el-image :src="row.sku_image" fit="cover" class="item-thumb" />
              </template>
              <el-image :src="row.sku_image" fit="contain" style="width: 236px; height: 236px" />
            </el-popover>
            <div v-else class="item-thumb-placeholder">-</div>

            <div class="item-product-text">
              <div class="item-title" :title="row.item_name">
                {{ textOrDash(row.item_name) }}
                <el-tag v-if="row.is_gift" size="small" type="warning" effect="plain" style="margin-left: 4px">
                  赠品
                </el-tag>
              </div>
              <div v-if="row.sku_name" class="text-muted" style="font-size: 12px">
                规格：{{ row.sku_name }}
              </div>
              <div class="text-muted mono" style="font-size: 11px">
                卖家 SKU: {{ textOrDash(row.seller_sku || row.external_sku_id) }} · 商品 ID: {{ textOrDash(row.external_item_id) }}
              </div>
            </div>
          </div>
        </template>
      </el-table-column>

      <el-table-column label="本地 SKU 映射" min-width="180">
        <template #default="{ row }">
          <div class="mapping-cell">
            <StatusTag :status="row.mapping_status" />
            <div v-if="row.sku_code || row.product_name" class="mapped-local">
              <span class="mono" style="font-weight: 500">{{ textOrDash(row.sku_code) }}</span>
              <span v-if="row.product_name" class="text-muted" style="font-size: 12px">{{ row.product_name }}</span>
            </div>
            <el-button
              v-else
              text
              type="primary"
              size="small"
              style="padding: 0; height: auto"
              @click="router.push('/listings')"
            >
              去在线商品映射
            </el-button>
          </div>
        </template>
      </el-table-column>

      <el-table-column label="数量" width="75" align="right">
        <template #default="{ row }">
          <span class="num" style="font-weight: 600">×{{ formatDecimal(row.quantity) }}</span>
        </template>
      </el-table-column>

      <el-table-column label="单价 / 优惠" width="145" align="right">
        <template #default="{ row }">
          <div class="num" style="font-weight: 500">
            {{ currency ? `${currency} ` : '' }}{{ formatDecimal(row.unit_price) }}
          </div>
          <div v-if="Number(row.discount_amount) > 0" class="text-muted num" style="font-size: 11px">
            优惠 -{{ formatDecimal(row.discount_amount) }}
          </div>
          <div v-else-if="row.original_price != null && Number(row.original_price) !== Number(row.unit_price)" class="text-muted num" style="font-size: 11px; text-decoration: line-through">
            原价 {{ formatDecimal(row.original_price) }}
          </div>
        </template>
      </el-table-column>

      <el-table-column label="状态 / 包裹" min-width="145">
        <template #default="{ row }">
          <div>{{ textOrDash(row.item_status) }}</div>
          <div v-if="row.tracking_number" class="text-muted mono" style="font-size: 11px">
            {{ row.shipping_provider_name ? `${row.shipping_provider_name} · ` : '' }}{{ row.tracking_number }}
          </div>
        </template>
      </el-table-column>
    </el-table>
  </CollapsibleSection>
</template>

<style scoped>
.item-product-cell {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}

.item-thumb {
  width: 48px;
  height: 48px;
  border-radius: 6px;
  flex-shrink: 0;
  cursor: zoom-in;
  border: 1px solid var(--erp-border-subtle);
}

.item-thumb-placeholder {
  width: 48px;
  height: 48px;
  border-radius: 6px;
  flex-shrink: 0;
  background: var(--erp-surface-subtle);
  color: var(--erp-text-muted);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
}

.item-product-text {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.item-title {
  font-weight: 500;
  color: var(--erp-text);
  line-height: 1.35;
}

.mapping-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}

.mapped-local {
  display: flex;
  flex-direction: column;
  gap: 1px;
}
</style>
