<script setup lang="ts">
import { watch } from 'vue'
import { salesApi } from '@/api/sales'
import { useAsyncSection } from '@/composables/useAsyncSection'
import CollapsibleSection from '@/components/common/CollapsibleSection.vue'
import { formatDateTime, formatMoney, textOrDash } from '@/utils/format'
import type { EntityId, OrderPayment } from '@/types'

const props = defineProps<{
  tenantId: EntityId
  orderId: EntityId
}>()

const expanded = defineModel<boolean>('expanded', { default: true })

const {
  data: payment,
  loading,
  error,
  load,
  reload,
} = useAsyncSection<OrderPayment | null>(
  () => salesApi.orderPayment(props.tenantId, props.orderId),
  { initialData: null },
)

watch(
  () => [props.tenantId, props.orderId],
  ([tid, oid]) => {
    if (tid && oid) void load()
  },
  { immediate: true },
)

function formatAmount(amount: string | number, currency: string, category: string): string {
  const num = Number(amount)
  if (Number.isNaN(num)) return String(amount)
  const formatted = formatMoney(Math.abs(num), currency)
  if (category === 'discount' && num > 0) return `-${formatted}`
  return formatted
}

defineExpose({ reload })
</script>

<template>
  <CollapsibleSection
    v-model="expanded"
    title="金额与支付明细"
    subtitle="支付渠道、商品小计、运费税费及折扣拆解"
    :loading="loading"
    :error="error"
    @refresh="reload()"
    @retry="reload()"
  >
    <template v-if="payment">
      <div class="payment-meta">
        <div>
          <span class="meta-label">支付方式：</span>
          <span class="meta-val">
            {{ textOrDash(payment.payment_method_name) }}
            <span v-if="payment.payment_card_type" class="text-muted">({{ payment.payment_card_type }})</span>
          </span>
        </div>
        <div v-if="payment.paid_at" class="text-muted num" style="font-size: 12px">
          付款于 {{ formatDateTime(payment.paid_at) }}
        </div>
      </div>

      <div v-if="payment.breakdown.length" class="receipt-list">
        <div
          v-for="line in payment.breakdown"
          :key="line.key"
          class="receipt-row"
          :class="{
            'is-total': line.category === 'total',
            'is-discount': line.category === 'discount',
          }"
        >
          <span class="receipt-label">{{ line.label }}</span>
          <span class="receipt-val num">
            {{ formatAmount(line.amount, payment.currency, line.category) }}
          </span>
        </div>
      </div>
      <div v-else class="receipt-total-only">
        <span>订单总额</span>
        <strong class="num">{{ formatMoney(payment.total_amount, payment.currency) }}</strong>
      </div>
    </template>
    <el-empty v-else-if="!loading" description="暂无支付明细" :image-size="48" />
  </CollapsibleSection>
</template>

<style scoped>
.payment-meta {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-bottom: 12px;
  margin-bottom: 12px;
  border-bottom: 1px solid var(--erp-border-subtle);
  font-size: 13px;
}

.meta-label {
  color: var(--erp-text-muted);
}

.meta-val {
  font-weight: 500;
  color: var(--erp-text);
}

.receipt-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.receipt-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 13px;
  color: var(--erp-text-sub);
}

.receipt-row.is-discount .receipt-val {
  color: var(--erp-success);
}

.receipt-row.is-total {
  margin-top: 6px;
  padding-top: 10px;
  border-top: 1px dashed var(--erp-border);
  font-size: 14px;
  font-weight: 700;
  color: var(--erp-text);
}

.receipt-total-only {
  display: flex;
  justify-content: space-between;
  font-size: 14px;
}
</style>
