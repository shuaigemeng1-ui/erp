import type { RouteRecordRaw } from 'vue-router'

/** 布局外的独立页面 */
const standaloneRoutes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/auth/LoginView.vue'),
    meta: { public: true, title: '登录' },
  },
  {
    path: '/admin/login',
    name: 'platform-login',
    component: () => import('@/views/auth/PlatformLoginView.vue'),
    meta: { public: true, title: '平台总控登录' },
  },
  {
    path: '/platform/login',
    redirect: (to) => ({ name: 'platform-login', query: to.query }),
    meta: { public: true, title: '平台总控登录' },
  },
  {
    path: '/activate/:token',
    name: 'activate',
    component: () => import('@/views/auth/ActivateView.vue'),
    meta: { public: true, title: '邀请激活' },
  },
  {
    path: '/tenant-select',
    name: 'tenant-select',
    component: () => import('@/views/auth/TenantSelectView.vue'),
    meta: { title: '选择租户' },
  },
  {
    path: '/forbidden',
    name: 'forbidden',
    component: () => import('@/views/system/ForbiddenView.vue'),
    meta: { title: '无访问权限' },
  },
]

export const routes: RouteRecordRaw[] = [
  ...standaloneRoutes,
  {
    path: '/',
    component: () => import('@/layouts/MainLayout.vue'),
    children: [
      {
        path: '',
        name: 'home',
        component: () => import('@/views/system/HomeRedirectView.vue'),
        meta: { tenant: true, home: true, title: '首页' },
      },
      {
        path: 'products',
        name: 'products',
        component: () => import('@/views/tenant/ProductsView.vue'),
        meta: { tenant: true, permission: 'catalog.product.read', title: '商品管理', group: '商品与库存' },
      },
      {
        path: 'products/:productId',
        name: 'product-detail',
        component: () => import('@/views/tenant/ProductDetailView.vue'),
        meta: { tenant: true, permission: 'catalog.product.read', title: '商品详情', group: '商品与库存' },
      },
      {
        path: 'settings/products',
        name: 'product-settings',
        component: () => import('@/views/tenant/ProductSettingsView.vue'),
        meta: { tenant: true, permission: 'catalog.product.read', title: '基础设置', group: '团队与设置' },
      },
      {
        path: 'inventory',
        name: 'inventory',
        component: () => import('@/views/tenant/InventoryView.vue'),
        meta: { tenant: true, permission: 'inventory.read', title: '库存管理', group: '商品与库存' },
      },
      {
        path: 'stores',
        name: 'stores',
        component: () => import('@/views/tenant/StoresView.vue'),
        meta: { tenant: true, permission: 'store.read', title: '店铺连接', group: '店铺与订单' },
      },
      {
        path: 'listings',
        name: 'listings',
        component: () => import('@/views/tenant/ListingsView.vue'),
        meta: { tenant: true, permission: 'channel.listing.read', title: '在线商品', group: '店铺与订单' },
      },
      {
        path: 'orders',
        name: 'orders',
        component: () => import('@/views/tenant/OrdersView.vue'),
        meta: { tenant: true, permission: 'order.read', title: '订单管理', group: '店铺与订单' },
      },
      {
        path: 'orders/:orderId',
        name: 'order-detail',
        component: () => import('@/views/tenant/OrderDetailView.vue'),
        meta: { tenant: true, permission: 'order.read', title: '订单详情', group: '店铺与订单' },
      },
      {
        path: 'sync-runs',
        name: 'sync-runs',
        component: () => import('@/views/tenant/SyncRunsView.vue'),
        meta: { tenant: true, permission: 'task.read', title: '同步任务', group: '店铺与订单' },
      },
      {
        path: 'service/tiktok-returns',
        name: 'tiktok-returns',
        component: () => import('@/views/tenant/TikTokReturnsView.vue'),
        meta: { tenant: true, permission: 'after_sales.read', title: 'TikTok 退款退货', group: '客服管理' },
      },
      {
        path: 'service/after-sales',
        name: 'after-sales',
        component: () => import('@/views/tenant/AfterSalesView.vue'),
        meta: { tenant: true, permission: 'after_sales.read', title: '售后处理', group: '客服管理' },
      },
      {
        path: 'members',
        name: 'members',
        component: () => import('@/views/tenant/MembersView.vue'),
        meta: { tenant: true, permission: 'member.read', title: '成员管理', group: '团队与设置' },
      },
      {
        path: 'roles',
        name: 'roles',
        component: () => import('@/views/tenant/RolesView.vue'),
        meta: { tenant: true, permission: 'role.manage', title: '角色权限', group: '团队与设置' },
      },
      {
        path: 'audit-logs',
        name: 'audit-logs',
        component: () => import('@/views/tenant/TenantLogsView.vue'),
        meta: { tenant: true, permission: 'audit.read', title: '操作日志', group: '团队与设置' },
      },
      {
        path: 'platform/overview',
        name: 'platform-overview',
        component: () => import('@/views/platform/PlatformOverviewView.vue'),
        meta: { platform: true, title: '控制台总览', group: '概览' },
      },
      {
        path: 'platform/tenants',
        name: 'platform-tenants',
        component: () => import('@/views/platform/PlatformTenantsView.vue'),
        meta: { platform: true, title: '租户管理', group: '客户业务' },
      },
      {
        path: 'platform/plans',
        redirect: { name: 'platform-system-config', query: { tab: 'plans' } },
        meta: { platform: true, title: '系统配置', group: '平台设置' },
      },
      {
        path: 'platform/instances',
        name: 'platform-instances',
        component: () => import('@/views/platform/PlatformInstancesView.vue'),
        meta: { platform: true, title: '实例与服务器', group: '基础设施与运维' },
      },
      {
        path: 'platform/monitoring',
        name: 'platform-monitoring',
        component: () => import('@/views/platform/PlatformMonitoringView.vue'),
        meta: { platform: true, title: '监控与同步', group: '基础设施与运维' },
      },
      {
        path: 'platform/operations',
        name: 'platform-operations',
        component: () => import('@/views/platform/PlatformOpsCenterView.vue'),
        meta: { platform: true, title: '发布与维护', group: '基础设施与运维' },
      },
      {
        path: 'platform/system-config',
        name: 'platform-system-config',
        component: () => import('@/views/platform/PlatformSystemConfigView.vue'),
        meta: { platform: true, title: '系统配置', group: '平台设置' },
      },
      {
        path: 'platform/channel-apps',
        redirect: { name: 'platform-system-config', query: { tab: 'channels' } },
        meta: { platform: true, title: '系统配置', group: '平台设置' },
      },
      {
        path: 'platform/system-settings',
        redirect: { name: 'platform-system-config', query: { tab: 'storage' } },
        meta: { platform: true, title: '系统配置', group: '平台设置' },
      },
      {
        path: 'platform/logs',
        name: 'platform-logs',
        component: () => import('@/views/platform/PlatformLogsView.vue'),
        meta: { platform: true, title: '审计与日志', group: '平台设置' },
      },
      {
        path: 'platform/audit-logs',
        redirect: { name: 'platform-logs', query: { tab: 'audit' } },
        meta: { platform: true, title: '审计与日志', group: '平台设置' },
      },
    ],
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/system/NotFoundView.vue'),
    meta: { public: true, title: '页面不存在' },
  },
]
