<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Refresh, Search } from '@element-plus/icons-vue'
import { describeApiError, isApiError } from '@/api/http'
import { opsApi } from '@/api/ops'
import WebhookGatewaySummary from '@/components/ops/WebhookGatewaySummary.vue'
import WebhookTenantTable from '@/components/ops/WebhookTenantTable.vue'
import type {
  OpsWebhookGatewayMetrics,
  OpsWebhookMetrics,
  OpsWebhookRedisMetrics,
  OpsWebhookTenantMetrics,
  OpsWebhookTotals,
} from '@/types/ops'
import { stringOrUndefined } from '@/utils/format'

const loading = ref(false)
const error = ref('')
const permissionError = ref(false)
const data = ref<OpsWebhookMetrics | null>(null)
const windowSeconds = ref(3600)
const tenantInput = ref('')
const storeInput = ref('')

const windowOptions = [
  { label: '近 15 分钟', value: 900 },
  { label: '近 1 小时', value: 3600 },
  { label: '近 24 小时', value: 86400 },
]

const totals = computed<OpsWebhookTotals>(() => data.value?.totals ?? {})
const gateway = computed<OpsWebhookGatewayMetrics | null>(() => data.value?.gateway ?? null)
const redis = computed<OpsWebhookRedisMetrics | null>(() => data.value?.redis ?? null)
const tenants = computed<OpsWebhookTenantMetrics[]>(() => data.value?.tenants ?? [])
const notes = computed(() => data.value?.notes ?? [])

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  permissionError.value = false
  try {
    data.value = await opsApi.webhookMetrics({
      window_seconds: windowSeconds.value,
      tenant_id: stringOrUndefined(tenantInput.value),
      store_id: stringOrUndefined(storeInput.value),
    })
  } catch (cause) {
    data.value = null
    if (isApiError(cause) && (cause.status === 403 || cause.status === 401)) {
      permissionError.value = true
      error.value = '需要平台管理员权限才能查看 Webhook 指标'
    } else {
      error.value = describeApiError(cause)
    }
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <el-card shadow="never" class="page-card webhook-card">
    <div class="table-toolbar">
      <div class="section-title">
        TikTok Webhook
        <span class="text-muted">事件接收 → 订单待刷新 → 订单已写入</span>
      </div>
      <div class="toolbar-actions">
        <el-select v-model="windowSeconds" style="width: 130px" @change="load()">
          <el-option
            v-for="option in windowOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
        <el-input
          v-model="tenantInput"
          placeholder="租户 ID"
          clearable
          style="width: 110px"
          @keyup.enter="load()"
        />
        <el-input
          v-model="storeInput"
          placeholder="店铺 ID"
          clearable
          style="width: 110px"
          @keyup.enter="load()"
        />
        <el-button type="primary" :icon="Search" @click="load()">查询</el-button>
        <el-button :icon="Refresh" :loading="loading" @click="load()">刷新</el-button>
      </div>
    </div>

    <el-alert
      v-if="error"
      class="webhook-error"
      type="error"
      :title="error"
      :closable="false"
      show-icon
    >
      <el-button text type="primary" :loading="loading" @click="load()">重试</el-button>
    </el-alert>

    <div v-else v-loading="loading" class="webhook-body">
      <template v-if="tenants.length">
        <WebhookGatewaySummary :totals="totals" :gateway="gateway" :redis="redis" />
        <WebhookTenantTable :tenants="tenants" :notes="notes" />
      </template>
      <el-empty
        v-else-if="!loading"
        description="暂无 Webhook 指标（尚无租户实例或接口未返回数据）"
        :image-size="60"
      />
    </div>
  </el-card>
</template>

<style scoped>
.webhook-card {
  margin-bottom: 12px;
}

.webhook-card .section-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.webhook-error {
  margin-bottom: 8px;
}

.webhook-body {
  min-height: 80px;
}
</style>
