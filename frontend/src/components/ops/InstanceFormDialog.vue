<script setup lang="ts">
import { ref } from 'vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { opsApi } from '@/api/ops'
import { platformApi } from '@/api/platform'
import type {
  OpsEnvironment,
  OpsInstance,
  OpsInstanceCreatePayload,
  OpsInstanceStatus,
  OpsInstanceUpdatePayload,
  OpsTenantOption,
} from '@/types/ops'
import { DOMAIN_PATTERN, normalizeDomain } from './opsFormatters'

const emit = defineEmits<{
  changed: []
}>()

const tenantOptions = ref<OpsTenantOption[]>([])
const tenantLoading = ref(false)
const createVisible = ref(false)
const createSubmitting = ref(false)
const createFormRef = ref<FormInstance>()
const createForm = ref({
  tenant_id: '',
  name: '',
  domain: '',
  environment: 'production' as OpsEnvironment,
  notes: '',
})
const createRules: FormRules = {
  tenant_id: [{ required: true, message: '请选择租户', trigger: 'change' }],
  name: [
    { required: true, message: '请输入实例名称', trigger: 'blur' },
    { max: 100, message: '实例名称不能超过 100 个字符', trigger: 'blur' },
  ],
  domain: [
    { required: true, message: '请输入域名', trigger: 'blur' },
    { pattern: DOMAIN_PATTERN, message: '请输入合法域名，不含协议和路径', trigger: 'blur' },
  ],
  environment: [{ required: true, message: '请选择环境', trigger: 'change' }],
}

async function loadTenantOptions(): Promise<void> {
  if (tenantLoading.value) return
  tenantLoading.value = true
  try {
    const page = await platformApi.tenants({ page: 1, page_size: 100 })
    tenantOptions.value = (page.items ?? []).map((item) => ({
      id: String(item.id),
      name: item.name,
      code: item.code,
    }))
  } catch {
    tenantOptions.value = []
  } finally {
    tenantLoading.value = false
  }
}

function openCreate(): void {
  createForm.value = {
    tenant_id: '',
    name: '',
    domain: '',
    environment: 'production',
    notes: '',
  }
  createVisible.value = true
  if (!tenantOptions.value.length) void loadTenantOptions()
}

async function submitCreate(): Promise<void> {
  const formInstance = createFormRef.value
  if (!formInstance) return
  const valid = await formInstance.validate().catch(() => false)
  if (!valid) return
  createSubmitting.value = true
  try {
    const form = createForm.value
    const payload: OpsInstanceCreatePayload = {
      tenant_id: form.tenant_id,
      name: form.name.trim(),
      domain: normalizeDomain(form.domain),
      environment: form.environment,
      notes: form.notes.trim(),
    }
    await opsApi.createInstance(payload)
    ElMessage.success('实例已登记')
    createVisible.value = false
    emit('changed')
  } finally {
    createSubmitting.value = false
  }
}

const editVisible = ref(false)
const editSubmitting = ref(false)
const editTargetId = ref('')
const editFormRef = ref<FormInstance>()
const editForm = ref({
  name: '',
  domain: '',
  status: 'pending' as OpsInstanceStatus,
  app_version: '',
  notes: '',
})
const editRules: FormRules = {
  name: [
    { required: true, message: '请输入实例名称', trigger: 'blur' },
    { max: 100, message: '实例名称不能超过 100 个字符', trigger: 'blur' },
  ],
  domain: [
    { required: true, message: '请输入域名', trigger: 'blur' },
    { pattern: DOMAIN_PATTERN, message: '请输入合法域名，不含协议和路径', trigger: 'blur' },
  ],
  status: [{ required: true, message: '请选择状态', trigger: 'change' }],
}

function openEdit(instance: OpsInstance): void {
  editTargetId.value = instance.id
  editForm.value = {
    name: instance.name,
    domain: instance.domain,
    status:
      instance.status === 'active' || instance.status === 'suspended' ? instance.status : 'pending',
    app_version: instance.app_version ?? '',
    notes: instance.notes ?? '',
  }
  editVisible.value = true
}

async function submitEdit(): Promise<void> {
  const formInstance = editFormRef.value
  if (!editTargetId.value || !formInstance) return
  const valid = await formInstance.validate().catch(() => false)
  if (!valid) return
  editSubmitting.value = true
  try {
    const form = editForm.value
    const payload: OpsInstanceUpdatePayload = {
      name: form.name.trim(),
      domain: normalizeDomain(form.domain),
      status: form.status,
      app_version: form.app_version.trim(),
      notes: form.notes.trim(),
    }
    await opsApi.updateInstance(editTargetId.value, payload)
    ElMessage.success('实例已更新')
    editVisible.value = false
    emit('changed')
  } finally {
    editSubmitting.value = false
  }
}

defineExpose({ openCreate, openEdit })
</script>

<template>
  <el-dialog v-model="createVisible" title="新建实例" width="560px" destroy-on-close>
    <el-form ref="createFormRef" :model="createForm" :rules="createRules" label-width="90px">
      <el-form-item label="租户" prop="tenant_id">
        <el-select
          v-model="createForm.tenant_id"
          filterable
          :loading="tenantLoading"
          placeholder="请选择租户"
          no-data-text="暂无可选租户"
          style="width: 100%"
        >
          <el-option
            v-for="tenant in tenantOptions"
            :key="tenant.id"
            :label="`${tenant.name}（${tenant.code}）`"
            :value="tenant.id"
          />
        </el-select>
        <div class="form-tip">每个租户一期只允许登记一个生产实例。</div>
      </el-form-item>
      <el-form-item label="实例名称" prop="name">
        <el-input v-model="createForm.name" maxlength="100" placeholder="如 华东生产环境" />
      </el-form-item>
      <el-form-item label="域名" prop="domain">
        <el-input v-model="createForm.domain" maxlength="255" placeholder="如 erp.example.com，不含 https://" />
      </el-form-item>
      <el-form-item label="环境" prop="environment">
        <el-select v-model="createForm.environment" style="width: 100%">
          <el-option label="生产环境" value="production" />
          <el-option label="测试环境" value="test" />
        </el-select>
      </el-form-item>
      <el-form-item label="备注">
        <el-input v-model="createForm.notes" type="textarea" :rows="2" maxlength="500" show-word-limit />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="createVisible = false">取消</el-button>
      <el-button type="primary" :loading="createSubmitting" @click="submitCreate">保存</el-button>
    </template>
  </el-dialog>

  <el-dialog v-model="editVisible" title="编辑实例" width="560px" destroy-on-close>
    <el-form ref="editFormRef" :model="editForm" :rules="editRules" label-width="90px">
      <el-form-item label="实例名称" prop="name">
        <el-input v-model="editForm.name" maxlength="100" />
      </el-form-item>
      <el-form-item label="域名" prop="domain">
        <el-input v-model="editForm.domain" maxlength="255" placeholder="不含 https://" />
      </el-form-item>
      <el-form-item label="状态" prop="status">
        <el-select v-model="editForm.status" style="width: 100%">
          <el-option label="待接入" value="pending" />
          <el-option label="运行中" value="active" />
          <el-option label="已暂停" value="suspended" />
        </el-select>
      </el-form-item>
      <el-form-item label="应用版本">
        <el-input v-model="editForm.app_version" maxlength="64" placeholder="如 v1.2.3" />
      </el-form-item>
      <el-form-item label="备注">
        <el-input v-model="editForm.notes" type="textarea" :rows="2" maxlength="500" show-word-limit />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="editVisible = false">取消</el-button>
      <el-button type="primary" :loading="editSubmitting" @click="submitEdit">保存</el-button>
    </template>
  </el-dialog>
</template>
