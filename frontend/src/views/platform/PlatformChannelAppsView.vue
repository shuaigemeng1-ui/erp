<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { platformApi } from '@/api/platform'
import StatusTag from '@/components/StatusTag.vue'
import { environmentLabels } from '@/utils/dict'
import { textOrDash } from '@/utils/format'
import type { ChannelApp, ChannelAppPayload } from '@/types'

const channel = ref<'shopee' | 'tiktok'>('tiktok')
const environment = ref('production')
const loading = ref(false)
const saving = ref(false)
const app = ref<ChannelApp | null>(null)
const isTikTok = computed(() => channel.value === 'tiktok')
const channelLabel = computed(() => (isTikTok.value ? 'TikTok Shop' : 'Shopee'))
const redirectPlaceholder = computed(
  () => `${window.location.origin}/api/v1/integrations/${channel.value}/oauth/callback`,
)

const formRef = ref<FormInstance>()
const channelForm = reactive({
  partner_id: '',
  partner_key: '',
  partner_secret: '',
  app_id: '',
  region: 'ROW',
  app_key: '',
  app_secret: '',
  redirect_url: '',
})
const rules: FormRules = {
  redirect_url: [{ required: true, message: '请输入回调地址', trigger: 'blur' }],
}

async function load(): Promise<void> {
  loading.value = true
  try {
    app.value = await platformApi.channelApp(channel.value, environment.value)
    channelForm.partner_id = app.value.partner_id ?? ''
    channelForm.app_id = app.value.app_id ?? ''
    channelForm.region = app.value.region ?? 'ROW'
    channelForm.app_key = app.value.app_key ?? ''
    channelForm.redirect_url = app.value.redirect_url || redirectPlaceholder.value
    channelForm.partner_key = ''
    channelForm.partner_secret = ''
    channelForm.app_secret = ''
  } catch {
    app.value = null
    channelForm.partner_id = ''
    channelForm.app_id = ''
    channelForm.app_key = ''
    channelForm.redirect_url = redirectPlaceholder.value
  } finally {
    loading.value = false
  }
}

async function save(): Promise<void> {
  const formInstance = formRef.value
  if (!formInstance) return
  const valid = await formInstance.validate().catch(() => false)
  if (!valid) return
  if (isTikTok.value && !channelForm.app_key.trim()) {
    ElMessage.warning('请填写 TikTok App Key')
    return
  }
  if (!isTikTok.value && !channelForm.partner_id.trim()) {
    ElMessage.warning('请填写 Shopee Partner ID')
    return
  }
  saving.value = true
  try {
    const payload: ChannelAppPayload = { redirect_url: channelForm.redirect_url.trim() }
    if (isTikTok.value) {
      payload.app_id = channelForm.app_id.trim()
      payload.region = channelForm.region
      payload.app_key = channelForm.app_key.trim()
      // 密钥不回显：只有填写时才提交
      if (channelForm.app_secret.trim()) payload.app_secret = channelForm.app_secret.trim()
    } else {
      payload.partner_id = channelForm.partner_id.trim()
      if (channelForm.partner_key.trim()) payload.partner_key = channelForm.partner_key.trim()
      if (channelForm.partner_secret.trim()) {
        payload.partner_secret = channelForm.partner_secret.trim()
      }
    }
    app.value = await platformApi.saveChannelApp(channel.value, environment.value, payload)
    channelForm.partner_key = ''
    channelForm.partner_secret = ''
    channelForm.app_secret = ''
    ElMessage.success('渠道应用已保存')
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<template>
  <el-card shadow="never" class="page-card">
    <div class="filter-bar">
      <el-select v-model="channel" style="width: 160px" @change="load">
        <el-option label="TikTok Shop" value="tiktok" />
        <el-option label="Shopee" value="shopee" />
      </el-select>
      <el-select v-model="environment" style="width: 150px" @change="load">
        <el-option label="生产环境" value="production" />
        <el-option label="测试环境" value="test" />
      </el-select>
      <el-button @click="load">刷新</el-button>
    </div>

    <div class="channel-status-banner">
      <div class="channel-status-left">
        <span class="cell-title">{{ channelLabel }}</span>
        <span class="text-sub">
          {{ environmentLabels[app?.environment ?? environment] ?? (app?.environment ?? environment) }}
        </span>
        <StatusTag :status="app?.status ?? 'inactive'" />
      </div>
      <div class="channel-status-right">
        <template v-if="isTikTok">
          <span class="text-sub">App ID: <span class="mono">{{ textOrDash(app?.app_id) }}</span></span>
          <span class="text-sub">市场: {{ app?.region || 'ROW' }}</span>
          <el-tag :type="app?.has_app_secret ? 'success' : 'info'" size="small" effect="plain">
            {{ app?.has_app_secret ? 'App Secret 已配置' : 'App Secret 未配置' }}
          </el-tag>
        </template>
        <template v-else>
          <span class="text-sub">Partner ID: <span class="mono">{{ textOrDash(app?.partner_id) }}</span></span>
          <el-tag :type="app?.has_partner_key ? 'success' : 'info'" size="small" effect="plain">
            {{ app?.has_partner_key ? 'Partner Key 已配置' : 'Partner Key 未配置' }}
          </el-tag>
          <el-tag :type="app?.has_partner_secret ? 'success' : 'info'" size="small" effect="plain">
            {{ app?.has_partner_secret ? 'Partner Secret 已配置' : 'Partner Secret 未配置' }}
          </el-tag>
        </template>
      </div>
    </div>

    <el-form ref="formRef" v-loading="loading" :model="channelForm" :rules="rules" label-width="135px" style="max-width: 720px">
      <template v-if="isTikTok">
        <el-form-item label="App ID">
          <el-input v-model="channelForm.app_id" placeholder="TikTok Shop Partner Center 的 App ID（数字）" />
          <div class="form-tip">授权链接使用它作为 service_id；保存后才能生成店铺授权链接。</div>
        </el-form-item>
        <el-form-item label="授权市场">
          <el-select v-model="channelForm.region" style="width: 100%">
            <el-option label="ROW（东南亚/英国等）" value="ROW" />
            <el-option label="US（美国）" value="US" />
          </el-select>
        </el-form-item>
        <el-form-item label="应用密钥（App Key）">
          <el-input v-model="channelForm.app_key" placeholder="TikTok Shop 的 App Key（应用密钥）" />
          <div class="form-tip">对应 TikTok 后台「应用密钥」，OAuth 参数为 app_key。</div>
        </el-form-item>
        <el-form-item label="应用密码（App Secret）">
          <el-input v-model="channelForm.app_secret" type="password" show-password placeholder="不填写则保持原值" />
        </el-form-item>
      </template>
      <template v-else>
        <el-form-item label="Partner ID">
          <el-input v-model="channelForm.partner_id" placeholder="Shopee 平台应用 Partner ID" />
        </el-form-item>
        <el-form-item label="Partner Key">
          <el-input v-model="channelForm.partner_key" type="password" show-password placeholder="不填写则保持原值" />
        </el-form-item>
        <el-form-item label="Partner Secret">
          <el-input v-model="channelForm.partner_secret" type="password" show-password placeholder="不填写则保持原值" />
        </el-form-item>
      </template>
      <el-form-item label="回调地址" prop="redirect_url">
        <el-input v-model="channelForm.redirect_url" :placeholder="redirectPlaceholder" />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" :loading="saving" @click="save">保存配置</el-button>
        <span class="form-tip" style="margin-left: 10px">密钥加密保存，接口不回显明文。</span>
      </el-form-item>
    </el-form>

    <el-alert v-if="isTikTok" type="info" :closable="false" show-icon style="max-width: 720px; margin-top: 8px">
      把上面的回调地址加入 TikTok Shop 应用白名单并保存密钥后，租户即可在「店铺连接」发起 TikTok Shop 授权。
    </el-alert>
  </el-card>
</template>

<style scoped>
.channel-status-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--app-border);
  background-color: var(--app-surface-subtle);
  margin-bottom: 18px;
}

.channel-status-left,
.channel-status-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
</style>
