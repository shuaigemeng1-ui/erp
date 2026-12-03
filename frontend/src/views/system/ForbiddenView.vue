<script setup lang="ts">
import { useRouter } from 'vue-router'

const router = useRouter()
</script>

<template>
  <div class="system-state-wrap">
    <div class="system-state-card">
      <el-result
        icon="warning"
        title="无访问权限"
        sub-title="当前账号缺少该页面所需权限，请联系管理员开通后再试。"
      >
        <template #extra>
          <el-button type="primary" @click="router.replace('/')">返回首页</el-button>
          <el-button @click="router.replace('/tenant-select')">切换租户</el-button>
        </template>
      </el-result>
    </div>
  </div>
</template>

<style scoped>
.system-state-wrap {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background-color: var(--app-bg);
}

.system-state-card {
  width: 480px;
  max-width: 100%;
  background: var(--app-surface);
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-lg);
  box-shadow: var(--app-shadow-sm);
  padding: 24px;
}
</style>
