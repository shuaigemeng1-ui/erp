<script setup lang="ts">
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
  const memory = node.memory_total_mb ? `${Math.round(node.memory_total_mb / 1024)}G` : '-'
  const disk = node.disk_total_gb ? `${node.disk_total_gb}G` : '-'
  return `${node.cpu_cores || 0}C / ${memory} / ${disk}`
}

function nodeMetricText(node: OpsServerNode): string {
  const metric = node.latest_metric
  if (!metric) return '-'
  const cpu = Number.isFinite(Number(metric.cpu_percent)) ? `${Number(metric.cpu_percent).toFixed(1)}%` : '-'
  const mem = Number.isFinite(Number(metric.memory_percent)) ? `${Number(metric.memory_percent).toFixed(1)}%` : '-'
  return `CPU ${cpu} / 内存 ${mem}`
}
</script>

<template>
  <div class="section-head">
    <span>
      服务器节点
      <span class="text-muted">（{{ nodes.length }} 个）</span>
    </span>
    <el-button type="primary" size="small" :loading="enrollmentLoading" @click="emit('generate-enrollment')">
      生成接入令牌
    </el-button>
  </div>

  <el-table :data="nodes" border size="small" row-key="id" max-height="360">
    <el-table-column label="节点" min-width="210">
      <template #default="{ row }">
        <div class="node-name">{{ textOrDash(row.hostname) }}</div>
        <div class="node-sub mono" :title="row.node_uuid">{{ row.node_uuid }}</div>
        <div class="node-id"><IdCopy :id="row.id" /></div>
      </template>
    </el-table-column>
    <el-table-column label="所属实例" width="170">
      <template #default="{ row }">
        <div>{{ textOrDash(instanceName) }}</div>
        <IdCopy :id="row.instance_id" />
      </template>
    </el-table-column>
    <el-table-column label="状态" width="90">
      <template #default="{ row }">
        <el-tag :type="nodeTagType(row.status)" size="small" disable-transitions>
          {{ nodeStatusText(row.status) }}
        </el-tag>
      </template>
    </el-table-column>
    <el-table-column label="配置" width="150">
      <template #default="{ row }">{{ nodeSpecText(row as OpsServerNode) }}</template>
    </el-table-column>
    <el-table-column label="网络" min-width="180">
      <template #default="{ row }">
        <div>{{ row.internal_ips?.length ? row.internal_ips.join(', ') : '-' }}</div>
        <div v-if="row.observed_public_ip || row.configured_public_ip" class="text-muted">
          公网 {{ row.observed_public_ip || row.configured_public_ip }}
        </div>
      </template>
    </el-table-column>
    <el-table-column label="运行版本" width="205">
      <template #default="{ row }">
        <div>Agent {{ textOrDash(row.agent_version) }}</div>
        <div class="text-muted">
          Executor {{ textOrDash(row.executor_version) }} · 协议 {{ row.protocol_version ?? '-' }}
        </div>
        <div class="text-muted">应用 {{ textOrDash(row.actual_version || row.app_version) }}</div>
        <div class="text-muted">DB {{ textOrDash(row.db_version) }}</div>
      </template>
    </el-table-column>
    <el-table-column label="最近指标" min-width="150">
      <template #default="{ row }">{{ nodeMetricText(row as OpsServerNode) }}</template>
    </el-table-column>
    <el-table-column label="最后心跳" width="170">
      <template #default="{ row }">{{ formatDateTime(row.last_seen_at) }}</template>
    </el-table-column>
    <el-table-column label="操作" width="240" fixed="right">
      <template #default="{ row }">
        <el-button
          text
          type="primary"
          size="small"
          :loading="probingNodeId === row.id"
          @click.stop="emit('probe', row as OpsServerNode)"
        >
          立即探测
        </el-button>
        <el-button text type="primary" size="small" @click.stop="emit('load-metrics', row as OpsServerNode)">
          查看指标
        </el-button>
        <el-button text type="primary" size="small" @click.stop="emit('open-ssh', row as OpsServerNode)">
          SSH
        </el-button>
      </template>
    </el-table-column>
    <template #empty>
      <el-empty description="暂无节点，生成接入令牌后按命令安装 Agent" :image-size="60" />
    </template>
  </el-table>
</template>

<style scoped>
.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 16px 0 8px;
  font-weight: 600;
}

.section-head .text-muted {
  font-weight: 400;
}

.node-name {
  font-weight: 600;
}

.node-sub {
  overflow: hidden;
  color: var(--el-text-color-secondary);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.node-id {
  margin-top: 2px;
}
</style>
