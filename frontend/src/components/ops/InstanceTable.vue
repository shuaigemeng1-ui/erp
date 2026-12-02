<script setup lang="ts">
import { ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { opsApi, type OpsRelease } from '@/api/ops'
import IdCopy from '@/components/IdCopy.vue'
import PaginationBar from '@/components/PaginationBar.vue'
import InstanceFormDialog from './InstanceFormDialog.vue'
import type { OpsInstance, OpsInstanceUpdatePayload } from '@/types/ops'
import { formatDateTime, textOrDash } from '@/utils/format'
import {
  actualVersionFor,
  centerOperationsBlockedReason,
  deploymentModeText,
  deploymentModeType,
  environmentText,
  instanceStatusText,
  instanceTagType,
  isFullCommit,
  isUpgradeInProgress,
  migrationStatusText,
  migrationStatusType,
  upgradeStatusText,
} from './opsFormatters'

export interface InstanceFilterQuery {
  q: string
  status: string
  deployment_mode: string
  migration_status: string
}

const props = defineProps<{
  rows: OpsInstance[]
  total: number
  page: number
  pageSize: number
  loading: boolean
  query: InstanceFilterQuery
  releases: OpsRelease[]
  releasesLoading: boolean
}>()

const emit = defineEmits<{
  search: []
  'page-change': [page: number]
  'size-change': [size: number]
  select: [instance: OpsInstance]
  changed: []
}>()

const formDialogRef = ref<InstanceType<typeof InstanceFormDialog> | null>(null)

function upgradeStatusTagType(status?: string | null) {
  if (status === 'succeeded') return 'success'
  if (status === 'failed') return 'danger'
  if (
    status === 'building' ||
    status === 'maintenance' ||
    status === 'migrating' ||
    status === 'verifying'
  ) {
    return 'warning'
  }
  return 'info'
}

const enablingId = ref('')
const upgradingId = ref('')

function enableBlockedReason(instance: OpsInstance): string {
  return centerOperationsBlockedReason(instance)
}

async function enableInstance(instance: OpsInstance): Promise<void> {
  const reason = enableBlockedReason(instance)
  if (reason) {
    ElMessage.warning(reason)
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认重新启用实例「${instance.name}」？启用后将恢复中心侧状态为运行中。`,
      '启用实例',
      { type: 'warning', confirmButtonText: '确认启用', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  enablingId.value = instance.id
  try {
    const payload: OpsInstanceUpdatePayload = { status: 'active' }
    await opsApi.updateInstance(instance.id, payload)
    ElMessage.success('实例已启用')
    emit('changed')
  } catch {
    // 统一请求层已经展示错误
  } finally {
    enablingId.value = ''
  }
}

function releaseByVersion(version?: string | null): OpsRelease | null {
  if (!version) return null
  return props.releases.find((release) => release.version === version) ?? null
}

function preferredRelease(instance: OpsInstance): OpsRelease | null {
  if (instance.target_version) return releaseByVersion(instance.target_version)
  const activeReleases = props.releases.filter((release) => release.status === 'active')
  return (
    activeReleases.find(
      (release) => release.build_status === 'verified' && isFullCommit(release.commit_sha),
    ) ??
    activeReleases[0] ??
    props.releases[0] ??
    null
  )
}

function upgradeCenterBlockedReason(instance: OpsInstance): string {
  if (instance.migration_status === 'migrating') return '实例迁移中，升级操作已暂停'
  if (instance.migration_status === 'rollback') return '实例处于迁移回滚状态，升级操作已暂停'
  if (instance.write_blocked) return '实例当前禁止写操作，请通过迁移流程处理'
  return ''
}

function upgradeBlockedReason(instance: OpsInstance): string {
  const centerBlocked = upgradeCenterBlockedReason(instance)
  if (centerBlocked) return centerBlocked
  if (props.releasesLoading) return '正在加载发布清单'
  const release = preferredRelease(instance)
  if (!release) {
    return instance.target_version
      ? `目标版本 ${instance.target_version} 未登记发布清单`
      : '暂无已登记发布版本'
  }
  if (release.status !== 'active') return `目标版本 ${release.version} 不是 active 状态`
  if (release.build_status !== 'verified') return `目标版本 ${release.version} 构建状态不是 verified`
  if (!isFullCommit(release.commit_sha)) return `目标版本 ${release.version} 未登记完整 commit_sha`
  if (isUpgradeInProgress(instance.upgrade_status)) {
    return `实例升级状态为${upgradeStatusText(instance.upgrade_status)}`
  }
  if (actualVersionFor(instance) === release.version) return `实例已运行 ${release.version}`
  return ''
}

function canUpgrade(instance: OpsInstance): boolean {
  return upgradeBlockedReason(instance) === ''
}

function upgradeTargetVersion(instance: OpsInstance): string {
  return preferredRelease(instance)?.version ?? '-'
}

function releaseCommitShort(release: OpsRelease | null): string {
  const commit = (release?.commit_sha ?? '').trim()
  return commit ? commit.slice(0, 12) : '-'
}

async function upgradeInstance(instance: OpsInstance): Promise<void> {
  const blockedReason = upgradeBlockedReason(instance)
  const target = preferredRelease(instance)
  if (blockedReason || !target) {
    ElMessage.warning(blockedReason || '当前没有可升级的目标版本')
    return
  }
  try {
    await ElMessageBox.confirm(
      `将实例「${instance.name}」从 ${actualVersionFor(instance)} 升级到 ${target.version}？\n目标 commit：${releaseCommitShort(target)}…`,
      '一键升级',
      { type: 'warning', confirmButtonText: '开始升级', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  if (upgradingId.value) return
  upgradingId.value = instance.id
  try {
    await opsApi.createOperation(instance.id, {
      job_type: 'upgrade',
      target_version: target.version,
      payload: {},
    })
    ElMessage.success(`升级任务已创建：${target.version}（commit ${releaseCommitShort(target)}）`)
    emit('changed')
  } finally {
    upgradingId.value = ''
  }
}

function openCreate(): void {
  formDialogRef.value?.openCreate()
}

function openEdit(instance: OpsInstance): void {
  formDialogRef.value?.openEdit(instance)
}

defineExpose({ openCreate, openEdit })
</script>

<template>
  <el-card shadow="never" class="page-card">
    <div class="filter-bar">
      <el-input
        v-model="query.q"
        placeholder="实例名称 / 域名"
        clearable
        style="width: 240px"
        @keyup.enter="emit('search')"
      />
      <el-select
        v-model="query.status"
        placeholder="实例状态"
        clearable
        style="width: 150px"
        @change="emit('search')"
      >
        <el-option label="待接入" value="pending" />
        <el-option label="运行中" value="active" />
        <el-option label="已暂停" value="suspended" />
      </el-select>
      <el-select
        v-model="query.deployment_mode"
        placeholder="部署模式"
        clearable
        style="width: 145px"
        @change="emit('search')"
      >
        <el-option label="共享中心" value="shared" />
        <el-option label="独立部署" value="independent" />
      </el-select>
      <el-select
        v-model="query.migration_status"
        placeholder="迁移状态"
        clearable
        style="width: 145px"
        @change="emit('search')"
      >
        <el-option label="已登记" value="registered" />
        <el-option label="迁移中" value="migrating" />
        <el-option label="已迁出" value="migrated" />
        <el-option label="回滚" value="rollback" />
      </el-select>
      <el-button type="primary" :icon="Search" @click="emit('search')">查询</el-button>
      <div class="filter-spacer" />
      <span class="text-muted">共 {{ total }} 个实例</span>
    </div>

    <el-table
      v-loading="loading"
      :data="rows"
      border
      size="small"
      row-key="id"
      class="clickable-table"
      @row-click="(row: OpsInstance) => emit('select', row)"
    >
      <el-table-column label="ID" width="110">
        <template #default="{ row }"><IdCopy :id="row.id" /></template>
      </el-table-column>
      <el-table-column label="租户" min-width="170">
        <template #default="{ row }">
          <div>{{ textOrDash(row.tenant_name) }}</div>
          <IdCopy :id="row.tenant_id" />
        </template>
      </el-table-column>
      <el-table-column prop="name" label="实例" min-width="160" show-overflow-tooltip />
      <el-table-column prop="domain" label="域名" min-width="190" show-overflow-tooltip />
      <el-table-column label="环境" width="90">
        <template #default="{ row }">{{ environmentText(row.environment) }}</template>
      </el-table-column>
      <el-table-column label="状态" width="95">
        <template #default="{ row }">
          <el-tag :type="instanceTagType(row.status)" size="small" disable-transitions>
            {{ instanceStatusText(row.status) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="部署模式" width="110">
        <template #default="{ row }">
          <el-tag
            v-if="row.deployment_mode"
            :type="deploymentModeType(row.deployment_mode)"
            size="small"
            disable-transitions
          >
            {{ deploymentModeText(row.deployment_mode) }}
          </el-tag>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="迁移状态" width="110">
        <template #default="{ row }">
          <el-tag
            v-if="row.migration_status"
            :type="migrationStatusType(row.migration_status)"
            size="small"
            disable-transitions
          >
            {{ migrationStatusText(row.migration_status) }}
          </el-tag>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="目标版本" width="125">
        <template #default="{ row }">
          <span class="mono">{{ textOrDash(row.target_version) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="实际版本" width="125">
        <template #default="{ row }">
          <span class="mono">{{ actualVersionFor(row as OpsInstance) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="Agent 版本" width="120">
        <template #default="{ row }">{{ textOrDash(row.agent_version) }}</template>
      </el-table-column>
      <el-table-column label="Executor 版本" width="130">
        <template #default="{ row }">{{ textOrDash(row.executor_version) }}</template>
      </el-table-column>
      <el-table-column label="DB 版本" width="150">
        <template #default="{ row }">
          <span class="mono">{{ textOrDash(row.db_version) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="升级状态" width="105">
        <template #default="{ row }">
          <el-tag
            v-if="row.upgrade_status"
            :type="upgradeStatusTagType(row.upgrade_status)"
            size="small"
            disable-transitions
          >
            {{ upgradeStatusText(row.upgrade_status) }}
          </el-tag>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="节点" width="110">
        <template #default="{ row }">
          <span>在线 {{ row.online_node_count }} / {{ row.node_count }}</span>
        </template>
      </el-table-column>
      <el-table-column label="未恢复告警" width="115">
        <template #default="{ row }">
          <el-tag v-if="row.open_alert_count" type="danger" size="small" disable-transitions>
            {{ row.open_alert_count }}
          </el-tag>
          <span v-else class="text-muted">0</span>
        </template>
      </el-table-column>
      <el-table-column label="创建时间" width="170">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="330" fixed="right">
        <template #default="{ row }">
          <el-tooltip
            v-if="row.status === 'suspended'"
            :disabled="!enableBlockedReason(row as OpsInstance)"
            :content="enableBlockedReason(row as OpsInstance)"
            placement="top"
          >
            <span class="upgrade-disabled" @click.stop>
              <el-button
                text
                type="success"
                size="small"
                :disabled="Boolean(enableBlockedReason(row as OpsInstance))"
                :loading="enablingId === row.id"
                @click.stop="enableInstance(row as OpsInstance)"
              >
                启用
              </el-button>
            </span>
          </el-tooltip>
          <el-button
            v-if="canUpgrade(row as OpsInstance)"
            text
            type="warning"
            size="small"
            :loading="upgradingId === row.id"
            @click.stop="upgradeInstance(row as OpsInstance)"
          >
            升级 {{ upgradeTargetVersion(row as OpsInstance) }}
          </el-button>
          <el-tooltip
            v-else
            :content="upgradeBlockedReason(row as OpsInstance)"
            placement="top"
          >
            <span class="upgrade-disabled" @click.stop>
              <el-button text type="info" size="small" disabled>升级</el-button>
            </span>
          </el-tooltip>
          <el-button text type="primary" size="small" @click.stop="emit('select', row as OpsInstance)">
            详情
          </el-button>
        </template>
      </el-table-column>
      <template #empty>
        <el-empty description="暂无实例，请先新建实例" :image-size="72" />
      </template>
    </el-table>

    <PaginationBar
      :total="total"
      :page="page"
      :page-size="pageSize"
      @page-change="(val) => emit('page-change', val)"
      @size-change="(val) => emit('size-change', val)"
    />
  </el-card>

  <InstanceFormDialog ref="formDialogRef" @changed="emit('changed')" />
</template>

<style scoped>
.filter-spacer {
  flex: 1;
}

.clickable-table :deep(.el-table__row) {
  cursor: pointer;
}

.upgrade-disabled {
  display: inline-flex;
  margin-right: 12px;
  vertical-align: middle;
}
</style>
