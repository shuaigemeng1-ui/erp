<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import { afterSalesApi } from '@/api/afterSales'
import { useAsyncSection } from '@/composables/useAsyncSection'
import { useTenantStore } from '@/stores/tenant'
import CollapsibleSection from '@/components/common/CollapsibleSection.vue'
import AfterSalesDetailDrawer from './AfterSalesDetailDrawer.vue'
import { formatDateTime, formatMoney, textOrDash } from '@/utils/format'
import { afterSalesStatusTagType, afterSalesStatusText } from '@/utils/afterSales'
import type { AfterSalesTicket, EntityId } from '@/types'

const props = defineProps<{
  tenantId: EntityId
  orderId: EntityId
}>()

const expanded = defineModel<boolean>('expanded', { default: true })

const emit = defineEmits<{
  create: []
  editTicket: [ticket: AfterSalesTicket]
}>()

const tenant = useTenantStore()
const canCreate = computed(() => tenant.has('after_sales.create'))
const canApprove = computed(() => tenant.has('after_sales.approve'))

const {
  data: tickets,
  loading,
  error,
  load,
  reload,
} = useAsyncSection<AfterSalesTicket[]>(
  async () => {
    const res = await afterSalesApi.tickets(props.tenantId, {
      order_id: props.orderId,
      page: 1,
      page_size: 50,
    })
    return res.items
  },
  { initialData: [] },
)

watch(
  () => [props.tenantId, props.orderId],
  ([tid, oid]) => {
    if (tid && oid) void load()
  },
  { immediate: true },
)

const drawerVisible = ref(false)
const activeTicket = ref<AfterSalesTicket | null>(null)

function openDetail(row: AfterSalesTicket): void {
  activeTicket.value = row
  drawerVisible.value = true
}

async function handleApprove(row: AfterSalesTicket): Promise<void> {
  try {
    const res = await ElMessageBox.prompt('可填写审批通过备注（选填）', `审批通过 ${row.ticket_no}`, {
      confirmButtonText: '审批通过',
      cancelButtonText: '取消',
      inputPlaceholder: '审批意见',
    })
    await afterSalesApi.approveTicket(props.tenantId, row.id, res.value || '')
    ElMessage.success('已审批通过')
    drawerVisible.value = false
    await reload()
  } catch {
    // 取消或报错由统一拦截器处理
  }
}

async function handleReturn(row: AfterSalesTicket): Promise<void> {
  try {
    const res = await ElMessageBox.prompt('请填写退回修改原因（必填）', `退回修改 ${row.ticket_no}`, {
      confirmButtonText: '退回修改',
      cancelButtonText: '取消',
      inputValidator: (v) => (v && v.trim().length > 0 ? true : '请填写退回原因'),
    })
    await afterSalesApi.returnTicket(props.tenantId, row.id, res.value)
    ElMessage.success('已退回修改')
    drawerVisible.value = false
    await reload()
  } catch {
    // ignore
  }
}

async function handleDelete(row: AfterSalesTicket): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认删除售后单 ${row.ticket_no}？删除后释放已占用的可退额度。`, '删除审批单', {
      type: 'warning',
      confirmButtonText: '确认删除',
      cancelButtonText: '取消',
    })
    await afterSalesApi.deleteTicket(props.tenantId, row.id)
    ElMessage.success('已删除')
    drawerVisible.value = false
    await reload()
  } catch {
    // ignore
  }
}

defineExpose({ reload })
</script>

<template>
  <CollapsibleSection
    v-model="expanded"
    title="售后处理记录"
    subtitle="本订单下的退款、补发与退货审批单"
    :count="tickets.length"
    :loading="loading"
    :error="error"
    @refresh="reload()"
    @retry="reload()"
  >
    <template #actions>
      <el-button
        v-if="canCreate"
        type="primary"
        plain
        size="small"
        :icon="Plus"
        @click="emit('create')"
      >
        新建售后
      </el-button>
    </template>

    <el-table :data="tickets" border size="small" empty-text="暂无售后处理单">
      <el-table-column label="售后单号" width="155">
        <template #default="{ row }">
          <el-link type="primary" class="mono" @click="openDetail(row as AfterSalesTicket)">{{ row.ticket_no }}</el-link>
        </template>
      </el-table-column>
      <el-table-column label="处理类型与内容" min-width="230">
        <template #default="{ row }">
          <div style="display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 4px">
            <el-tag v-if="row.include_refund" size="small" type="danger" effect="plain">
              退款 {{ formatMoney(row.refund_amount, row.currency) }}
            </el-tag>
            <el-tag v-if="row.include_reship" size="small" type="primary" effect="plain">
              补发 {{ (row.reship_items || []).length }} 项
            </el-tag>
            <el-tag v-if="row.include_return" size="small" type="warning" effect="plain">
              退货→{{ row.return_stock_place_name || '-' }}
            </el-tag>
          </div>
          <div v-if="row.remark" class="text-muted" style="font-size: 12px">{{ row.remark }}</div>
        </template>
      </el-table-column>
      <el-table-column label="审批状态" width="105">
        <template #default="{ row }">
          <el-tag :type="afterSalesStatusTagType(row.status)" size="small" disable-transitions>
            {{ afterSalesStatusText(row.status) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="提交人 / 创建时间" width="165">
        <template #default="{ row }">
          <div>{{ textOrDash(row.submitted_by_name) }}</div>
          <div class="text-muted num" style="font-size: 11px">{{ formatDateTime(row.created_at) }}</div>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="210" fixed="right">
        <template #default="{ row }">
          <el-button text type="primary" size="small" @click="openDetail(row as AfterSalesTicket)">详情</el-button>
          <template v-if="canApprove && row.status === 'pending_approval'">
            <el-button text type="success" size="small" @click="handleApprove(row as AfterSalesTicket)">通过</el-button>
            <el-button text type="warning" size="small" @click="handleReturn(row as AfterSalesTicket)">退回</el-button>
          </template>
          <el-button
            v-if="canCreate && row.status === 'returned_for_revision'"
            text
            type="primary"
            size="small"
            @click="emit('editTicket', row as AfterSalesTicket)"
          >
            修改重提
          </el-button>
          <el-button
            v-if="canApprove"
            text
            type="danger"
            size="small"
            @click="handleDelete(row as AfterSalesTicket)"
          >
            删除
          </el-button>
        </template>
      </el-table-column>
    </el-table>
  </CollapsibleSection>

  <AfterSalesDetailDrawer
    v-model="drawerVisible"
    :ticket="activeTicket"
    :can-approve="canApprove"
    :can-create="canCreate"
    @approve="handleApprove"
    @return-revision="handleReturn"
    @edit="(t) => { drawerVisible = false; emit('editTicket', t) }"
    @delete="handleDelete"
  />
</template>
