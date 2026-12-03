<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ArrowRight, OfficeBuilding } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { useTenantStore } from '@/stores/tenant'
import StatusTag from '@/components/StatusTag.vue'

const auth = useAuthStore()
const tenant = useTenantStore()
const router = useRouter()

const switchingId = ref('')

const tenants = computed(() => auth.tenants)
const hasTenant = computed(() => tenants.value.length > 0)

onMounted(async () => {
  if (auth.isAuthenticated) await auth.refreshTenants()
})

async function enter(tenantId: string): Promise<void> {
  switchingId.value = tenantId
  try {
    const success = await tenant.switchTenant(tenantId)
    if (!success) {
      ElMessage.error(tenant.error || '租户权限加载失败')
      return
    }
    await router.replace('/')
  } finally {
    switchingId.value = ''
  }
}

async function logout(): Promise<void> {
  await auth.logout()
  tenant.resetForLogout()
  await router.replace({ name: 'login' })
}
</script>

<template>
  <div class="auth-page">
    <div class="auth-card auth-card--wide">
      <div class="auth-brand">
        <span class="brand-mark">V</span>
        <span class="brand-name" style="color: var(--app-text)">VentaSync</span>
        <span class="auth-role-badge auth-role-badge--tenant">商家工作台</span>
      </div>
      <h1 class="auth-title">选择要进入的租户空间</h1>
      <p class="auth-subtitle">当前账号：{{ auth.user?.email }}</p>

      <div v-if="hasTenant" class="tenant-card-list">
        <div
          v-for="item in tenants"
          :key="item.id"
          class="tenant-item"
          :class="{ 'tenant-item--disabled': item.status !== 'active' }"
          @click="item.status === 'active' && !switchingId && enter(item.id)"
        >
          <div class="tenant-item-left">
            <div class="tenant-item-icon">
              <el-icon><OfficeBuilding /></el-icon>
            </div>
            <div class="tenant-item-info">
              <div class="tenant-item-title">
                <span>{{ item.name }}</span>
                <StatusTag :status="item.status" />
              </div>
              <div class="text-sub mono">{{ item.code }} · {{ item.timezone }}</div>
              <div v-if="item.roles?.length" class="tenant-item-roles">
                <el-tag v-for="role in item.roles" :key="role" size="small" type="info" effect="plain">
                  {{ role }}
                </el-tag>
              </div>
            </div>
          </div>
          <el-button
            type="primary"
            plain
            :disabled="item.status !== 'active'"
            :loading="switchingId === item.id"
            :icon="ArrowRight"
            @click.stop="enter(item.id)"
          >
            进入
          </el-button>
        </div>
      </div>

      <el-empty v-else description="当前账号还没有可访问的租户空间" />

      <div class="auth-footer">
        <el-button text @click="logout">退出当前账号</el-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.tenant-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  padding: 14px 16px;
  border-radius: 10px;
  border: 1px solid var(--app-border);
  background-color: var(--app-surface-subtle);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, box-shadow 0.15s ease;
}

.tenant-item:hover {
  border-color: var(--app-primary);
  background-color: #ffffff;
  box-shadow: var(--app-shadow-sm);
}

.tenant-item--disabled {
  opacity: 0.65;
  cursor: not-allowed;
}

.tenant-item--disabled:hover {
  border-color: var(--app-border);
  box-shadow: none;
}

.tenant-item-left {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.tenant-item-icon {
  width: 38px;
  height: 38px;
  border-radius: 10px;
  background-color: var(--app-primary-soft);
  color: var(--app-primary);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 18px;
  flex-shrink: 0;
}

.tenant-item-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 600;
  color: var(--app-text);
  margin-bottom: 2px;
}

.tenant-item-roles {
  margin-top: 6px;
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}
</style>
