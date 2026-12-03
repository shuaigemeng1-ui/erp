<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Download, Refresh, Search } from '@element-plus/icons-vue'
import { afterSalesApi } from '@/api/afterSales'
import { channelsApi } from '@/api/channels'
import { useTableQuery } from '@/composables/useTableQuery'
import { useTenantStore } from '@/stores/tenant'
import PageHeader from '@/components/common/PageHeader.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import JsonBlock from '@/components/JsonBlock.vue'
import { formatDateTime, formatMoney, stringOrUndefined, textOrDash } from '@/utils/format'
import {
  tiktokReturnStatusTagType,
  tiktokReturnStatusText,
  tiktokReturnTypeText,
} from '@/utils/afterSales'
import type { Store, TikTokRejectReason, TikTokReturnOrder } from '@/types'

const router = useRouter()
const tenant = useTenantStore()
const tid = (): string => tenant.requireTenantId()

const canManage = computed(() => tenant.has('after_sales.tiktok_manage'))

const query = reactive({
  record_kind: '',
  store_id: '',
  return_type: '',
  q: '',
})

const stores = ref<Store[]>([])
const tiktokStores = computed(() =>
  stores.value.filter((s) => (s.channel || '').toLowerCase() === 'tiktok'),
)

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
} = useTableQuery<TikTokReturnOrder>((params) =>
  afterSalesApi.tiktokReturns(tid(), {
    page: params.page,
    page_size: params.page_size,
    record_kind: stringOrUndefined(query.record_kind),
    store_id: stringOrUndefined(query.store_id),
    return_type: stringOrUndefined(query.return_type),
    q: stringOrUndefined(query.q),
  }),
)

async function loadStores(): Promise<void> {
  if (!tenant.has('store.read')) return
  try {
    stores.value = await channelsApi.stores(tid())
  } catch {
    // 忽略店铺列表加载错误
  }
}

const syncing = ref(false)

async function handleSync(): Promise<void> {
  syncing.value = true
  try {
    const storeId = stringOrUndefined(query.store_id)
    const res = await afterSalesApi.syncTikTokReturns(tid(), storeId)
    if (res.errors?.length) {
      ElMessage.warning(
        `已同步 ${res.synced_returns} 条退款退货单、${res.synced_cancellations} 条取消单，部分店铺提示：${res.errors.join('；')}`,
      )
    } else {
      ElMessage.success(
        `同步完成：退款退货单 ${res.synced_returns} 条，取消单 ${res.synced_cancellations} 条`,
      )
    }
    await reload()
  } catch {
    // 统一拦截器提示错误
  } finally {
    syncing.value = false
  }
}

// 详情与处理流水抽屉
const detailVisible = ref(false)
const activeRecord = ref<TikTokReturnOrder | null>(null)
const recordsLoading = ref(false)
const returnRecords = ref<Array<Record<string, unknown>>>([])

async function openDetail(row: TikTokReturnOrder): Promise<void> {
  activeRecord.value = row
  detailVisible.value = true
  returnRecords.value = []
  if (row.record_kind === 'return') {
    recordsLoading.value = true
    try {
      const res = await afterSalesApi.tiktokReturnRecords(tid(), row.id)
      returnRecords.value = res.records ?? []
    } catch {
      // 允许仅查看本地缓存详情
    } finally {
      recordsLoading.value = false
    }
  }
}

interface DecisionOption {
  label: string
  value: string
}

function getApproveOptions(row: TikTokReturnOrder): DecisionOption[] {
  if (row.record_kind === 'cancellation') {
    return [{ label: '同意买家取消订单 (APPROVE_CANCEL)', value: 'APPROVE_CANCEL' }]
  }
  if (row.return_type === 'REPLACEMENT') {
    return [
      { label: '同意换货申请 (APPROVE_REPLACEMENT)', value: 'APPROVE_REPLACEMENT' },
      { label: '直接退款替代换货 (ISSUE_REPLACEMENT_REFUND)', value: 'ISSUE_REPLACEMENT_REFUND' },
    ]
  }
  if (row.return_type === 'REFUND') {
    return [{ label: '同意仅退款 (APPROVE_REFUND)', value: 'APPROVE_REFUND' }]
  }
  if (row.return_status === 'BUYER_SHIPPED_ITEM') {
    return [
      { label: '确认收货并退款 (APPROVE_RECEIVED_PACKAGE)', value: 'APPROVE_RECEIVED_PACKAGE' },
      { label: '直接同意退款 (APPROVE_REFUND)', value: 'APPROVE_REFUND' },
      { label: '同意退货请求 (APPROVE_RETURN)', value: 'APPROVE_RETURN' },
    ]
  }
  return [
    { label: '同意退货并等待买家寄回 (APPROVE_RETURN)', value: 'APPROVE_RETURN' },
    { label: '直接同意退款 (APPROVE_REFUND)', value: 'APPROVE_REFUND' },
    { label: '确认收到退件并退款 (APPROVE_RECEIVED_PACKAGE)', value: 'APPROVE_RECEIVED_PACKAGE' },
  ]
}

function getRejectOptions(row: TikTokReturnOrder): DecisionOption[] {
  if (row.record_kind === 'cancellation') {
    return [{ label: '拒绝买家取消申请 (REJECT_CANCEL)', value: 'REJECT_CANCEL' }]
  }
  if (row.return_type === 'REPLACEMENT') {
    return [{ label: '拒绝换货申请 (REJECT_REPLACEMENT)', value: 'REJECT_REPLACEMENT' }]
  }
  if (row.return_type === 'REFUND') {
    return [{ label: '拒绝仅退款申请 (REJECT_REFUND)', value: 'REJECT_REFUND' }]
  }
  if (row.return_status === 'BUYER_SHIPPED_ITEM') {
    return [
      { label: '拒收退回包裹 (REJECT_RECEIVED_PACKAGE)', value: 'REJECT_RECEIVED_PACKAGE' },
      { label: '拒绝退货申请 (REJECT_RETURN)', value: 'REJECT_RETURN' },
      { label: '拒绝退款申请 (REJECT_REFUND)', value: 'REJECT_REFUND' },
    ]
  }
  return [
    { label: '拒绝退货申请 (REJECT_RETURN)', value: 'REJECT_RETURN' },
    { label: '拒绝退款申请 (REJECT_REFUND)', value: 'REJECT_REFUND' },
    { label: '拒收退回包裹 (REJECT_RECEIVED_PACKAGE)', value: 'REJECT_RECEIVED_PACKAGE' },
  ]
}

function isActionableStatus(row: TikTokReturnOrder): boolean {
  const s = (row.return_status || '').toUpperCase()
  return s.includes('PENDING') || s === 'BUYER_SHIPPED_ITEM'
}

// 同意弹窗
const approveVisible = ref(false)
const approveSubmitting = ref(false)
const approveTarget = ref<TikTokReturnOrder | null>(null)
const approveForm = reactive({
  decision: '',
  buyer_keep_item: false,
})

function openApprove(row: TikTokReturnOrder): void {
  const opts = getApproveOptions(row)
  approveTarget.value = row
  approveForm.decision = opts[0]?.value ?? 'APPROVE_REFUND'
  approveForm.buyer_keep_item = false
  approveVisible.value = true
}

async function submitApprove(): Promise<void> {
  if (!approveTarget.value || !approveForm.decision) return
  approveSubmitting.value = true
  try {
    await afterSalesApi.approveTikTokReturn(tid(), approveTarget.value.id, {
      decision: approveForm.decision,
      buyer_keep_item: approveForm.buyer_keep_item,
    })
    ElMessage.success('已向 TikTok 提交同意处理结果')
    approveVisible.value = false
    detailVisible.value = false
    await reload()
  } catch {
    // 错误提示由拦截器处理
  } finally {
    approveSubmitting.value = false
  }
}

// 拒绝弹窗
const rejectVisible = ref(false)
const rejectSubmitting = ref(false)
const rejectReasonsLoading = ref(false)
const rejectTarget = ref<TikTokReturnOrder | null>(null)
const rejectReasons = ref<TikTokRejectReason[]>([])
const rejectForm = reactive({
  decision: '',
  reject_reason: '',
  comment: '',
})

async function loadRejectReasons(): Promise<void> {
  if (!rejectTarget.value || !rejectForm.decision) return
  rejectReasonsLoading.value = true
  rejectReasons.value = []
  try {
    const reasons = await afterSalesApi.tiktokRejectReasons(
      tid(),
      rejectTarget.value.id,
      rejectForm.decision,
    )
    rejectReasons.value = reasons
    if (reasons.length > 0 && !reasons.some((r) => r.name === rejectForm.reject_reason)) {
      rejectForm.reject_reason = reasons[0]?.name ?? ''
    }
  } catch {
    // 当前单据状态不支持拉取平台枚举时允许手动填写
  } finally {
    rejectReasonsLoading.value = false
  }
}

function openReject(row: TikTokReturnOrder): void {
  const opts = getRejectOptions(row)
  rejectTarget.value = row
  rejectForm.decision = opts[0]?.value ?? 'REJECT_REFUND'
  rejectForm.reject_reason = ''
  rejectForm.comment = ''
  rejectVisible.value = true
  void loadRejectReasons()
}

async function submitReject(): Promise<void> {
  if (!rejectTarget.value || !rejectForm.decision) return
  if (!rejectForm.reject_reason.trim()) {
    ElMessage.warning('请选择或填写 TikTok 拒绝原因编码')
    return
  }
  rejectSubmitting.value = true
  try {
    await afterSalesApi.rejectTikTokReturn(tid(), rejectTarget.value.id, {
      decision: rejectForm.decision,
      reject_reason: rejectForm.reject_reason.trim(),
      comment: rejectForm.comment.trim() || undefined,
    })
    ElMessage.success('已向 TikTok 提交拒绝处理结果')
    rejectVisible.value = false
    detailVisible.value = false
    await reload()
  } catch {
    // 错误提示由拦截器处理
  } finally {
    rejectSubmitting.value = false
  }
}

function readStr(item: Record<string, unknown>, ...keys: string[]): string {
  for (const k of keys) {
    const v = item[k]
    if (typeof v === 'string' && v.trim()) return v
    if (typeof v === 'number') return String(v)
  }
  return '-'
}

function goOrderDetail(row: TikTokReturnOrder): void {
  if (row.order_id) {
    void router.push(`/orders/${row.order_id}`)
  }
}

onMounted(() => {
  void Promise.all([loadStores(), reload()])
})
</script>

<template>
  <div class="page-stack">
    <PageHeader
      title="TikTok 退款退货"
      subtitle="同步 TikTok Shop 官方退款、退货、换货与买家取消订单申请，支持查看处理流水及在线同意/拒绝。"
    >
      <template #actions>
        <el-button :icon="Refresh" :loading="loading" @click="reload">刷新</el-button>
        <el-button
          v-if="canManage"
          type="primary"
          :icon="Download"
          :loading="syncing"
          @click="handleSync"
        >
          同步 TikTok 退款退货
        </el-button>
      </template>
    </PageHeader>

    <el-card class="filter-card" shadow="never">
      <div class="filter-bar">
        <div class="filter-group">
          <el-radio-group v-model="query.record_kind" @change="search">
            <el-radio-button label="">全部申请</el-radio-button>
            <el-radio-button label="return">退款/退货/换货</el-radio-button>
            <el-radio-button label="cancellation">买家取消单</el-radio-button>
          </el-radio-group>

          <el-select
            v-model="query.store_id"
            clearable
            placeholder="全部 TikTok 店铺"
            style="width: 180px"
            @change="search"
          >
            <el-option
              v-for="s in tiktokStores"
              :key="s.id"
              :label="s.name"
              :value="String(s.id)"
            />
          </el-select>

          <el-select
            v-model="query.return_type"
            clearable
            placeholder="平台售后类型"
            style="width: 145px"
            @change="search"
          >
            <el-option label="仅退款" value="REFUND" />
            <el-option label="退货退款" value="RETURN_AND_REFUND" />
            <el-option label="换货" value="REPLACEMENT" />
            <el-option label="买家取消" value="CANCEL" />
          </el-select>

          <el-input
            v-model="query.q"
            clearable
            placeholder="搜索 TikTok 售后单号 / 订单号 / 物流单号 / 原因"
            style="width: 280px"
            @keyup.enter="search"
            @clear="search"
          />
          <el-button type="primary" :icon="Search" @click="search">查询</el-button>
        </div>
      </div>

      <el-table :data="rows" v-loading="loading" stripe>
        <el-table-column label="TikTok 售后单号 / 订单号" min-width="230">
          <template #default="{ row }">
            <div class="id-stack">
              <span class="mono-strong">{{ row.external_return_id }}</span>
              <div>
                <el-button
                  v-if="row.order_id"
                  link
                  type="primary"
                  size="small"
                  @click="goOrderDetail(row as TikTokReturnOrder)"
                >
                  订单 {{ row.external_order_no }}
                </el-button>
                <span v-else class="sub-muted">订单 {{ textOrDash(row.external_order_no) }}</span>
              </div>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="店铺" min-width="130">
          <template #default="{ row }">{{ textOrDash(row.store_name) }}</template>
        </el-table-column>

        <el-table-column label="类型 / 发起方" width="150">
          <template #default="{ row }">
            <div class="type-col">
              <el-tag size="small" effect="plain">{{ tiktokReturnTypeText(row.return_type) }}</el-tag>
              <span class="sub-muted">发起方：{{ textOrDash(row.role) }}</span>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="退款总额" width="130" align="right">
          <template #default="{ row }">
            <strong>{{ formatMoney(row.refund_total, row.currency) }}</strong>
          </template>
        </el-table-column>

        <el-table-column label="售后原因与退货物流" min-width="240">
          <template #default="{ row }">
            <div>{{ textOrDash(row.return_reason_text || row.return_reason) }}</div>
            <div v-if="row.return_tracking_number || row.return_provider_name" class="sub-muted">
              物流：{{ textOrDash(row.return_provider_name) }} {{ row.return_tracking_number }}
            </div>
          </template>
        </el-table-column>

        <el-table-column label="平台状态" width="140">
          <template #default="{ row }">
            <el-tag :type="tiktokReturnStatusTagType(row.return_status)" disable-transitions>
              {{ tiktokReturnStatusText(row.return_status) }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="平台更新时间" width="165">
          <template #default="{ row }">
            {{ formatDateTime(row.platform_updated_at || row.synced_at) }}
          </template>
        </el-table-column>

        <el-table-column label="操作" width="200" fixed="right">
          <template #default="{ row }">
            <div class="action-links">
              <el-button link type="primary" @click="openDetail(row as TikTokReturnOrder)">详情 / 流水</el-button>
              <template v-if="canManage && isActionableStatus(row as TikTokReturnOrder)">
                <el-button link type="success" @click="openApprove(row as TikTokReturnOrder)">同意</el-button>
                <el-button link type="danger" @click="openReject(row as TikTokReturnOrder)">拒绝</el-button>
              </template>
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

    <!-- 详情与流水抽屉 -->
    <el-drawer
      v-model="detailVisible"
      :title="activeRecord ? `TikTok 售后单 ${activeRecord.external_return_id}` : 'TikTok 售后详情'"
      size="680px"
      destroy-on-close
    >
      <template v-if="activeRecord">
        <div class="drawer-actions-bar">
          <div class="drawer-tags">
            <el-tag :type="tiktokReturnStatusTagType(activeRecord.return_status)">
              {{ tiktokReturnStatusText(activeRecord.return_status) }}
            </el-tag>
            <el-tag effect="plain">{{ tiktokReturnTypeText(activeRecord.return_type) }}</el-tag>
            <el-tag v-if="activeRecord.is_quick_refund" type="warning" effect="plain">极速退款</el-tag>
          </div>
          <div v-if="canManage && isActionableStatus(activeRecord)" class="drawer-btns">
            <el-button type="success" size="small" @click="openApprove(activeRecord)">同意申请</el-button>
            <el-button type="danger" size="small" plain @click="openReject(activeRecord)">拒绝申请</el-button>
          </div>
        </div>

        <el-descriptions :column="2" border size="small" style="margin-bottom: 16px">
          <el-descriptions-item label="店铺">{{ textOrDash(activeRecord.store_name) }}</el-descriptions-item>
          <el-descriptions-item label="平台订单号">
            <el-button
              v-if="activeRecord.order_id"
              link
              type="primary"
              @click="goOrderDetail(activeRecord)"
            >
              {{ activeRecord.external_order_no }}
            </el-button>
            <span v-else>{{ textOrDash(activeRecord.external_order_no) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="退款总额">{{ formatMoney(activeRecord.refund_total, activeRecord.currency) }}</el-descriptions-item>
          <el-descriptions-item label="商品小计 / 运费">{{ formatMoney(activeRecord.refund_subtotal, activeRecord.currency) }} / {{ formatMoney(activeRecord.refund_shipping_fee, activeRecord.currency) }}</el-descriptions-item>
          <el-descriptions-item label="发起方">{{ textOrDash(activeRecord.role) }}</el-descriptions-item>
          <el-descriptions-item label="退货物流">{{ textOrDash(activeRecord.return_provider_name) }} {{ activeRecord.return_tracking_number }}</el-descriptions-item>
          <el-descriptions-item label="原因说明" :span="2">
            {{ textOrDash(activeRecord.return_reason_text || activeRecord.return_reason) }}
          </el-descriptions-item>
          <el-descriptions-item label="平台创建时间">{{ formatDateTime(activeRecord.platform_created_at) }}</el-descriptions-item>
          <el-descriptions-item label="最近同步时间">{{ formatDateTime(activeRecord.synced_at) }}</el-descriptions-item>
        </el-descriptions>

        <div class="section-heading">涉及商品明细（{{ activeRecord.line_items_json?.length ?? 0 }}）</div>
        <el-table
          :data="activeRecord.line_items_json || []"
          size="small"
          border
          style="margin-bottom: 16px"
        >
          <el-table-column label="商品" min-width="200">
            <template #default="{ row }">
              <div>{{ readStr(row, 'product_name') }}</div>
              <div class="sub-muted">SKU: {{ readStr(row, 'seller_sku', 'sku_name', 'sku_id') }}</div>
            </template>
          </el-table-column>
          <el-table-column label="订单行 ID" width="160">
            <template #default="{ row }">{{ readStr(row, 'order_line_item_id') }}</template>
          </el-table-column>
          <el-table-column label="退货数量" width="90" align="right">
            <template #default="{ row }">{{ readStr(row, 'quantity') }}</template>
          </el-table-column>
        </el-table>

        <template v-if="activeRecord.record_kind === 'return'">
          <div class="section-heading">TikTok 处理记录与协商流水</div>
          <div v-loading="recordsLoading">
            <el-empty v-if="!recordsLoading && returnRecords.length === 0" description="暂无平台协商流水" />
            <JsonBlock v-else :value="returnRecords" />
          </div>
        </template>
      </template>
    </el-drawer>

    <!-- 同意申请弹窗 -->
    <el-dialog v-model="approveVisible" title="同意 TikTok 售后申请" width="480px" destroy-on-close>
      <el-form v-if="approveTarget" label-position="top">
        <el-form-item label="处理决策 (Decision)">
          <el-select v-model="approveForm.decision" style="width: 100%">
            <el-option
              v-for="opt in getApproveOptions(approveTarget)"
              :key="opt.value"
              :label="opt.label"
              :value="opt.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="approveTarget.record_kind === 'return'" label="是否允许买家保留商品 (仅退款免退件)">
          <el-switch v-model="approveForm.buyer_keep_item" active-text="买家保留商品" inactive-text="按正常退货流程" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="approveVisible = false">取消</el-button>
        <el-button type="success" :loading="approveSubmitting" @click="submitApprove">确认同意并回传平台</el-button>
      </template>
    </el-dialog>

    <!-- 拒绝申请弹窗 -->
    <el-dialog v-model="rejectVisible" title="拒绝 TikTok 售后申请" width="520px" destroy-on-close>
      <el-form v-if="rejectTarget" label-position="top">
        <el-form-item label="拒绝决策 (Decision)">
          <el-select v-model="rejectForm.decision" style="width: 100%" @change="loadRejectReasons">
            <el-option
              v-for="opt in getRejectOptions(rejectTarget)"
              :key="opt.value"
              :label="opt.label"
              :value="opt.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="TikTok 拒绝原因编码 (Reject Reason)" required>
          <el-select
            v-if="rejectReasons.length > 0"
            v-model="rejectForm.reject_reason"
            v-loading="rejectReasonsLoading"
            filterable
            allow-create
            default-first-option
            placeholder="请选择平台支持的拒绝原因"
            style="width: 100%"
          >
            <el-option
              v-for="r in rejectReasons"
              :key="r.name"
              :label="`${r.text} (${r.name})`"
              :value="r.name"
            />
          </el-select>
          <el-input
            v-else
            v-model="rejectForm.reject_reason"
            placeholder="输入平台拒绝原因编码，例如 seller_reject_apply_package_not_received"
          />
          <div v-if="!rejectReasonsLoading && rejectReasons.length === 0" class="sub-muted" style="margin-top: 4px">
            未获取到平台可用原因列表（仅待审核或买家已寄回单据支持拉取），可手动输入原因编码提交。
          </div>
        </el-form-item>
        <el-form-item label="补充说明 (Comment，选填)">
          <el-input
            v-model="rejectForm.comment"
            type="textarea"
            :rows="3"
            maxlength="500"
            show-word-limit
            placeholder="向 TikTok 与买家说明拒绝原因"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="rejectVisible = false">取消</el-button>
        <el-button type="danger" :loading="rejectSubmitting" @click="submitReject">确认拒绝并回传平台</el-button>
      </template>
    </el-dialog>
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

.id-stack {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.mono-strong {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-weight: 600;
}

.type-col {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}

.sub-muted {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.action-links {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.drawer-actions-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 14px;
  margin-bottom: 14px;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.drawer-tags {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.drawer-btns {
  display: flex;
  gap: 8px;
}

.section-heading {
  font-weight: 600;
  margin-bottom: 8px;
  color: var(--el-text-color-primary);
}
</style>
