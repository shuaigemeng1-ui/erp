<script setup lang="ts">
import { watch } from 'vue'
import { useRouter } from 'vue-router'
import { Refresh, WarningFilled } from '@element-plus/icons-vue'
import { salesApi } from '@/api/sales'
import { useAsyncSection } from '@/composables/useAsyncSection'
import IdCopy from '@/components/IdCopy.vue'
import { formatDateTime, formatMoney, textOrDash } from '@/utils/format'
import { orderStatusLabel, orderStatusType } from '@/utils/orderStatus'
import type { EntityId, OrderSummary } from '@/types'

const props = defineProps<{
  tenantId: EntityId
  orderId: EntityId
}>()

const emit = defineEmits<{
  loaded: [summary: OrderSummary]
}>()

const router = useRouter()

const {
  data: summary,
  loading,
  error,
  load,
  reload,
} = useAsyncSection<OrderSummary | null>(
  () => salesApi.orderSummary(props.tenantId, props.orderId),
  {
    initialData: null,
    onLoaded: (val) => {
      if (val) emit('loaded', val)
    },
  },
)

watch(
  () => [props.tenantId, props.orderId],
  ([tid, oid]) => {
    if (tid && oid) void load()
  },
  { immediate: true },
)

function goListings(): void {
  void router.push('/listings')
}

defineExpose({ reload, summary })
</script>

<template>
  <el-card shadow="never" class="page-card order-summary-card">
    <el-alert
      v-if="error"
      type="error"
      :title="error"
      :closable="false"
      show-icon
    >
      <el-button text type="primary" size="small" :loading="loading" @click="reload()">重试</el-button>
    </el-alert>

    <el-skeleton v-else-if="loading && !summary" :rows="3" animated />

    <template v-else-if="summary">
      <div class="summary-top">
        <div class="summary-main">
          <div class="summary-badges">
            <el-tag :type="orderStatusType(summary.status)" size="small" disable-transitions>
              {{ orderStatusLabel(summary.status) }}
            </el-tag>
            <el-tag v-if="summary.platform_status" type="info" effect="plain" size="small" disable-transitions>
              {{ summary.platform_status }}
            </el-tag>
            <el-tag effect="plain" size="small" disable-transitions>
              {{ summary.channel }} · {{ textOrDash(summary.store_name) }}
            </el-tag>
            <el-tag v-if="summary.is_cod" type="warning" effect="plain" size="small" disable-transitions>
              货到付款 COD
            </el-tag>
            <el-tag v-if="summary.is_on_hold_order" type="danger" effect="plain" size="small" disable-transitions>
              已挂起 On Hold
            </el-tag>
          </div>

          <div class="summary-no-row">
            <span class="summary-label">平台单号</span>
            <IdCopy :id="summary.external_order_no" :truncate="false" />
            <span v-if="summary.buyer_name" class="summary-buyer">
              买家：<strong style="font-weight: 500; color: var(--erp-text)">{{ summary.buyer_name }}</strong>
            </span>
          </div>
        </div>

        <div class="summary-right">
          <div class="summary-amount-label">订单实付总额</div>
          <div class="summary-amount num">
            {{ formatMoney(summary.total_amount, summary.currency) }}
          </div>
          <div class="summary-counts num">
            <span>{{ summary.item_count }} 件明细</span>
            <span>·</span>
            <span>{{ summary.history_count }} 条状态记录</span>
            <el-button
              text
              size="small"
              :icon="Refresh"
              :loading="loading"
              title="刷新概览"
              @click="reload()"
            />
          </div>
        </div>
      </div>

      <el-alert
        v-if="summary.abnormal_reason"
        type="warning"
        :closable="false"
        class="summary-abnormal"
      >
        <template #title>
          <div class="abnormal-row">
            <span class="abnormal-text">
              <el-icon style="vertical-align: -2px; margin-right: 4px"><WarningFilled /></el-icon>
              异常提示：{{ summary.abnormal_reason }}
            </span>
            <el-button
              v-if="summary.abnormal_reason.includes('映射')"
              type="warning"
              size="small"
              plain
              @click="goListings"
            >
              前往商品映射
            </el-button>
          </div>
        </template>
      </el-alert>

      <div class="summary-meta-grid">
        <div class="meta-cell">
          <span class="meta-k">下单时间</span>
          <span class="meta-v num">{{ formatDateTime(summary.placed_at) }}</span>
        </div>
        <div class="meta-cell">
          <span class="meta-k">付款时间</span>
          <span class="meta-v num">{{ formatDateTime(summary.paid_at) }}</span>
        </div>
        <div class="meta-cell">
          <span class="meta-k">发货 / 揽收时限</span>
          <span class="meta-v num">{{ formatDateTime(summary.collection_due_at || summary.rts_sla_at || summary.tts_sla_at) }}</span>
        </div>
        <div class="meta-cell">
          <span class="meta-k">同步入库时间</span>
          <span class="meta-v num">{{ formatDateTime(summary.created_at) }}</span>
        </div>
      </div>
    </template>
  </el-card>
</template>

<style scoped>
.summary-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 20px;
  flex-wrap: wrap;
}

.summary-main {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.summary-badges {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.summary-no-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 13px;
  color: var(--erp-text-sub);
}

.summary-label {
  color: var(--erp-text-muted);
}

.summary-buyer {
  margin-left: 6px;
}

.summary-right {
  text-align: right;
  margin-left: auto;
}

.summary-amount-label {
  font-size: 12px;
  color: var(--erp-text-muted);
}

.summary-amount {
  font-size: 24px;
  font-weight: 700;
  color: var(--erp-text);
  line-height: 1.25;
  margin-top: 2px;
}

.summary-counts {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-top: 4px;
  font-size: 12px;
  color: var(--erp-text-muted);
}

.summary-abnormal {
  margin-top: 14px;
}

.abnormal-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.summary-meta-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 12px;
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--erp-border-subtle);
}

.meta-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.meta-k {
  font-size: 12px;
  color: var(--erp-text-muted);
}

.meta-v {
  font-size: 13px;
  font-weight: 500;
  color: var(--erp-text);
}
</style>
