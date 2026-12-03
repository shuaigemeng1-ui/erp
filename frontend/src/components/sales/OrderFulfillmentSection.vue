<script setup lang="ts">
import { computed, watch } from 'vue'
import { salesApi } from '@/api/sales'
import { useAsyncSection } from '@/composables/useAsyncSection'
import CollapsibleSection from '@/components/common/CollapsibleSection.vue'
import IdCopy from '@/components/IdCopy.vue'
import { formatDateTime, textOrDash } from '@/utils/format'
import type { EntityId, OrderFulfillment } from '@/types'

const props = defineProps<{
  tenantId: EntityId
  orderId: EntityId
}>()

const expanded = defineModel<boolean>('expanded', { default: true })

const {
  data: fulfillment,
  loading,
  error,
  load,
  reload,
} = useAsyncSection<OrderFulfillment | null>(
  () => salesApi.orderFulfillment(props.tenantId, props.orderId),
  { initialData: null },
)

watch(
  () => [props.tenantId, props.orderId],
  ([tid, oid]) => {
    if (tid && oid) void load()
  },
  { immediate: true },
)

const displayAddress = computed(() => {
  const rec = fulfillment.value?.recipient
  if (!rec) return ''
  return rec.full_address || rec.address_lines.join(', ')
})

defineExpose({ reload })
</script>

<template>
  <CollapsibleSection
    v-model="expanded"
    title="履约物流与收货信息"
    subtitle="买家联系信息、收货地址、快递单号与发货 SLA 时限"
    :loading="loading"
    :error="error"
    @refresh="reload()"
    @retry="reload()"
  >
    <div v-if="fulfillment" class="fulfillment-grid">
      <div class="fulfillment-block">
        <div class="block-title">买家与收货地址</div>
        <div class="kv-list">
          <div class="kv-row">
            <span class="kv-k">收件人</span>
            <span class="kv-v">{{ textOrDash(fulfillment.recipient.name) }}</span>
          </div>
          <div class="kv-row">
            <span class="kv-k">联系电话</span>
            <span class="kv-v mono">{{ textOrDash(fulfillment.recipient.phone_number) }}</span>
          </div>
          <div class="kv-row">
            <span class="kv-k">买家邮箱</span>
            <span class="kv-v mono">{{ textOrDash(fulfillment.buyer.email) }}</span>
          </div>
          <div class="kv-row">
            <span class="kv-k">国家 / 邮编</span>
            <span class="kv-v">
              {{ textOrDash(fulfillment.recipient.region_code) }} · {{ textOrDash(fulfillment.recipient.post_town) }} · <span class="mono">{{ textOrDash(fulfillment.recipient.postal_code) }}</span>
            </span>
          </div>
          <div class="kv-row">
            <span class="kv-k">完整地址</span>
            <span class="kv-v">
              <IdCopy v-if="displayAddress" :id="displayAddress" :truncate="false" />
              <span v-else>-</span>
            </span>
          </div>
          <div v-if="fulfillment.buyer.message" class="kv-row">
            <span class="kv-k">买家留言</span>
            <span class="kv-v" style="color: var(--erp-warning)">{{ fulfillment.buyer.message }}</span>
          </div>
        </div>
      </div>

      <div class="fulfillment-block">
        <div class="block-title">物流履约与时限</div>
        <div class="kv-list">
          <div class="kv-row">
            <span class="kv-k">物流服务商</span>
            <span class="kv-v">{{ textOrDash(fulfillment.shipping.shipping_provider) }}</span>
          </div>
          <div class="kv-row">
            <span class="kv-k">运单号</span>
            <span class="kv-v">
              <IdCopy v-if="fulfillment.shipping.tracking_number" :id="fulfillment.shipping.tracking_number" :truncate="false" />
              <span v-else>-</span>
            </span>
          </div>
          <div class="kv-row">
            <span class="kv-k">履约 / 配送</span>
            <span class="kv-v">
              {{ textOrDash(fulfillment.shipping.delivery_option_name || fulfillment.shipping.fulfillment_type) }}
            </span>
          </div>
          <div v-if="fulfillment.shipping.package_ids.length" class="kv-row">
            <span class="kv-k">包裹 ID</span>
            <span class="kv-v mono">{{ fulfillment.shipping.package_ids.join(', ') }}</span>
          </div>
          <div v-if="fulfillment.shipping.warehouse_id" class="kv-row">
            <span class="kv-k">仓库 ID</span>
            <span class="kv-v mono">{{ fulfillment.shipping.warehouse_id }}</span>
          </div>
          <div class="kv-row">
            <span class="kv-k">RTS 时限</span>
            <span class="kv-v num">{{ formatDateTime(fulfillment.shipping.rts_sla_at) }}</span>
          </div>
          <div class="kv-row">
            <span class="kv-k">揽收 / TTS 时限</span>
            <span class="kv-v num">{{ formatDateTime(fulfillment.shipping.collection_due_at || fulfillment.shipping.tts_sla_at) }}</span>
          </div>
          <div v-if="fulfillment.shipping.delivery_sla_at" class="kv-row">
            <span class="kv-k">预计妥投时限</span>
            <span class="kv-v num">{{ formatDateTime(fulfillment.shipping.delivery_sla_at) }}</span>
          </div>
        </div>
      </div>
    </div>
    <el-empty v-else-if="!loading" description="暂无履约物流信息" :image-size="48" />
  </CollapsibleSection>
</template>

<style scoped>
.fulfillment-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 20px;
}

@media (max-width: 900px) {
  .fulfillment-grid {
    grid-template-columns: 1fr;
  }
}

.fulfillment-block {
  padding: 14px 16px;
  background: var(--erp-surface-subtle);
  border: 1px solid var(--erp-border-subtle);
  border-radius: 8px;
}

.block-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--erp-text);
  margin-bottom: 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--erp-border-subtle);
}

.kv-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.kv-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  font-size: 13px;
  line-height: 1.45;
}

.kv-k {
  width: 96px;
  flex-shrink: 0;
  color: var(--erp-text-muted);
}

.kv-v {
  flex: 1;
  min-width: 0;
  color: var(--erp-text);
  word-break: break-word;
}
</style>
