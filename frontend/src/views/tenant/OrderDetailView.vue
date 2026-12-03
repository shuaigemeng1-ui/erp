<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { Plus, Refresh } from '@element-plus/icons-vue'
import { useTenantStore } from '@/stores/tenant'
import PageHeader from '@/components/common/PageHeader.vue'
import OrderSummaryCard from '@/components/sales/OrderSummaryCard.vue'
import OrderItemsSection from '@/components/sales/OrderItemsSection.vue'
import OrderFulfillmentSection from '@/components/sales/OrderFulfillmentSection.vue'
import OrderPaymentSection from '@/components/sales/OrderPaymentSection.vue'
import OrderHistorySection from '@/components/sales/OrderHistorySection.vue'
import OrderStockEffectsSection from '@/components/sales/OrderStockEffectsSection.vue'
import OrderRawSection from '@/components/sales/OrderRawSection.vue'
import OrderAfterSalesSection from '@/components/sales/OrderAfterSalesSection.vue'
import AfterSalesFormDialog from '@/components/sales/AfterSalesFormDialog.vue'
import { orderStatusLabel, orderStatusType } from '@/utils/orderStatus'
import type { AfterSalesTicket, OrderSummary } from '@/types'

const route = useRoute()
const tenant = useTenantStore()

const tenantId = computed(() => tenant.requireTenantId())
const orderId = computed(() => String(route.params.orderId ?? ''))
const canCreateAfterSales = computed(() => tenant.has('after_sales.create'))
const canReadAfterSales = computed(() => tenant.has('after_sales.read'))
const summaryMeta = ref<OrderSummary | null>(null)

const sectionExpanded = reactive({
  items: true,
  fulfillment: true,
  afterSales: true,
  payment: true,
  history: true,
  stock: true,
  raw: false,
})

const allExpanded = computed(
  () =>
    sectionExpanded.items &&
    sectionExpanded.fulfillment &&
    sectionExpanded.afterSales &&
    sectionExpanded.payment &&
    sectionExpanded.history &&
    sectionExpanded.stock,
)

function toggleAllSections(): void {
  const next = !allExpanded.value
  sectionExpanded.items = next
  sectionExpanded.fulfillment = next
  sectionExpanded.afterSales = next
  sectionExpanded.payment = next
  sectionExpanded.history = next
  sectionExpanded.stock = next
  if (!next) sectionExpanded.raw = false
}

const summaryRef = ref<InstanceType<typeof OrderSummaryCard> | null>(null)
const itemsRef = ref<InstanceType<typeof OrderItemsSection> | null>(null)
const fulfillmentRef = ref<InstanceType<typeof OrderFulfillmentSection> | null>(null)
const afterSalesRef = ref<InstanceType<typeof OrderAfterSalesSection> | null>(null)
const paymentRef = ref<InstanceType<typeof OrderPaymentSection> | null>(null)
const historyRef = ref<InstanceType<typeof OrderHistorySection> | null>(null)
const stockRef = ref<InstanceType<typeof OrderStockEffectsSection> | null>(null)
const rawRef = ref<InstanceType<typeof OrderRawSection> | null>(null)

const afterSalesDialogVisible = ref(false)
const editingAfterSales = ref<AfterSalesTicket | null>(null)

function openCreateAfterSales(): void {
  editingAfterSales.value = null
  afterSalesDialogVisible.value = true
}

function openEditAfterSales(ticket: AfterSalesTicket): void {
  editingAfterSales.value = ticket
  afterSalesDialogVisible.value = true
}

function onAfterSalesSaved(): void {
  sectionExpanded.afterSales = true
  void afterSalesRef.value?.reload()
}

const refreshingAll = ref(false)

async function refreshAll(): Promise<void> {
  refreshingAll.value = true
  try {
    const tasks: Array<Promise<unknown>> = [
      summaryRef.value?.reload() ?? Promise.resolve(),
      itemsRef.value?.reload() ?? Promise.resolve(),
      fulfillmentRef.value?.reload() ?? Promise.resolve(),
      afterSalesRef.value?.reload() ?? Promise.resolve(),
      paymentRef.value?.reload() ?? Promise.resolve(),
      historyRef.value?.reload() ?? Promise.resolve(),
      stockRef.value?.reload() ?? Promise.resolve(),
    ]
    if (sectionExpanded.raw) {
      tasks.push(rawRef.value?.reload() ?? Promise.resolve())
    }
    await Promise.allSettled(tasks)
  } finally {
    refreshingAll.value = false
  }
}
</script>

<template>
  <div class="order-detail-page">
    <PageHeader
      :title="summaryMeta ? `订单 ${summaryMeta.external_order_no}` : `订单 #${orderId}`"
      subtitle="按业务模块独立加载与折叠：概览、商品明细、履约物流、售后处理、金额拆解、状态流转与库存影响。"
      back-to="/orders"
    >
      <template #badge>
        <el-tag v-if="summaryMeta" :type="orderStatusType(summaryMeta.status)" size="small" disable-transitions>
          {{ orderStatusLabel(summaryMeta.status) }}
        </el-tag>
      </template>
      <template #actions>
        <el-button
          v-if="canCreateAfterSales"
          type="primary"
          :icon="Plus"
          @click="openCreateAfterSales"
        >
          新建售后
        </el-button>
        <el-button @click="toggleAllSections">
          {{ allExpanded ? '全部收起' : '全部展开' }}
        </el-button>
        <el-button plain :icon="Refresh" :loading="refreshingAll" @click="refreshAll">
          刷新全部
        </el-button>
      </template>
    </PageHeader>

    <div class="detail-stack">
      <OrderSummaryCard
        ref="summaryRef"
        :tenant-id="tenantId"
        :order-id="orderId"
        @loaded="(val) => (summaryMeta = val)"
      />

      <div class="detail-columns">
        <div class="detail-left">
          <OrderItemsSection
            ref="itemsRef"
            v-model:expanded="sectionExpanded.items"
            :tenant-id="tenantId"
            :order-id="orderId"
            :currency="summaryMeta?.currency"
          />

          <OrderFulfillmentSection
            ref="fulfillmentRef"
            v-model:expanded="sectionExpanded.fulfillment"
            :tenant-id="tenantId"
            :order-id="orderId"
          />

          <OrderAfterSalesSection
            v-if="canReadAfterSales"
            ref="afterSalesRef"
            v-model:expanded="sectionExpanded.afterSales"
            :tenant-id="tenantId"
            :order-id="orderId"
            @create="openCreateAfterSales"
            @edit-ticket="openEditAfterSales"
          />

          <OrderStockEffectsSection
            ref="stockRef"
            v-model:expanded="sectionExpanded.stock"
            :tenant-id="tenantId"
            :order-id="orderId"
          />

          <OrderRawSection
            ref="rawRef"
            v-model:expanded="sectionExpanded.raw"
            :tenant-id="tenantId"
            :order-id="orderId"
          />
        </div>

        <div class="detail-right">
          <OrderPaymentSection
            ref="paymentRef"
            v-model:expanded="sectionExpanded.payment"
            :tenant-id="tenantId"
            :order-id="orderId"
          />

          <OrderHistorySection
            ref="historyRef"
            v-model:expanded="sectionExpanded.history"
            :tenant-id="tenantId"
            :order-id="orderId"
          />
        </div>
      </div>
    </div>

    <AfterSalesFormDialog
      v-if="canCreateAfterSales"
      v-model="afterSalesDialogVisible"
      :tenant-id="tenantId"
      :order-id="editingAfterSales?.order_id ?? orderId"
      :editing-ticket="editingAfterSales"
      @saved="onAfterSalesSaved"
    />
  </div>
</template>

<style scoped>
.order-detail-page {
  min-width: 0;
}

.detail-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.detail-columns {
  display: grid;
  grid-template-columns: minmax(0, 1.8fr) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

@media (max-width: 1120px) {
  .detail-columns {
    grid-template-columns: 1fr;
  }
}

.detail-left,
.detail-right {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

:deep(.page-card) {
  margin-bottom: 0;
}
</style>
