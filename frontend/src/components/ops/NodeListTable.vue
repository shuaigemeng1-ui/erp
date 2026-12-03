<script setup lang="ts">
import { Connection, DataLine, Key, Monitor } from '@element-plus/icons-vue'
import IdCopy from '@/components/IdCopy.vue'
import type { TagType } from '@/composables/useMonitoringOverview'
import type { OpsServerNode } from '@/types/ops'
import { formatDateTime, textOrDash } from '@/utils/format'

defineProps<{
  nodes: OpsServerNode[]
  instanceName: string
  probingNodeId: string
  enrollmentLoading: boolean
}>()

const emit = defineEmits<{
  'generate-enrollment': []
  probe: [node: OpsServerNode]
  'load-metrics': [node: OpsServerNode]
  'open-ssh': [node: OpsServerNode]
}>()

function nodeTagType(status?: string | null): TagType {
  if (status === 'online') return 'success'
  if (status === 'offline') return 'danger'
  if (status === 'pending') return 'info'
  return 'warning'
}

function nodeStatusText(status?: string | null): string {
  if (status === 'online') return '在线'
  if (status === 'offline') return '离线'
  if (status === 'pending') return '待接入'
  if (status === 'unknown') return '未知'
  return textOrDash(status)
}

function nodeSpecText(node: OpsServerNode): string {
  const memory = node.memory_total_mb ? `${Math.round(node.memory_total_mb / 1024)} GB` : '-'
  const disk = node.disk_total_gb ? `${node.disk_total_gb} GB` : '-'
  return `${node.cpu_cores || 0} 核 / ${memory} 内存 / ${disk} 磁盘`
}

function nodeMetricText(node: OpsServerNode): string {
  const metric = node.latest_metric
  if (!metric) return '暂无实时样本'
  const cpu = Number.isFinite(Number(metric.cpu_percent))
    ? `${Number(metric.cpu_percent).toFixed(1)}%`
    : '-'
  const mem = Number.isFinite(Number(metric.memory_percent))
    ? `${Number(metric.memory_percent).toFixed(1)}%`
    : '-'
  return `CPU ${cpu} · 内存 ${mem}`
}
</script>

<template>
  <div class="nodes-toolbar">
    <div>
      <span class="section-heading">服务器节点</span>
      <span class="text-sub" style="margin-left: 8px">所属实例：{{ textOrDash(instanceName) }}（{{ nodes.length }} 个）</span>
    </div>
    <el-button
      type="primary"
      size="small"
      :icon="Key"
      :loading="enrollmentLoading"
      @click="emit('generate-enrollment')"
    >
      生成接入令牌
    </el-button>
  </div>

  <div v-if="nodes.length" class="node-cards">
    <div v-for="node in nodes" :key="node.id" class="node-card">
      <div class="node-card-head">
        <div class="node-card-identity">
          <div class="node-card-title-row">
            <span class="cell-title">{{ textOrDash(node.hostname) }}</span>
            <el-tag :type="nodeTagType(node.status)" size="small" disable-transitions>
              {{ nodeStatusText(node.status) }}
            </el-tag>
            <IdCopy :id="node.id" />
          </div>
          <div class="text-sub mono">{{ node.node_uuid }}</div>
        </div>

        <div class="node-card-actions">
          <el-button
            size="small"
            plain
            :icon="Monitor"
            @click.stop="emit('open-ssh', node)"
          >
            SSH 终端
          </el-button>
          <el-button
            size="small"
            plain
            :icon="Connection"
            :loading="probingNodeId === node.id"
            @click.stop="emit('probe', node)"
          >
            公网探测
          </el-button>
          <el-button
            size="small"
            type="primary"
            plain
            :icon="DataLine"
            @click.stop="emit('load-metrics', node)"
          >
            查看趋势
          </el-button>
        </div>
      </div>

      <div class="node-meta-grid">
        <div class="node-meta-item">
          <span class="node-meta-label">硬件配置</span>
          <span class="node-meta-value">{{ nodeSpecText(node) }}</span>
        </div>
        <div class="node-meta-item">
          <span class="node-meta-label">网络地址</span>
          <span class="node-meta-value mono">
            公网 {{ node.observed_public_ip || node.configured_public_ip || '-' }}
            <template v-if="node.internal_ips?.length">
              · 内网 {{ node.internal_ips[0] }}
            </template>
          </span>
        </div>
        <div class="node-meta-item">
          <span class="node-meta-label">实时负载</span>
          <span class="node-meta-value num">{{ nodeMetricText(node) }}</span>
        </div>
        <div class="node-meta-item">
          <span class="node-meta-label">最近心跳</span>
          <span class="node-meta-value">{{ formatDateTime(node.last_seen_at) }}</span>
        </div>
        <div class="node-meta-item node-meta-wide">
          <span class="node-meta-label">运行版本</span>
          <span class="node-meta-value mono">
            Agent {{ textOrDash(node.agent_version) }} · Executor {{ textOrDash(node.executor_version) }}
            · 应用 {{ textOrDash(node.actual_version || node.app_version) }}
            · DB {{ textOrDash(node.db_version) }}
          </span>
        </div>
      </div>
    </div>
  </div>

  <el-empty v-else description="暂无服务器节点，点击右上角「生成接入令牌」按提示接入服务器" :image-size="64" />
</template>

<style scoped>
.nodes-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 12px;
}

.node-cards {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.node-card {
  padding: 14px 16px;
  border-radius: 10px;
  border: 1px solid var(--app-border);
  background-color: var(--app-surface-subtle);
}

.node-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.node-card-identity {
  min-width: 0;
}

.node-card-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 2px;
}

.node-card-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.node-meta-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 16px;
}

@media (max-width: 680px) {
  .node-meta-grid {
    grid-template-columns: 1fr;
  }
}

.node-meta-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.node-meta-wide {
  grid-column: 1 / -1;
}

.node-meta-label {
  font-size: 11.5px;
  color: var(--app-muted);
}

.node-meta-value {
  font-size: 13px;
  color: var(--app-text);
  word-break: break-word;
}
</style>
