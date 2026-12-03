<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Search } from '@element-plus/icons-vue'
import { afterSalesApi } from '@/api/afterSales'
import { useTableQuery } from '@/composables/useTableQuery'
import { useTenantStore } from '@/stores/tenant'
import PageHeader from '@/components/common/PageHeader.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import AfterSalesDetailDrawer from '@/components/sales/AfterSalesDetailDrawer.vue'
import AfterSalesFormDialog from '@/components/sales/AfterSalesFormDialog.vue'
import { formatDateTime, formatMoney, stringOrUndefined, textOrDash } from '@/utils/format'
import { afterSalesStatusTagType, afterSalesStatusText } from '@/utils/afterSales'
import type { AfterSalesTicket } from '@/types'

const router = useRouter()
const tenant = useTenantStore()
const tid = (): string => tenant.requireTenantId()

const canCreate = computed(() => tenant.has('after_sales.create'))
const canApprove = computed(() => tenant.has('after_sales.approve'))

const query = reactive({
  status: '',
  service_type: '',
  q: '',
})

const {
  rows,
  total,
  page,
  pageSize,
  loading,
  search,
  reload,
  handlePageChange,
  handleSizeChange,
} = useTableQuery<AfterSalesTicket>((params) =>
  afterSalesApi.tickets(tid(), {
    page: params.page,
    page_size: params.page_size,
    status: stringOrUndefined(query.status),
    service_type: stringOrUndefined(query.service_type),
    q: stringOrUndefined(query.q),
  }),
)

const drawerVisible = ref(false)
const activeTicket = ref<AfterSalesTicket | null>(null)

const formVisible = ref(false)
const editingTicket = ref<AfterSalesTicket | null>(null)

function openDetail(row: AfterSalesTicket): void {
  activeTicket.value = row
  drawerVisible.value = true
}

function openEdit(row: AfterSalesTicket): void {
  drawerVisible.value = false
  editingTicket.value = row
  formVisible.value = true
}

async function handleApprove(row: AfterSalesTicket): Promise<void> {
  try {
    const res = await ElMessageBox.prompt('可填写审批通过备注（选填）', `审批通过 ${row.ticket_no}`, {
      confirmButtonText: '审批通过',
      cancelButtonText: '取消',
      inputPlaceholder: '审批意见',
    })
    await afterSalesApi.approveTicket(tid(), row.id, res.value || '')
    ElMessage.success('已审批通过')
    drawerVisible.value = false
    await reload()
  } catch {
    // 取消或错误提示由拦截器统一处理
  }
}

async function handleReturn(row: AfterSalesTicket): Promise<void> {
  try {
    const res = await ElMessageBox.prompt('请填写退回修改原因（必填）', `退回修改 ${row.ticket_no}`, {
      confirmButtonText: '退回修改',
      cancelButtonText: '取消',
      inputPlaceholder: '请说明需要补充或修改的内容',
      inputValidator: (v) => (v && v.trim().length > 0 ? true : '请填写退回原因'),
    })
    await afterSalesApi.returnTicket(tid(), row.id, res.value)
    ElMessage.success('已退回修改')
    drawerVisible.value = false
    await reload()
  } catch {
    // 取消或错误提示由拦截器统一处理
  }
}

async function handleDelete(row: AfterSalesTicket): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认删除售后审批单 ${row.ticket_no} 吗？删除后将不再占用订单可退额度。`, '删除确认', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
    await afterSalesApi.deleteTicket(tid(), row.id)
    ElMessage.success('已删除售后单')
    drawerVisible.value = false
    await reload()
  } catch {
    // 取消或错误提示由拦截器统一处理
  }
}

async function handleFormSaved(): Promise<void> {
  editingTicket.value = null
  await reload()
}

function goOrderDetail(row: AfterSalesTicket): void {
  void router.push(`/orders/${row.order_id}`)
}

onMounted(() => {
  void reload()
})
</script>

<template>
  <div class="page-stack">
    <PageHeader
      title="售后处理"
      subtitle="集中处理各订单发起的退款、补发、退货审批单，可查看提交人、创建时间、备注与审批状态。"
    >
      <template #actions>
        <el-button :icon="Refresh" :loading="loading" @click="reload">刷新</el-button>
      </template>
    </PageHeader>

    <el-card class="filter-card" shadow="never">
      <div class="filter-bar">
        <div class="filter-group">
          <el-radio-group v-model="query.status" @change="search">
            <el-radio-button label="">全部状态</el-radio-button>
            <el-radio-button label="pending_approval">等待审批</el-radio-button>
            <el-radio-button label="approved">审批通过</el-radio-button>
            <el-radio-button label="returned_for_revision">退回修改</el-radio-button>
          </el-radio-group>

          <el-select
            v-model="query.service_type"
            clearable
            placeholder="售后类型"
            style="width: 140px"
            @change="search"
          >
            <el-option label="包含退款" value="refund" />
            <el-option label="包含补发" value="reship" />
            <el-option label="包含退货" value="return" />
          </el-select>

          <el-input
            v-model="query.q"
            clearable
            placeholder="搜索售后单号 / 订单号 / 提交人 / 备注"
            style="width: 280px"
            @keyup.enter="search"
            @clear="search"
          />
          <el-button type="primary" :icon="Search" @click="search">查询</el-button>
        </div>
      </div>

      <el-table :data="rows" v-loading="loading" stripe>
        <el-table-column label="售后单号 / 订单号" min-width="210">
          <template #default="{ row }">
            <div class="ticket-main">
              <span class="ticket-no">{{ row.ticket_no }}</span>
              <el-button link type="primary" size="small" @click="goOrderDetail(row as AfterSalesTicket)">
                订单 #{{ row.order_id }}（{{ row.external_order_no }}）
              </el-button>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="店铺" min-width="130">
          <template #default="{ row }">
            <span>{{ textOrDash(row.store_name) }}</span>
          </template>
        </el-table-column>

        <el-table-column label="售后类型与摘要" min-width="250">
          <template #default="{ row }">
            <div class="summary-block">
              <div class="type-tags">
                <el-tag v-if="row.include_refund" size="small" type="danger" effect="plain">
                  退款 {{ formatMoney(row.refund_amount, row.currency) }}
                </el-tag>
                <el-tag v-if="row.include_reship" size="small" type="primary" effect="plain">
                  补发 {{ row.reship_items?.length ?? 0 }} 项
                </el-tag>
                <el-tag v-if="row.include_return" size="small" type="warning" effect="plain">
                  退货 · {{ textOrDash(row.return_stock_place_name) }}
                </el-tag>
              </div>
              <div v-if="row.include_reship" class="summary-sub">
                补发方式：{{ row.reship_follow_order ? '沿用原订单处理' : `${textOrDash(row.reship_stock_place_name)} / ${textOrDash(row.reship_shipping_method)}` }}
              </div>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="审批状态" width="120">
          <template #default="{ row }">
            <el-tag :type="afterSalesStatusTagType(row.status)" disable-transitions>
              {{ afterSalesStatusText(row.status) }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="提交人 / 创建时间" min-width="180">
          <template #default="{ row }">
            <div>{{ textOrDash(row.submitted_by_name) }}</div>
            <div class="summary-sub">{{ formatDateTime(row.created_at) }}</div>
          </template>
        </el-table-column>

        <el-table-column label="备注 / 审批意见" min-width="200">
          <template #default="{ row }">
            <div class="note-cell" :title="row.remark">{{ textOrDash(row.remark) }}</div>
            <div v-if="row.review_note" class="review-sub" :title="row.review_note">
              审批：{{ row.review_note }}
            </div>
          </template>
        </el-table-column>

        <el-table-column label="操作" width="220" fixed="right">
          <template #default="{ row }">
            <div class="action-links">
              <el-button link type="primary" @click="openDetail(row as AfterSalesTicket)">详情</el-button>
              <template v-if="canApprove && row.status === 'pending_approval'">
                <el-button link type="success" @click="handleApprove(row as AfterSalesTicket)">审批通过</el-button>
                <el-button link type="warning" @click="handleReturn(row as AfterSalesTicket)">退回修改</el-button>
              </template>
              <el-button
                v-if="canCreate && row.status === 'returned_for_revision'"
                link
                type="primary"
                @click="openEdit(row as AfterSalesTicket)"
              >
                修改重提
              </el-button>
              <el-button
                v-if="canApprove && row.status !== 'deleted'"
                link
                type="danger"
                @click="handleDelete(row as AfterSalesTicket)"
              >
                删除
              </el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>

      <PaginationBar
        :total="total"
        :page="page"
        :page-size="pageSize"
        @page-change="handlePageChange"
        @size-change="handleSizeChange"
      />
    </el-card>

    <AfterSalesDetailDrawer
      v-model="drawerVisible"
      :ticket="activeTicket"
      :can-approve="canApprove"
      :can-create="canCreate"
      @approve="handleApprove"
      @return-revision="handleReturn"
      @edit="openEdit"
      @delete="handleDelete"
    />

    <AfterSalesFormDialog
      v-if="editingTicket"
      v-model="formVisible"
      :tenant-id="tid()"
      :order-id="editingTicket.order_id"
      :editing-ticket="editingTicket"
      @saved="handleFormSaved"
    />
  </div>
</template>

<style scoped>
.page-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.filter-card {
  border-radius: 12px;
}

.filter-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
  gap: 12px;
  flex-wrap: wrap;
}

.filter-group {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.ticket-main {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
}

.ticket-no {
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.summary-block {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.type-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.summary-sub {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.note-cell {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.review-sub {
  margin-top: 2px;
  font-size: 12px;
  color: var(--el-color-warning-dark-2, #b88230);
}

.action-links {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}
</style>
