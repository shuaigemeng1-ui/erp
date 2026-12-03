<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Lock, Message } from '@element-plus/icons-vue'
import { refreshCsrfToken } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import {
  clearRememberedEmail,
  loadRememberedEmail,
  saveRememberedEmail,
} from '@/utils/rememberedCredentials'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const formRef = ref<FormInstance>()
const loading = ref(false)
const remember = ref(false)
const form = reactive({
  email: '',
  password: '',
})

const rules: FormRules = {
  email: [
    { required: true, message: '请输入邮箱', trigger: 'blur' },
    { type: 'email', message: '邮箱格式不正确', trigger: 'blur' },
  ],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

onMounted(() => {
  // 进入登录页强制获取新的匿名 CSRF，避免旧会话 Cookie 导致登录 403
  void refreshCsrfToken()
  restoreRemembered()
})

function restoreRemembered(): void {
  const savedEmail = loadRememberedEmail('platform')
  if (!savedEmail) return
  form.email = savedEmail
  remember.value = true
}

function persistRemembered(): void {
  if (remember.value) {
    saveRememberedEmail('platform', form.email.trim())
  } else {
    clearRememberedEmail('platform')
  }
}

function onRememberChange(value: string | number | boolean): void {
  if (!value) clearRememberedEmail('platform')
}

async function submit(): Promise<void> {
  const formInstance = formRef.value
  if (!formInstance) return
  const valid = await formInstance.validate().catch(() => false)
  if (!valid) return

  loading.value = true
  try {
    await auth.login({ email: form.email.trim(), password: form.password }, 'platform')
    if (!auth.hasPlatformAccess) {
      await auth.logout()
      ElMessage.error('该账号没有平台管理或运维权限')
      return
    }
    persistRemembered()
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : ''
    const target = redirect.startsWith('/platform/') ? redirect : '/platform/overview'
    await router.replace(target)
  } catch {
    // 统一错误提示由 HTTP 层处理（非平台管理员会被后端拒绝）
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="auth-page">
    <div class="auth-card">
      <div class="auth-brand">
        <span class="brand-mark">V</span>
        <span class="brand-name" style="color: var(--app-text)">VentaSync</span>
        <span class="auth-role-badge auth-role-badge--platform">平台总控</span>
      </div>
      <h1 class="auth-title">平台管理控制台</h1>
      <p class="auth-subtitle">仅限平台管理员与运维人员登录，管理租户、实例与系统配置</p>

      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        size="large"
        @submit.prevent="submit"
      >
        <el-form-item label="管理员邮箱" prop="email">
          <el-input
            v-model="form.email"
            :prefix-icon="Message"
            placeholder="admin@ventasync.local"
            autocomplete="username"
            clearable
            @keyup.enter="submit"
          />
        </el-form-item>
        <el-form-item label="登录密码" prop="password">
          <el-input
            v-model="form.password"
            :prefix-icon="Lock"
            type="password"
            placeholder="请输入密码"
            show-password
            autocomplete="current-password"
            @keyup.enter="submit"
          />
        </el-form-item>
        <div class="login-form-options">
          <el-checkbox v-model="remember" @change="onRememberChange">记住邮箱</el-checkbox>
        </div>
        <el-button type="primary" :loading="loading" style="width: 100%" @click="submit">
          进入平台控制台
        </el-button>
      </el-form>
    </div>
  </div>
</template>
