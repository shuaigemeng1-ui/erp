<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Plus, Refresh } from '@element-plus/icons-vue'
import { opsApi, type OpsRelease } from '@/api/ops'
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

    <el-table v-loading="releaseLoading" :data="releases" size="small" row-key="id">
      <el-table-column label="版本号" min-width="165">
        <template #default="{ row }">
          <div class="cell-title mono">{{ textOrDash(row.version) }}</div>
          <div class="text-sub mono" :title="commitShaText(row.commit_sha)">
            {{ row.commit_sha ? `${commitShaText(row.commit_sha).slice(0, 12)}` : '-' }}
          </div>
        </template>
      </el-table-column>
      <el-table-column label="发布与构建状态" width="150">
        <template #default="{ row }">
          <div class="tag-pair">
            <el-tag :type="releaseStatusType(row.status)" size="small" disable-transitions>
              {{ releaseStatusText(row.status) }}
            </el-tag>
            <el-tag
              v-if="row.build_status"
              :type="buildStatusType(row.build_status)"
              size="small"
              disable-transitions
            >
              {{ buildStatusText(row.build_status) }}
            </el-tag>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="目标 DB 版本" min-width="175">
        <template #default="{ row }">
          <div class="version-line">
            <span class="text-muted">中心</span>
            <span class="mono">{{ textOrDash(row.center_db_version) }}</span>
          </div>
          <div class="version-line">
            <span class="text-muted">租户</span>
            <span class="mono">{{ textOrDash(row.tenant_db_version) }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="协议 / 兼容" width="135">
        <template #default="{ row }">
          <div class="text-sub">最低协议 {{ minAgentProtocolText(row.min_agent_protocol) }}</div>
          <el-tag
            v-if="typeof row.rollback_compatible === 'boolean'"
            :type="rollbackType(row.rollback_compatible)"
            size="small"
            disable-transitions
          >
            {{ rollbackText(row.rollback_compatible) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="镜像与说明" min-width="230" show-overflow-tooltip>
        <template #default="{ row }">
          <div class="mono">{{ textOrDash(row.image_tag) }}</div>
          <div class="text-sub">{{ textOrDash(row.notes || row.build_config_summary) }}</div>
        </template>
      </el-table-column>
      <el-table-column label="创建时间" width="165">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="85" fixed="right">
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
        <el-empty description="暂无发布版本，点击右上角「新建版本」登记" :image-size="72" />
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

.tag-pair {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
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
