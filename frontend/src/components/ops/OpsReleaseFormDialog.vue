<script setup lang="ts">
import { reactive, ref } from 'vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { opsApi, type OpsBuildStatus, type OpsRelease, type OpsReleaseStatus } from '@/api/ops'
import { textOrDash } from '@/utils/format'
import { isFullCommit } from './opsFormatters'

const emit = defineEmits<{
  saved: []
}>()

const releaseDialogVisible = ref(false)
const releaseSubmitting = ref(false)
const releaseFormRef = ref<FormInstance>()
const releaseForm = reactive({
  version: '',
  commit_sha: '',
  image_tag: '',
  image_digest: '',
  status: 'active' as OpsReleaseStatus,
  build_config_summary: '',
  min_agent_protocol: 0,
  center_db_version: '',
  tenant_db_version: '',
  rollback_compatible: false,
  build_status: 'built' as OpsBuildStatus,
  notes: '',
})
const releaseRules: FormRules = {
  version: [
    { required: true, message: '请输入版本号', trigger: 'blur' },
    { max: 64, message: '版本号不能超过 64 个字符', trigger: 'blur' },
  ],
  commit_sha: [
    { required: true, message: '请输入完整 Git commit', trigger: 'blur' },
    {
      pattern: /^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$/,
      message: '必须是完整 40 或 64 位十六进制 commit',
      trigger: 'blur',
    },
  ],
}

function openCreate(): void {
  releaseForm.version = ''
  releaseForm.commit_sha = ''
  releaseForm.image_tag = ''
  releaseForm.image_digest = ''
  releaseForm.status = 'active'
  releaseForm.build_config_summary = ''
  releaseForm.min_agent_protocol = 0
  releaseForm.center_db_version = ''
  releaseForm.tenant_db_version = ''
  releaseForm.rollback_compatible = false
  releaseForm.build_status = 'built'
  releaseForm.notes = ''
  releaseDialogVisible.value = true
}

async function submitRelease(): Promise<void> {
  const formInstance = releaseFormRef.value
  if (!formInstance) return
  const valid = await formInstance.validate().catch(() => false)
  if (!valid) return
  const commitSha = releaseForm.commit_sha.trim().toLowerCase()
  if (!isFullCommit(commitSha)) {
    ElMessage.warning('commit_sha 必须是完整 40/64 位十六进制字符串')
    return
  }
  releaseSubmitting.value = true
  try {
    await opsApi.createRelease({
      version: releaseForm.version.trim(),
      commit_sha: commitSha,
      image_tag: releaseForm.image_tag.trim(),
      image_digest: releaseForm.image_digest.trim(),
      status: releaseForm.status,
      build_config_summary: releaseForm.build_config_summary.trim(),
      min_agent_protocol: Number(releaseForm.min_agent_protocol) || 0,
      center_db_version: releaseForm.center_db_version.trim(),
      tenant_db_version: releaseForm.tenant_db_version.trim(),
      rollback_compatible: releaseForm.rollback_compatible,
      build_status: releaseForm.build_status,
      notes: releaseForm.notes.trim(),
    })
    ElMessage.success('发布版本已登记')
    releaseDialogVisible.value = false
    emit('saved')
  } finally {
    releaseSubmitting.value = false
  }
}

const releasePatchVisible = ref(false)
const releasePatchSubmitting = ref(false)
const releasePatchFormRef = ref<FormInstance>()
const releasePatchTarget = ref<OpsRelease | null>(null)
const releasePatchForm = reactive({
  commit_sha: '',
  build_config_summary: '',
  min_agent_protocol: 0,
  center_db_version: '',
  tenant_db_version: '',
  rollback_compatible: false,
  build_status: 'built' as OpsBuildStatus,
  status: 'active' as OpsReleaseStatus,
  notes: '',
})
const releasePatchRules: FormRules = {
  commit_sha: [
    { required: true, message: '请输入完整 Git commit', trigger: 'blur' },
    {
      pattern: /^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$/,
      message: '必须是完整 40 或 64 位十六进制 commit',
      trigger: 'blur',
    },
  ],
}

function openPatch(release: OpsRelease): void {
  releasePatchTarget.value = release
  releasePatchForm.commit_sha = (release.commit_sha ?? '').trim()
  releasePatchForm.build_config_summary = release.build_config_summary ?? ''
  releasePatchForm.min_agent_protocol = Number(release.min_agent_protocol ?? 0) || 0
  releasePatchForm.center_db_version = release.center_db_version ?? ''
  releasePatchForm.tenant_db_version = release.tenant_db_version ?? ''
  releasePatchForm.rollback_compatible = release.rollback_compatible === true
  releasePatchForm.build_status =
    release.build_status === 'verified' || release.build_status === 'failed'
      ? release.build_status
      : 'built'
  releasePatchForm.status =
    release.status === 'draft' || release.status === 'retired' ? release.status : 'active'
  releasePatchForm.notes = release.notes ?? ''
  releasePatchVisible.value = true
}

async function submitReleasePatch(): Promise<void> {
  const target = releasePatchTarget.value
  const formInstance = releasePatchFormRef.value
  if (!target || !formInstance) return
  const valid = await formInstance.validate().catch(() => false)
  if (!valid) return
  const commitSha = releasePatchForm.commit_sha.trim().toLowerCase()
  if (!isFullCommit(commitSha)) {
    ElMessage.warning('commit_sha 必须是完整 40/64 位十六进制字符串')
    return
  }
  releasePatchSubmitting.value = true
  try {
    await opsApi.updateRelease(target.id, {
      commit_sha: commitSha,
      build_config_summary: releasePatchForm.build_config_summary.trim(),
      min_agent_protocol: Number(releasePatchForm.min_agent_protocol) || 0,
      center_db_version: releasePatchForm.center_db_version.trim(),
      tenant_db_version: releasePatchForm.tenant_db_version.trim(),
      rollback_compatible: releasePatchForm.rollback_compatible,
      build_status: releasePatchForm.build_status,
      status: releasePatchForm.status,
      notes: releasePatchForm.notes.trim(),
    })
    ElMessage.success('发布版本已回填')
    releasePatchVisible.value = false
    emit('saved')
  } finally {
    releasePatchSubmitting.value = false
  }
}

defineExpose({ openCreate, openPatch })
</script>

<template>
  <el-dialog v-model="releaseDialogVisible" title="新建发布版本" width="680px" destroy-on-close>
    <el-form ref="releaseFormRef" :model="releaseForm" :rules="releaseRules" label-width="110px">
      <el-form-item label="版本号" prop="version">
        <el-input v-model="releaseForm.version" maxlength="64" placeholder="如 v1.2.3" />
      </el-form-item>
      <el-form-item label="完整 commit" prop="commit_sha">
        <el-input
          v-model="releaseForm.commit_sha"
          maxlength="64"
          class="mono-input"
          placeholder="完整 40 或 64 位 Git commit，不允许缩写"
        />
        <div class="form-tip">升级仅对完整 commit + active + verified 的发布版本开放。</div>
      </el-form-item>
      <el-form-item label="发布状态">
        <el-select v-model="releaseForm.status" style="width: 100%">
          <el-option label="草稿" value="draft" />
          <el-option label="启用" value="active" />
          <el-option label="已下线" value="retired" />
        </el-select>
      </el-form-item>
      <el-form-item label="构建状态">
        <el-select v-model="releaseForm.build_status" style="width: 100%">
          <el-option label="已构建（不可升级）" value="built" />
          <el-option label="已验证（可升级）" value="verified" />
          <el-option label="构建失败" value="failed" />
        </el-select>
      </el-form-item>
      <el-form-item label="镜像标签">
        <el-input
          v-model="releaseForm.image_tag"
          maxlength="255"
          placeholder="如 registry.example.com/erp:v1.2.3"
        />
      </el-form-item>
      <el-form-item label="镜像摘要">
        <el-input v-model="releaseForm.image_digest" maxlength="255" placeholder="如 sha256:..." />
      </el-form-item>
      <el-form-item label="构建配置摘要">
        <el-input
          v-model="releaseForm.build_config_summary"
          type="textarea"
          :rows="2"
          maxlength="500"
          show-word-limit
          placeholder="如 build profile、镜像构建参数、依赖锁定摘要"
        />
      </el-form-item>
      <el-form-item label="最低 Agent 协议">
        <el-input-number
          v-model="releaseForm.min_agent_protocol"
          :min="0"
          :max="10000"
          :step="1"
          :precision="0"
          controls-position="right"
          style="width: 180px"
        />
        <span class="form-inline-tip">0 表示未声明</span>
      </el-form-item>
      <el-form-item label="中心库目标版本">
        <el-input
          v-model="releaseForm.center_db_version"
          maxlength="64"
          placeholder="如 center_0016"
        />
      </el-form-item>
      <el-form-item label="租户库目标版本">
        <el-input
          v-model="releaseForm.tenant_db_version"
          maxlength="64"
          placeholder="如 tenant_0014"
        />
      </el-form-item>
      <el-form-item label="回退兼容">
        <el-switch v-model="releaseForm.rollback_compatible" />
        <span class="form-inline-tip">允许旧应用继续兼容新库时开启</span>
      </el-form-item>
      <el-form-item label="发布说明">
        <el-input v-model="releaseForm.notes" type="textarea" :rows="3" maxlength="500" show-word-limit />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="releaseDialogVisible = false">取消</el-button>
      <el-button type="primary" :loading="releaseSubmitting" @click="submitRelease">保存</el-button>
    </template>
  </el-dialog>

  <el-dialog v-model="releasePatchVisible" title="回填发布版本" width="680px" destroy-on-close>
    <el-descriptions v-if="releasePatchTarget" :column="1" border size="small" class="release-patch-meta">
      <el-descriptions-item label="版本号">
        <span class="mono">{{ releasePatchTarget.version }}</span>
      </el-descriptions-item>
      <el-descriptions-item label="镜像">
        <span class="mono">{{ textOrDash(releasePatchTarget.image_tag) }}</span>
        <span v-if="releasePatchTarget.image_digest" class="text-muted">
          · {{ releasePatchTarget.image_digest }}
        </span>
      </el-descriptions-item>
    </el-descriptions>
    <el-form
      ref="releasePatchFormRef"
      :model="releasePatchForm"
      :rules="releasePatchRules"
      label-width="110px"
    >
      <el-form-item label="完整 commit" prop="commit_sha">
        <el-input
          v-model="releasePatchForm.commit_sha"
          maxlength="64"
          class="mono-input"
          placeholder="回填完整 40 或 64 位 Git commit"
        />
        <div class="form-tip">版本号和镜像不可修改；回填后需 active + verified 才可用于升级。</div>
      </el-form-item>
      <el-form-item label="发布状态">
        <el-select v-model="releasePatchForm.status" style="width: 100%">
          <el-option label="草稿" value="draft" />
          <el-option label="启用" value="active" />
          <el-option label="已下线" value="retired" />
        </el-select>
      </el-form-item>
      <el-form-item label="构建状态">
        <el-select v-model="releasePatchForm.build_status" style="width: 100%">
          <el-option label="已构建（不可升级）" value="built" />
          <el-option label="已验证（可升级）" value="verified" />
          <el-option label="构建失败" value="failed" />
        </el-select>
      </el-form-item>
      <el-form-item label="构建配置摘要">
        <el-input
          v-model="releasePatchForm.build_config_summary"
          type="textarea"
          :rows="2"
          maxlength="500"
          show-word-limit
        />
      </el-form-item>
      <el-form-item label="最低 Agent 协议">
        <el-input-number
          v-model="releasePatchForm.min_agent_protocol"
          :min="0"
          :max="10000"
          :step="1"
          :precision="0"
          controls-position="right"
          style="width: 180px"
        />
      </el-form-item>
      <el-form-item label="中心库目标版本">
        <el-input
          v-model="releasePatchForm.center_db_version"
          maxlength="64"
          placeholder="如 center_0016"
        />
      </el-form-item>
      <el-form-item label="租户库目标版本">
        <el-input
          v-model="releasePatchForm.tenant_db_version"
          maxlength="64"
          placeholder="如 tenant_0016"
        />
      </el-form-item>
      <el-form-item label="回退兼容">
        <el-switch v-model="releasePatchForm.rollback_compatible" />
      </el-form-item>
      <el-form-item label="发布说明">
        <el-input
          v-model="releasePatchForm.notes"
          type="textarea"
          :rows="2"
          maxlength="500"
          show-word-limit
        />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="releasePatchVisible = false">取消</el-button>
      <el-button type="primary" :loading="releasePatchSubmitting" @click="submitReleasePatch">
        保存回填
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.mono-input :deep(.el-input__inner) {
  font-family: Consolas, 'SFMono-Regular', Menlo, monospace;
}

.form-inline-tip {
  margin-left: 8px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.release-patch-meta {
  margin-bottom: 12px;
}
</style>
