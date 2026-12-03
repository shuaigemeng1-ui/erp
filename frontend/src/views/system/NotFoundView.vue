<script setup lang="ts">
import { useRouter } from 'vue-router'

const router = useRouter()
</script>

<template>
  <div class="system-state-wrap">
    <div class="system-state-card">
      <el-result icon="info" title="页面不存在" sub-title="请检查访问地址是否正确，或返回系统首页。">
        <template #extra>
          <el-button type="primary" @click="router.replace('/')">返回首页</el-button>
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
