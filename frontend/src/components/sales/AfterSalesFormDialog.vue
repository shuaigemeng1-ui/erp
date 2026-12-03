<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Delete, Plus } from '@element-plus/icons-vue'
import { afterSalesApi } from '@/api/afterSales'
import { formatMoney, textOrDash } from '@/utils/format'
import type {
  AfterSalesOrderContext,
  AfterSalesTicket,
  AfterSalesTicketUpsertPayload,
  CatalogSkuOption,
  EntityId,
} from '@/types'

interface DraftItemRow {
  key: string
  source_type: 'order_item' | 'catalog_sku'
  order_item_id?: EntityId | null
  sku_id?: EntityId | null
  sku_code: string
  item_name: string
  sku_name: string
  image_url: string
  quantity: number
}

const props = defineProps<{
  tenantId: EntityId
  orderId: EntityId
  editingTicket?: AfterSalesTicket | null
}>()

const visible = defineModel<boolean>({ default: false })

const emit = defineEmits<{
  saved: [ticket: AfterSalesTicket]
}>()

const contextLoading = ref(false)
const submitting = ref(false)
const ctx = ref<AfterSalesOrderContext | null>(null)

const form = reactive({
  include_refund: true,
  include_reship: false,
  include_return: false,
  refund_amount: 0,
  refund_reason: '',
  reship_follow_order: true,
  reship_stock_place_id: '' as string | number,
  reship_shipping_method: '',
  reship_recipient_name: '',
  reship_recipient_phone: '',
  reship_address: '',
  return_stock_place_id: '' as string | number,
  return_tracking_number: '',
  remark: '',
})

const reshipItems = ref<DraftItemRow[]>([])
const returnItems = ref<DraftItemRow[]>([])

const selectedOrderItemToAdd = ref<string>('')
const addOrderQty = ref(1)
const catalogSearchLoading = ref(false)
const catalogSkuOptions = ref<CatalogSkuOption[]>([])
const selectedCatalogSkuToAdd = ref<string>('')
const addCatalogQty = ref(1)
const selectedReturnOrderItem = ref<string>('')
const addReturnQty = ref(1)

const maxRefundable = computed(() => {
  if (!ctx.value) return 0
  const baseRemaining = Number(ctx.value.remaining_refundable_amount ?? 0)
  const editingOwn =
    props.editingTicket && props.editingTicket.include_refund
      ? Number(props.editingTicket.refund_amount ?? 0)
      : 0
  const cap = Number(ctx.value.order_paid_amount ?? 0)
  return Math.max(0, Math.min(cap, Number((baseRemaining + editingOwn).toFixed(4))))
})

async function loadContext(): Promise<void> {
  if (!props.tenantId || !props.orderId) return
  contextLoading.value = true
  try {
    ctx.value = await afterSalesApi.orderContext(props.tenantId, props.orderId)
    initFormFromProps()
  } finally {
    contextLoading.value = false
  }
}

function initFormFromProps(): void {
  const t = props.editingTicket
  const c = ctx.value
  if (t) {
    form.include_refund = Boolean(t.include_refund)
    form.include_reship = Boolean(t.include_reship)
    form.include_return = Boolean(t.include_return)
    form.refund_amount = Number(t.refund_amount ?? 0)
    form.refund_reason = t.refund_reason || ''
    form.reship_follow_order = Boolean(t.reship_follow_order)
    form.reship_stock_place_id = t.reship_stock_place_id ? String(t.reship_stock_place_id) : ''
    form.reship_shipping_method = t.reship_shipping_method || ''
    form.reship_recipient_name = t.reship_recipient_name || c?.default_recipient_name || ''
    form.reship_recipient_phone = t.reship_recipient_phone || c?.default_recipient_phone || ''
    form.reship_address = t.reship_address || c?.default_address || ''
    form.return_stock_place_id = t.return_stock_place_id ? String(t.return_stock_place_id) : ''
    form.return_tracking_number = t.return_tracking_number || ''
    form.remark = t.remark || ''
    reshipItems.value = (t.reship_items ?? []).map((x, idx) => ({
      key: `edit-re-${x.id}-${idx}`,
      source_type: x.source_type === 'catalog_sku' ? 'catalog_sku' : 'order_item',
      order_item_id: x.order_item_id,
      sku_id: x.sku_id,
      sku_code: x.sku_code,
      item_name: x.item_name,
      sku_name: x.sku_name,
      image_url: x.image_url,
      quantity: x.quantity,
    }))
    returnItems.value = (t.return_items ?? []).map((x, idx) => ({
      key: `edit-rt-${x.id}-${idx}`,
      source_type: x.source_type === 'catalog_sku' ? 'catalog_sku' : 'order_item',
      order_item_id: x.order_item_id,
      sku_id: x.sku_id,
      sku_code: x.sku_code,
      item_name: x.item_name,
      sku_name: x.sku_name,
      image_url: x.image_url,
      quantity: x.quantity,
    }))
  } else {
    form.include_refund = maxRefundable.value > 0
    form.include_reship = false
    form.include_return = false
    form.refund_amount = maxRefundable.value > 0 ? maxRefundable.value : 0
    form.refund_reason = ''
    form.reship_follow_order = true
    const defaultPlace = c?.stock_places.find((p) => p.is_default) ?? c?.stock_places[0]
    form.reship_stock_place_id = defaultPlace ? String(defaultPlace.id) : ''
    form.reship_shipping_method = c?.default_shipping_method || ''
    form.reship_recipient_name = c?.default_recipient_name || ''
    form.reship_recipient_phone = c?.default_recipient_phone || ''
    form.reship_address = c?.default_address || ''
    form.return_stock_place_id = defaultPlace ? String(defaultPlace.id) : ''
    form.return_tracking_number = ''
    form.remark = ''
    reshipItems.value = []
    returnItems.value = []
  }
  selectedOrderItemToAdd.value = c?.order_items[0]?.id ? String(c.order_items[0].id) : ''
  selectedReturnOrderItem.value = c?.order_items[0]?.id ? String(c.order_items[0].id) : ''
  addOrderQty.value = 1
  addCatalogQty.value = 1
  addReturnQty.value = 1
}

watch(visible, (open) => {
  if (open) {
    void loadContext()
    void searchCatalogSkus('')
  }
})

async function searchCatalogSkus(q: string): Promise<void> {
  if (!props.tenantId) return
  catalogSearchLoading.value = true
  try {
    catalogSkuOptions.value = await afterSalesApi.searchCatalogSkus(props.tenantId, q, 30)
  } catch {
    catalogSkuOptions.value = []
  } finally {
    catalogSearchLoading.value = false
  }
}

function addOrderItemTo(targetList: DraftItemRow[], orderItemIdStr: string, qty: number): void {
  const oi = ctx.value?.order_items.find((x) => String(x.id) === String(orderItemIdStr))
  if (!oi) {
    ElMessage.warning('请先选择订单内的产品')
    return
  }
  const existing = targetList.find(
    (r) => r.source_type === 'order_item' && String(r.order_item_id) === String(oi.id),
  )
  if (existing) {
    existing.quantity += Math.max(1, qty)
    return
  }
  targetList.push({
    key: `oi-${oi.id}-${Date.now()}`,
    source_type: 'order_item',
    order_item_id: oi.id,
    sku_id: oi.sku_id,
    sku_code: String(oi.sku_code || oi.seller_sku || oi.external_sku_id || ''),
    item_name: String(oi.item_name || oi.product_name || ''),
    sku_name: String(oi.sku_name || ''),
    image_url: String(oi.sku_image || ''),
    quantity: Math.max(1, qty),
  })
}

function addCatalogSkuToReship(): void {
  const sku = catalogSkuOptions.value.find(
    (s) => String(s.sku_id) === String(selectedCatalogSkuToAdd.value),
  )
  if (!sku) {
    ElMessage.warning('请先搜索并选择系统商品 SKU')
    return
  }
  const existing = reshipItems.value.find(
    (r) => r.source_type === 'catalog_sku' && String(r.sku_id) === String(sku.sku_id),
  )
  if (existing) {
    existing.quantity += Math.max(1, addCatalogQty.value)
    return
  }
  reshipItems.value.push({
    key: `sku-${sku.sku_id}-${Date.now()}`,
    source_type: 'catalog_sku',
    sku_id: sku.sku_id,
    sku_code: sku.sku_code,
    item_name: sku.product_name,
    sku_name: sku.sku_name,
    image_url: sku.image_url,
    quantity: Math.max(1, addCatalogQty.value),
  })
  selectedCatalogSkuToAdd.value = ''
}

async function submit(): Promise<void> {
  if (!form.include_refund && !form.include_reship && !form.include_return) {
    ElMessage.warning('请至少选择退款、补发或退货中的一项')
    return
  }
  if (form.include_refund) {
    if (!form.refund_amount || form.refund_amount <= 0) {
      ElMessage.warning('请填写大于 0 的退款金额')
      return
    }
    if (form.refund_amount > maxRefundable.value) {
      ElMessage.warning(`退款金额不能超过可退上限 ${maxRefundable.value}`)
      return
    }
  }
  if (form.include_reship) {
    if (!reshipItems.value.length) {
      ElMessage.warning('请选择至少一件补发商品')
      return
    }
    if (!form.reship_follow_order && (!form.reship_stock_place_id || !form.reship_shipping_method.trim())) {
      ElMessage.warning('自定义补发时请选择发货仓库并填写邮寄方式')
      return
    }
  }
  if (form.include_return && !form.return_stock_place_id) {
    ElMessage.warning('选择退货时必须选择退货仓库')
    return
  }

  const payload: AfterSalesTicketUpsertPayload = {
    include_refund: form.include_refund,
    include_reship: form.include_reship,
    include_return: form.include_return,
    refund_amount: form.include_refund ? form.refund_amount : 0,
    refund_reason: form.include_refund ? form.refund_reason.trim() : '',
    reship_follow_order: form.reship_follow_order,
    reship_stock_place_id: form.include_reship && !form.reship_follow_order && form.reship_stock_place_id
      ? String(form.reship_stock_place_id)
      : null,
    reship_shipping_method: form.include_reship ? form.reship_shipping_method.trim() : '',
    reship_recipient_name: form.include_reship ? form.reship_recipient_name.trim() : '',
    reship_recipient_phone: form.include_reship ? form.reship_recipient_phone.trim() : '',
    reship_address: form.include_reship ? form.reship_address.trim() : '',
    reship_items: form.include_reship
      ? reshipItems.value.map((r) => ({
          source_type: r.source_type,
          order_item_id: r.order_item_id,
          sku_id: r.sku_id,
          quantity: r.quantity,
        }))
      : [],
    return_stock_place_id:
      form.include_return && form.return_stock_place_id ? String(form.return_stock_place_id) : null,
    return_tracking_number: form.include_return ? form.return_tracking_number.trim() : '',
    return_items: form.include_return
      ? returnItems.value.map((r) => ({
          source_type: r.source_type,
          order_item_id: r.order_item_id,
          sku_id: r.sku_id,
          quantity: r.quantity,
        }))
      : [],
    remark: form.remark.trim(),
  }

  submitting.value = true
  try {
    const saved = props.editingTicket
      ? await afterSalesApi.resubmitTicket(props.tenantId, props.editingTicket.id, payload)
      : await afterSalesApi.createOrderTicket(props.tenantId, props.orderId, payload)
    ElMessage.success(props.editingTicket ? '售后工单已修改并重新提交审批' : '售后处理单已提交，等待审批')
    visible.value = false
    emit('saved', saved)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="editingTicket ? `修改重提售后单 ${editingTicket.ticket_no}` : '新建售后处理'"
    width="min(860px, 95vw)"
    top="5vh"
    destroy-on-close
    :close-on-click-modal="false"
  >
    <div v-loading="contextLoading" class="after-sales-form">
      <div v-if="ctx" class="order-quota-banner">
        <div>
          <span class="quota-label">订单号：</span>
          <strong class="mono">{{ ctx.external_order_no }}</strong>
          <span class="text-muted" style="margin-left: 10px">{{ ctx.store_name }}</span>
        </div>
        <div class="quota-nums num">
          <span>实付总额 <strong>{{ formatMoney(ctx.order_paid_amount, ctx.currency) }}</strong></span>
          <span>已占退款 <strong>{{ formatMoney(ctx.allocated_refund_amount, ctx.currency) }}</strong></span>
          <span>本次可退上限 <strong style="color: var(--erp-primary)">{{ formatMoney(maxRefundable, ctx.currency) }}</strong></span>
        </div>
      </div>

      <el-alert
        v-if="editingTicket?.review_note"
        type="warning"
        :closable="false"
        show-icon
        style="margin-bottom: 14px"
        :title="`退回修改意见：${editingTicket.review_note}`"
      />

      <!-- 售后类型多选 -->
      <div class="type-switch-row">
        <el-checkbox v-model="form.include_refund" border>退款</el-checkbox>
        <el-checkbox v-model="form.include_reship" border>补发</el-checkbox>
        <el-checkbox v-model="form.include_return" border>退货</el-checkbox>
      </div>

      <!-- 1. 退款区块 -->
      <div v-if="form.include_refund" class="form-section-box">
        <div class="section-box-title">退款设置（不可超过买家实付及剩余可退余额）</div>
        <el-form label-width="110px" size="default">
          <el-form-item label="退款金额" required>
            <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
              <el-input-number
                v-model="form.refund_amount"
                :min="0"
                :max="maxRefundable"
                :precision="2"
                :step="1"
                style="width: 190px"
              />
              <span v-if="ctx?.currency" class="text-muted">{{ ctx.currency }}</span>
              <el-button
                v-if="maxRefundable > 0"
                link
                type="primary"
                @click="form.refund_amount = maxRefundable"
              >
                填入最大可退 {{ maxRefundable.toFixed(2) }}
              </el-button>
            </div>
          </el-form-item>
          <el-form-item label="退款原因">
            <el-input v-model="form.refund_reason" placeholder="如：商品破损、部分缺件、买家协商退款" maxlength="255" />
          </el-form-item>
        </el-form>
      </div>

      <!-- 2. 补发区块 -->
      <div v-if="form.include_reship" class="form-section-box">
        <div class="section-box-title">补发设置（可选原订单产品或系统商品库任意数量）</div>
        <el-form label-width="110px" size="default">
          <el-form-item label="处理方式">
            <el-radio-group v-model="form.reship_follow_order">
              <el-radio-button :value="true">沿用原订单处理（{{ ctx?.default_shipping_method || '默认仓库/物流' }}）</el-radio-button>
              <el-radio-button :value="false">自定义邮寄方式与仓库</el-radio-button>
            </el-radio-group>
          </el-form-item>

          <template v-if="!form.reship_follow_order">
            <div class="two-col-form">
              <el-form-item label="发货仓库" required>
                <el-select v-model="form.reship_stock_place_id" placeholder="选择补发仓库" style="width: 100%">
                  <el-option
                    v-for="place in ctx?.stock_places ?? []"
                    :key="place.id"
                    :label="place.is_default ? `${place.name} (默认)` : place.name"
                    :value="String(place.id)"
                  />
                </el-select>
              </el-form-item>
              <el-form-item label="邮寄方式" required>
                <el-input v-model="form.reship_shipping_method" placeholder="如：Royal Mail / DPD / DHL" maxlength="128" />
              </el-form-item>
            </div>
          </template>

          <div class="two-col-form">
            <el-form-item label="收件人">
              <el-input v-model="form.reship_recipient_name" placeholder="收件人姓名" maxlength="128" />
            </el-form-item>
            <el-form-item label="联系电话">
              <el-input v-model="form.reship_recipient_phone" placeholder="收件人电话" maxlength="64" />
            </el-form-item>
          </div>
          <el-form-item label="收货地址">
            <el-input v-model="form.reship_address" placeholder="补发收货完整地址" maxlength="512" />
          </el-form-item>

          <el-form-item label="从订单选品">
            <div class="picker-row">
              <el-select v-model="selectedOrderItemToAdd" placeholder="选择本订单中的产品" style="flex: 1; min-width: 220px">
                <el-option
                  v-for="oi in ctx?.order_items ?? []"
                  :key="oi.id"
                  :label="`${textOrDash(oi.item_name || oi.product_name)} (${oi.sku_code || oi.seller_sku || oi.external_sku_id})`"
                  :value="String(oi.id)"
                />
              </el-select>
              <el-input-number v-model="addOrderQty" :min="1" :max="9999" style="width: 110px" />
              <el-button type="primary" plain :icon="Plus" @click="addOrderItemTo(reshipItems, selectedOrderItemToAdd, addOrderQty)">
                添加
              </el-button>
            </div>
          </el-form-item>

          <el-form-item label="从商品库选">
            <div class="picker-row">
              <el-select
                v-model="selectedCatalogSkuToAdd"
                filterable
                remote
                clearable
                :remote-method="searchCatalogSkus"
                :loading="catalogSearchLoading"
                placeholder="输入 SKU 编码或商品名搜索系统商品库"
                style="flex: 1; min-width: 220px"
              >
                <el-option
                  v-for="sku in catalogSkuOptions"
                  :key="sku.sku_id"
                  :label="`${sku.sku_code} · ${sku.product_name} (${sku.sku_name})`"
                  :value="String(sku.sku_id)"
                />
              </el-select>
              <el-input-number v-model="addCatalogQty" :min="1" :max="9999" style="width: 110px" />
              <el-button type="primary" plain :icon="Plus" @click="addCatalogSkuToReship">
                添加
              </el-button>
            </div>
          </el-form-item>
        </el-form>

        <el-table :data="reshipItems" border size="small" empty-text="暂未添加补发商品">
          <el-table-column label="补发商品" min-width="220">
            <template #default="{ row }">
              <div style="font-weight: 500">{{ textOrDash(row.item_name) }}</div>
              <div class="text-muted mono" style="font-size: 12px">{{ textOrDash(row.sku_code) }} {{ row.sku_name ? `· ${row.sku_name}` : '' }}</div>
            </template>
          </el-table-column>
          <el-table-column label="来源" width="110">
            <template #default="{ row }">
              <el-tag size="small" :type="row.source_type === 'order_item' ? 'info' : 'success'" effect="plain">
                {{ row.source_type === 'order_item' ? '本订单商品' : '系统商品库' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="补发数量" width="140">
            <template #default="{ row }">
              <el-input-number v-model="row.quantity" :min="1" :max="99999" size="small" style="width: 110px" />
            </template>
          </el-table-column>
          <el-table-column label="操作" width="70" align="center">
            <template #default="{ $index }">
              <el-button text type="danger" :icon="Delete" @click="reshipItems.splice($index, 1)" />
            </template>
          </el-table-column>
        </el-table>
      </div>

      <!-- 3. 退货区块 -->
      <div v-if="form.include_return" class="form-section-box">
        <div class="section-box-title">退货设置（必须指定退货入库仓库）</div>
        <el-form label-width="110px" size="default">
          <div class="two-col-form">
            <el-form-item label="退货仓库" required>
              <el-select v-model="form.return_stock_place_id" placeholder="选择退货入库仓库" style="width: 100%">
                <el-option
                  v-for="place in ctx?.stock_places ?? []"
                  :key="place.id"
                  :label="place.is_default ? `${place.name} (默认)` : place.name"
                  :value="String(place.id)"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="退货运单号">
              <el-input v-model="form.return_tracking_number" placeholder="可选：买家寄回快递单号" maxlength="128" />
            </el-form-item>
          </div>
          <el-form-item label="退货商品">
            <div class="picker-row">
              <el-select v-model="selectedReturnOrderItem" placeholder="选择需要退回的订单商品（可选）" style="flex: 1; min-width: 220px">
                <el-option
                  v-for="oi in ctx?.order_items ?? []"
                  :key="oi.id"
                  :label="`${textOrDash(oi.item_name || oi.product_name)} (${oi.sku_code || oi.seller_sku || oi.external_sku_id})`"
                  :value="String(oi.id)"
                />
              </el-select>
              <el-input-number v-model="addReturnQty" :min="1" :max="9999" style="width: 110px" />
              <el-button type="primary" plain :icon="Plus" @click="addOrderItemTo(returnItems, selectedReturnOrderItem, addReturnQty)">
                添加
              </el-button>
            </div>
          </el-form-item>
        </el-form>

        <el-table v-if="returnItems.length" :data="returnItems" border size="small">
          <el-table-column label="退货商品" min-width="220">
            <template #default="{ row }">
              <div>{{ textOrDash(row.item_name) }}</div>
              <div class="text-muted mono" style="font-size: 12px">{{ textOrDash(row.sku_code) }}</div>
            </template>
          </el-table-column>
          <el-table-column label="退货数量" width="140">
            <template #default="{ row }">
              <el-input-number v-model="row.quantity" :min="1" :max="99999" size="small" style="width: 110px" />
            </template>
          </el-table-column>
          <el-table-column label="操作" width="70" align="center">
            <template #default="{ $index }">
              <el-button text type="danger" :icon="Delete" @click="returnItems.splice($index, 1)" />
            </template>
          </el-table-column>
        </el-table>
      </div>

      <!-- 备注 -->
      <div class="form-section-box" style="margin-bottom: 0">
        <div class="section-box-title">售后备注</div>
        <el-input
          v-model="form.remark"
          type="textarea"
          :rows="2"
          maxlength="1000"
          show-word-limit
          placeholder="填写沟通情况、凭据链接、财务/仓配注意事项等"
        />
      </div>
    </div>

    <template #footer>
      <el-button :disabled="submitting" @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="submitting" @click="submit">
        {{ editingTicket ? '保存并重新提交审批' : '提交审批' }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.after-sales-form {
  max-height: 68vh;
  overflow-y: auto;
  padding-right: 4px;
}

.order-quota-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  background: var(--erp-surface-subtle);
  border: 1px solid var(--erp-border);
  border-radius: 8px;
  margin-bottom: 14px;
  font-size: 13px;
}

.quota-label {
  color: var(--erp-text-muted);
}

.quota-nums {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  font-size: 13px;
}

.type-switch-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}

.form-section-box {
  padding: 14px 16px;
  border: 1px solid var(--erp-border);
  border-radius: 8px;
  margin-bottom: 14px;
  background: #ffffff;
}

.section-box-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--erp-text);
  margin-bottom: 12px;
}

.two-col-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

@media (max-width: 700px) {
  .two-col-form {
    grid-template-columns: 1fr;
  }
}

.picker-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}
</style>
