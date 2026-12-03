<script setup lang="ts">
import { useRouter } from 'vue-router'
import { formatDateTime, formatMoney, textOrDash } from '@/utils/format'
import { afterSalesStatusTagType, afterSalesStatusText } from '@/utils/afterSales'
import type { AfterSalesTicket } from '@/types'

const props = defineProps<{
  ticket: AfterSalesTicket | null
  canApprove?: boolean
  canCreate?: boolean
}>()

const visible = defineModel<boolean>({ default: false })

const emit = defineEmits<{
  approve: [ticket: AfterSalesTicket]
  returnRevision: [ticket: AfterSalesTicket]
  edit: [ticket: AfterSalesTicket]
  delete: [ticket: AfterSalesTicket]
}>()

const router = useRouter()
</script>

<template>
  <el-drawer
    v-model="visible"
    :title="ticket ? `售后单 ${ticket.ticket_no}` : '售后详情'"
    size="660px"
    destroy-on-close
  >
    <template v-if="ticket">
      <div class="drawer-top">
        <div class="drawer-badges">
          <el-tag :type="afterSalesStatusTagType(ticket.status)" disable-transitions>
            {{ afterSalesStatusText(ticket.status) }}
          </el-tag>
          <el-tag v-if="ticket.include_refund" size="small" type="danger" effect="plain">退款</el-tag>
          <el-tag v-if="ticket.include_reship" size="small" type="primary" effect="plain">补发</el-tag>
          <el-tag v-if="ticket.include_return" size="small" type="warning" effect="plain">退货</el-tag>
        </div>
        <div class="drawer-actions">
          <template v-if="canApprove && ticket.status === 'pending_approval'">
            <el-button type="success" size="small" @click="emit('approve', ticket)">审批通过</el-button>
            <el-button type="warning" size="small" plain @click="emit('returnRevision', ticket)">退回修改</el-button>
          </template>
          <el-button
            v-if="canCreate && ticket.status === 'returned_for_revision'"
            type="primary"
            size="small"
            @click="emit('edit', ticket)"
          >
            修改并重提
          </el-button>
          <el-button
            v-if="canApprove && ticket.status !== 'deleted'"
            type="danger"
            size="small"
            plain
            @click="emit('delete', ticket)"
          >
            删除审批
          </el-button>
        </div>
      </div>

      <el-descriptions :column="2" border size="small" class="drawer-desc">
        <el-descriptions-item label="售后单号">
          <span class="mono">{{ ticket.ticket_no }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="关联订单">
          <el-link type="primary" class="mono" @click="visible = false; router.push(`/orders/${ticket.order_id}`)">
            {{ ticket.external_order_no }}
          </el-link>
        </el-descriptions-item>
        <el-descriptions-item label="店铺">{{ textOrDash(ticket.store_name) }}</el-descriptions-item>
        <el-descriptions-item label="提交人">{{ textOrDash(ticket.submitted_by_name) }}</el-descriptions-item>
        <el-descriptions-item label="售后创建时间">
          <span class="num">{{ formatDateTime(ticket.created_at) }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="最近提交时间">
          <span class="num">{{ formatDateTime(ticket.submitted_at) }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="审批人">{{ textOrDash(ticket.reviewed_by_name) }}</el-descriptions-item>
        <el-descriptions-item label="审批时间">
          <span class="num">{{ formatDateTime(ticket.reviewed_at) }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="审批意见" :span="2">
          {{ textOrDash(ticket.review_note) }}
        </el-descriptions-item>
        <el-descriptions-item label="售后备注" :span="2">
          {{ textOrDash(ticket.remark) }}
        </el-descriptions-item>
      </el-descriptions>

      <div v-if="ticket.include_refund" class="drawer-block">
        <div class="drawer-block-title">退款方案</div>
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="订单实付金额">
            <span class="num">{{ formatMoney(ticket.order_paid_amount, ticket.currency) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="申请退款金额">
            <strong class="num" style="color: var(--erp-danger)">{{ formatMoney(ticket.refund_amount, ticket.currency) }}</strong>
          </el-descriptions-item>
          <el-descriptions-item label="退款原因" :span="2">{{ textOrDash(ticket.refund_reason) }}</el-descriptions-item>
        </el-descriptions>
      </div>

      <div v-if="ticket.include_reship" class="drawer-block">
        <div class="drawer-block-title">补发方案（{{ ticket.reship_follow_order ? '沿用原订单处理' : '自定义仓库与物流' }}）</div>
        <el-descriptions :column="2" border size="small" style="margin-bottom: 10px">
          <el-descriptions-item label="补发仓库">{{ textOrDash(ticket.reship_stock_place_name) }}</el-descriptions-item>
          <el-descriptions-item label="邮寄方式">{{ textOrDash(ticket.reship_shipping_method) }}</el-descriptions-item>
          <el-descriptions-item label="收件人">{{ textOrDash(ticket.reship_recipient_name) }}</el-descriptions-item>
          <el-descriptions-item label="联系电话">{{ textOrDash(ticket.reship_recipient_phone) }}</el-descriptions-item>
          <el-descriptions-item label="收货地址" :span="2">{{ textOrDash(ticket.reship_address) }}</el-descriptions-item>
        </el-descriptions>
        <el-table :data="ticket.reship_items" border size="small">
          <el-table-column label="补发商品" min-width="200">
            <template #default="{ row }">
              <div>{{ textOrDash(row.item_name) }}</div>
              <div class="text-muted mono" style="font-size: 12px">{{ textOrDash(row.sku_code) }}</div>
            </template>
          </el-table-column>
          <el-table-column label="来源" width="100">
            <template #default="{ row }">{{ row.source_type === 'order_item' ? '本订单' : '商品库' }}</template>
          </el-table-column>
          <el-table-column label="数量" width="80" align="right">
            <template #default="{ row }"><span class="num">{{ row.quantity }}</span></template>
          </el-table-column>
        </el-table>
      </div>

      <div v-if="ticket.include_return" class="drawer-block">
        <div class="drawer-block-title">退货方案</div>
        <el-descriptions :column="2" border size="small" style="margin-bottom: 10px">
          <el-descriptions-item label="退货仓库">{{ textOrDash(ticket.return_stock_place_name) }}</el-descriptions-item>
          <el-descriptions-item label="退货物流单号">{{ textOrDash(ticket.return_tracking_number) }}</el-descriptions-item>
        </el-descriptions>
        <el-table v-if="ticket.return_items.length" :data="ticket.return_items" border size="small">
          <el-table-column label="退货商品" min-width="200">
            <template #default="{ row }">
              <div>{{ textOrDash(row.item_name) }}</div>
              <div class="text-muted mono" style="font-size: 12px">{{ textOrDash(row.sku_code) }}</div>
            </template>
          </el-table-column>
          <el-table-column label="数量" width="80" align="right">
            <template #default="{ row }"><span class="num">{{ row.quantity }}</span></template>
          </el-table-column>
        </el-table>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.drawer-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}

.drawer-badges,
.drawer-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.drawer-desc {
  margin-bottom: 16px;
}

.drawer-block {
  margin-top: 16px;
}

.drawer-block-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--erp-text);
  margin-bottom: 8px;
}
</style>
