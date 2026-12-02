<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Plus, Refresh } from '@element-plus/icons-vue'
import { opsApi, type OpsRelease } from '@/api/ops'
import IdCopy from '@/components/IdCopy.vue'
import type { TagType } from '@/composables/useMonitoringOverview'
import OpsReleaseFormDialog from './OpsReleaseFormDialog.vue'
import { formatDateTime, textOrDash } from '@/utils/format'
import { isFullCommit } from './opsFormatters'

const releaseLoading = ref(false)
const releases = ref<OpsRelease[]>([])
const formDialogRef = ref<InstanceType<typeof OpsReleaseFormDialog> | null>(null)

function releaseStatusType(status?: string | null): TagType {
  if (status === 'active') return 'success'
  if (status === 'draft') return 'warning'
  return 'info'
}

function releaseStatusText(status?: string | null): string {
  if (status === 'draft') return '草稿'
  if (status === 'active') return '启用'
  if (status === 'retired') return '已下线'
  return textOrDash(status)
}

function buildStatusType(status?: string | null): TagType {
  if (status === 'verified') return 'success'
  if (status === 'built') return 'warning'
  if (status === 'failed') return 'danger'
  return 'info'
}

function buildStatusText(status?: string | null): string {
  if (status === 'verified') return '已验证'
  if (status === 'built') return '已构建'
  if (status === 'failed') return '构建失败'
  return textOrDash(status)
}

function rollbackType(compatible?: boolean | null): TagType {
  if (compatible === true) return 'success'
  if (compatible === false) return 'danger'
  return 'info'
}

function rollbackText(compatible?: boolean | null): string {
  if (compatible === true) return '旧应用兼容'
  if (compatible === false) return '不兼容'
  return '-'
}

function minAgentProtocolText(value?: number | null): string {
  const parsed = Number(value ?? 0)
  return Number.isFinite(parsed) && parsed > 0 ? String(parsed) : '-'
}

function commitShaText(commitSha?: string | null): string {
  const value = (commitSha ?? '').trim()
  return value || '-'
}

function releaseNeedsBackfill(release: OpsRelease): boolean {
  return (
    !isFullCommit(release.commit_sha) ||
    release.build_status !== 'verified' ||
    !release.build_config_summary ||
    !Number(release.min_agent_protocol ?? 0) ||
    !release.center_db_version ||
    !release.tenant_db_version
  )
}

async function loadReleases(): Promise<void> {
  releaseLoading.value = true
  try {
    releases.value = await opsApi.releases()
  } catch {
    releases.value = []
  } finally {
    releaseLoading.value = false
  }
}

onMounted(() => {
  void loadReleases()
})
</script>

<template>
  <el-card shadow="never" class="page-card">
    <div class="table-toolbar">
      <div class="section-title">
        发布版本
        <span class="text-muted">（共 {{ releases.length }} 个）</span>
      </div>
      <div class="toolbar-actions">
        <el-button :icon="Refresh" :loading="releaseLoading" @click="loadReleases">刷新</el-button>
        <el-button type="primary" :icon="Plus" @click="formDialogRef?.openCreate()">
          新建版本
        </el-button>
      </div>
    </div>

    <el-table v-loading="releaseLoading" :data="releases" border size="small" row-key="id">
      <el-table-column label="ID" width="100">
        <template #default="{ row }"><IdCopy :id="row.id" /></template>
      </el-table-column>
      <el-table-column label="版本号" width="130">
        <template #default="{ row }">
          <span class="mono">{{ textOrDash(row.version) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="发布状态" width="95">
        <template #default="{ row }">
          <el-tag :type="releaseStatusType(row.status)" size="small" disable-transitions>
            {{ releaseStatusText(row.status) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="构建状态" width="100">
        <template #default="{ row }">
          <el-tag
            v-if="row.build_status"
            :type="buildStatusType(row.build_status)"
            size="small"
            disable-transitions
          >
            {{ buildStatusText(row.build_status) }}
          </el-tag>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="完整 commit" min-width="300">
        <template #default="{ row }">
          <span class="commit-full mono">{{ commitShaText(row.commit_sha) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="构建配置摘要" min-width="200" show-overflow-tooltip>
        <template #default="{ row }">{{ textOrDash(row.build_config_summary) }}</template>
      </el-table-column>
      <el-table-column label="最低 Agent 协议" width="125">
        <template #default="{ row }">{{ minAgentProtocolText(row.min_agent_protocol) }}</template>
      </el-table-column>
      <el-table-column label="DB 目标版本" min-width="190">
        <template #default="{ row }">
          <div class="version-line">
            <span class="text-muted">中心库</span>
            <span class="mono">{{ textOrDash(row.center_db_version) }}</span>
          </div>
          <div class="version-line">
            <span class="text-muted">租户库</span>
            <span class="mono">{{ textOrDash(row.tenant_db_version) }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="回退兼容" width="115">
        <template #default="{ row }">
          <el-tag
            v-if="typeof row.rollback_compatible === 'boolean'"
            :type="rollbackType(row.rollback_compatible)"
            size="small"
            disable-transitions
          >
            {{ rollbackText(row.rollback_compatible) }}
          </el-tag>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="镜像" min-width="230" show-overflow-tooltip>
        <template #default="{ row }">
          <div class="mono">{{ textOrDash(row.image_tag) }}</div>
          <div class="version-line text-muted mono">{{ textOrDash(row.image_digest) }}</div>
        </template>
      </el-table-column>
      <el-table-column label="发布说明" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ textOrDash(row.notes) }}</template>
      </el-table-column>
      <el-table-column label="创建时间" width="170">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="90" fixed="right">
        <template #default="{ row }">
          <el-button
            v-if="releaseNeedsBackfill(row as OpsRelease)"
            text
            type="primary"
            size="small"
            @click="formDialogRef?.openPatch(row as OpsRelease)"
          >
            回填
          </el-button>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <template #empty>
        <el-empty description="暂无发布版本，请先登记版本" :image-size="72" />
      </template>
    </el-table>
  </el-card>

  <OpsReleaseFormDialog ref="formDialogRef" @saved="loadReleases" />
</template>

<style scoped>
.section-title {
  font-size: 15px;
  font-weight: 600;
}

.section-title .text-muted {
  font-weight: 400;
}

.version-line {
  display: flex;
  align-items: baseline;
  gap: 6px;
  line-height: 1.6;
  font-size: 12px;
}

.commit-full {
  display: inline-block;
  max-width: 100%;
  line-height: 1.5;
  white-space: normal;
  word-break: break-all;
  font-size: 11px;
}
</style>
