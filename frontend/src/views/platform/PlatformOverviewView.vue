<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  ArrowRight,
  Bell,
  CircleCheck,
  Monitor,
  OfficeBuilding,
  Refresh,
  SetUp,
  Tickets,
} from '@element-plus/icons-vue'
import { opsApi } from '@/api/ops'
import { platformApi } from '@/api/platform'
import {
  componentStatusText,
  componentStatusType,
  overallText,
  overallType,
  useMonitoringOverview,
} from '@/composables/useMonitoringOverview'
import PageHeader from '@/components/common/PageHeader.vue'
import StatCard from '@/components/common/StatCard.vue'
import {
  actualVersionFor,
  alertSeverityText,
  alertSeverityType,
  deploymentModeText,
  deploymentModeType,
  instanceStatusText,
  instanceTagType,
} from '@/components/ops/opsFormatters'
import { formatDateTime, textOrDash } from '@/utils/format'
import type { OpsAlert, OpsInstance, OpsWebhookMetrics } from '@/types/ops'

const router = useRouter()

const loading = ref(false)
const tenantTotal = ref<number | null>(null)
const activeTenantCount = ref<number | null>(null)
const instances = ref<OpsInstance[]>([])
const openAlerts = ref<OpsAlert[]>([])
const openAlertTotal = ref(0)
const webhookMetrics = ref<OpsWebhookMetrics | null>(null)

const {
  monitoringComponents,
  monitoringOverall,
  showMonitoring,
  loadMonitoring,
} = useMonitoringOverview()

const onlineNodeCount = computed(() =>
  instances.value.reduce((sum, item) => sum + Number(item.online_node_count ?? 0), 0),
)
const totalNodeCount = computed(() =>
  instances.value.reduce((sum, item) => sum + Number(item.node_count ?? 0), 0),
)

const instanceKpiValue = computed(() =>
  instances.value.length ? `${instances.value.length}` : '0',
)
const instanceKpiHint = computed(() =>
  totalNodeCount.value
    ? `节点在线 ${onlineNodeCount.value} / ${totalNodeCount.value}`
    : '暂无已接入服务器节点',
)

const tenantKpiValue = computed(() => (tenantTotal.value !== null ? String(tenantTotal.value) : '-'))
const tenantKpiHint = computed(() =>
  activeTenantCount.value !== null ? `当前启用中 ${activeTenantCount.value} 家` : '平台全部客户空间',
)

const webhookKpiValue = computed(() => {
  const rate = webhookMetrics.value?.gateway?.success_rate
  if (rate === null || rate === undefined) {
    const delivered = webhookMetrics.value?.gateway?.delivered
    return delivered !== null && delivered !== undefined ? String(delivered) : '-'
  }
  return `${(Number(rate) * 100).toFixed(1)}%`
})
const webhookKpiHint = computed(() => {
  const gw = webhookMetrics.value?.gateway
  if (!gw || !gw.available) return '点击查看网关与同步明细'
  return `累计已投递 ${gw.delivered ?? 0} 条 · 待处理 ${gw.pending ?? 0}`
})

async function loadAll(): Promise<void> {
  loading.value = true
  try {
    const [tenantsRes, activeRes, instancesRes, alertsRes, webhookRes] = await Promise.allSettled([
      platformApi.tenants({ page: 1, page_size: 1 }),
      platformApi.tenants({ page: 1, page_size: 1, status: 'active' }),
      opsApi.instances({ page: 1, page_size: 50 }),
      opsApi.alerts({ page: 1, page_size: 6, status: 'open' }),
      opsApi.webhookMetrics({ window_seconds: 86400 }, true),
      loadMonitoring(),
    ])
    if (tenantsRes.status === 'fulfilled') tenantTotal.value = tenantsRes.value.total
    if (activeRes.status === 'fulfilled') activeTenantCount.value = activeRes.value.total
    if (instancesRes.status === 'fulfilled') instances.value = instancesRes.value.items
    if (alertsRes.status === 'fulfilled') {
      openAlerts.value = alertsRes.value.items
      openAlertTotal.value = alertsRes.value.total
    }
    if (webhookRes.status === 'fulfilled') webhookMetrics.value = webhookRes.value
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadAll()
})
</script>

<template>
  <div>
    <PageHeader
      title="控制台总览"
      subtitle="全局掌握租户规模、服务器在线率、核心服务健康与未处理告警。"
    >
      <template #actions>
        <el-button :icon="Refresh" :loading="loading" @click="loadAll">刷新总览</el-button>
        <el-button type="primary" @click="router.push('/platform/tenants')">管理租户</el-button>
      </template>
    </PageHeader>

    <div class="stat-grid">
      <StatCard
        label="租户总数"
        :value="tenantKpiValue"
        :hint="tenantKpiHint"
        tone="primary"
        clickable
        @click="router.push('/platform/tenants')"
      />
      <StatCard
        label="运行实例"
        :value="instanceKpiValue"
        :hint="instanceKpiHint"
        tone="default"
        clickable
        @click="router.push('/platform/instances')"
      />
      <StatCard
        label="未恢复告警"
        :value="openAlertTotal"
        :hint="openAlertTotal > 0 ? '点击前往告警中心处理' : '所有服务器与服务运行正常'"
        :tone="openAlertTotal > 0 ? 'danger' : 'success'"
        clickable
        @click="router.push('/platform/instances?tab=alerts')"
      />
      <StatCard
        label="Webhook 投递成功率"
        :value="webhookKpiValue"
        :hint="webhookKpiHint"
        :tone="webhookMetrics?.gateway?.dead ? 'warning' : 'success'"
        clickable
        @click="router.push('/platform/monitoring?tab=webhook')"
      />
    </div>

    <div class="overview-grid">
      <div class="overview-main">
        <el-card shadow="never" class="page-card">
          <div class="table-toolbar">
            <span class="section-heading">实例运行状态</span>
            <el-button text type="primary" @click="router.push('/platform/instances')">
              全部实例与节点
              <el-icon style="margin-left: 4px"><ArrowRight /></el-icon>
            </el-button>
          </div>

          <el-table v-loading="loading" :data="instances.slice(0, 8)" size="small" row-key="id">
            <el-table-column label="实例 / 域名" min-width="200">
              <template #default="{ row }">
                <div class="cell-title">{{ row.name }}</div>
                <div class="text-sub mono">{{ textOrDash(row.domain) }}</div>
              </template>
            </el-table-column>
            <el-table-column label="租户" min-width="120" show-overflow-tooltip>
              <template #default="{ row }">{{ textOrDash(row.tenant_name) }}</template>
            </el-table-column>
            <el-table-column label="部署与状态" width="160">
              <template #default="{ row }">
                <div class="tag-pair">
                  <el-tag :type="instanceTagType(row.status)" size="small" disable-transitions>
                    {{ instanceStatusText(row.status) }}
                  </el-tag>
                  <el-tag
                    v-if="row.deployment_mode"
                    :type="deploymentModeType(row.deployment_mode)"
                    size="small"
                    effect="plain"
                    disable-transitions
                  >
                    {{ deploymentModeText(row.deployment_mode) }}
                  </el-tag>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="运行版本" width="110">
              <template #default="{ row }">
                <span class="mono">{{ actualVersionFor(row as OpsInstance) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="节点 / 告警" width="130">
              <template #default="{ row }">
                <span class="num">在线 {{ row.online_node_count }}/{{ row.node_count }}</span>
                <el-tag
                  v-if="row.open_alert_count"
                  type="danger"
                  size="small"
                  style="margin-left: 6px"
                  disable-transitions
                >
                  {{ row.open_alert_count }} 告警
                </el-tag>
              </template>
            </el-table-column>
          </el-table>
        </el-card>

        <el-card v-if="showMonitoring" shadow="never" class="page-card">
          <div class="table-toolbar">
            <div class="overview-health-head">
              <span class="section-heading">核心组件健康</span>
              <el-tag :type="overallType(monitoringOverall)" size="small" disable-transitions>
                {{ overallText(monitoringOverall) }}
              </el-tag>
            </div>
            <el-button text type="primary" @click="router.push('/platform/monitoring')">
              监控与同步详情
              <el-icon style="margin-left: 4px"><ArrowRight /></el-icon>
            </el-button>
          </div>

          <div v-if="monitoringComponents.length" class="health-pill-grid">
            <div v-for="comp in monitoringComponents" :key="comp.key" class="health-pill">
              <div class="health-pill-top">
                <span class="health-pill-name">{{ comp.label }}</span>
                <el-tag :type="componentStatusType(comp.status)" size="small" disable-transitions>
                  {{ componentStatusText(comp.status) }}
                </el-tag>
              </div>
              <div class="text-sub" style="margin-top: 4px">
                {{
                  comp.latency_ms !== null && comp.latency_ms !== undefined
                    ? `${Math.round(comp.latency_ms)} ms`
                    : comp.message || '正常'
                }}
              </div>
            </div>
          </div>
          <el-empty v-else description="暂无监控分项数据" :image-size="56" />
        </el-card>
      </div>

      <div class="overview-side">
        <el-card shadow="never" class="page-card">
          <div class="table-toolbar">
            <span class="section-heading">待处理告警</span>
            <el-button text type="primary" @click="router.push('/platform/instances?tab=alerts')">
              全部告警
            </el-button>
          </div>

          <div v-if="openAlerts.length" class="alert-feed">
            <div v-for="alert in openAlerts" :key="alert.id" class="alert-feed-item">
              <div class="alert-feed-top">
                <el-tag :type="alertSeverityType(alert.severity)" size="small" disable-transitions>
                  {{ alertSeverityText(alert.severity) }}
                </el-tag>
                <span class="text-sub">{{ formatDateTime(alert.last_seen_at || alert.first_seen_at) }}</span>
              </div>
              <div class="alert-feed-msg">{{ alert.message }}</div>
              <div class="text-sub">{{ textOrDash(alert.hostname) }}</div>
            </div>
          </div>
          <div v-else class="all-clear-box">
            <el-icon class="all-clear-icon"><CircleCheck /></el-icon>
            <div class="cell-title">当前无未恢复告警</div>
            <div class="text-sub">所有节点、探针与同步队列运行平稳</div>
          </div>
        </el-card>

        <el-card shadow="never" class="page-card">
          <div class="table-toolbar" style="margin-bottom: 10px">
            <span class="section-heading">常用运维入口</span>
          </div>
          <div class="quick-links">
            <button type="button" class="quick-link-btn" @click="router.push('/platform/tenants')">
              <el-icon><OfficeBuilding /></el-icon>
              <span>新建 / 管理租户</span>
              <el-icon class="quick-link-arrow"><ArrowRight /></el-icon>
            </button>
            <button type="button" class="quick-link-btn" @click="router.push('/platform/instances')">
              <el-icon><Monitor /></el-icon>
              <span>服务器 SSH 与节点接入</span>
              <el-icon class="quick-link-arrow"><ArrowRight /></el-icon>
            </button>
            <button type="button" class="quick-link-btn" @click="router.push('/platform/operations')">
              <el-icon><Tickets /></el-icon>
              <span>版本发布与数据备份</span>
              <el-icon class="quick-link-arrow"><ArrowRight /></el-icon>
            </button>
            <button type="button" class="quick-link-btn" @click="router.push('/platform/system-config')">
              <el-icon><SetUp /></el-icon>
              <span>对象存储与渠道应用配置</span>
              <el-icon class="quick-link-arrow"><ArrowRight /></el-icon>
            </button>
            <button type="button" class="quick-link-btn" @click="router.push('/platform/instances?tab=alerts')">
              <el-icon><Bell /></el-icon>
              <span>告警处理中心</span>
              <el-icon class="quick-link-arrow"><ArrowRight /></el-icon>
            </button>
          </div>
        </el-card>
      </div>
    </div>
  </div>
</template>

<style scoped>
.overview-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.65fr) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

@media (max-width: 1080px) {
  .overview-grid {
    grid-template-columns: 1fr;
  }
}

.overview-main,
.overview-side {
  min-width: 0;
}

.tag-pair {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.overview-health-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.health-pill-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(175px, 1fr));
  gap: 10px;
}

.health-pill {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--app-border-soft);
  background-color: var(--app-surface-subtle);
}

.health-pill-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.health-pill-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--app-text);
}

.alert-feed {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.alert-feed-item {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--app-border-soft);
  background-color: var(--app-surface-subtle);
}

.alert-feed-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}

.alert-feed-msg {
  font-size: 13px;
  font-weight: 500;
  color: var(--app-text);
  margin-bottom: 2px;
}

.all-clear-box {
  padding: 24px 12px;
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.all-clear-icon {
  font-size: 30px;
  color: #16a34a;
}

.quick-links {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.quick-link-btn {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--app-border-soft);
  background-color: var(--app-surface-subtle);
  color: var(--app-text);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.quick-link-btn:hover {
  background-color: #ffffff;
  border-color: var(--app-primary);
  color: var(--app-primary);
}

.quick-link-arrow {
  margin-left: auto;
  color: var(--app-muted);
}
</style>
