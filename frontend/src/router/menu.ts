import type { Component } from 'vue'
import {
  Box,
  DataBoard,
  DataLine,
  Document,
  Finished,
  Goods,
  Key,
  Link,
  Monitor,
  OfficeBuilding,
  Service,
  SetUp,
  Shop,
  Tickets,
  Timer,
  User,
} from '@element-plus/icons-vue'

export interface MenuItem {
  path: string
  title: string
  icon: Component
  permission?: string
  permissions?: string[]
  children?: MenuItem[]
}

export interface MenuGroup {
  title: string
  items: MenuItem[]
}

/** 租户内分组菜单：按 bootstrap 返回的有效权限过滤。 */
export const tenantMenuGroups: MenuGroup[] = [
  {
    title: '商品与库存',
    items: [
      { path: '/products', title: '商品管理', icon: Goods, permission: 'catalog.product.read' },
      { path: '/inventory', title: '库存管理', icon: Box, permission: 'inventory.read' },
    ],
  },
  {
    title: '店铺与订单',
    items: [
      { path: '/stores', title: '店铺连接', icon: Shop, permission: 'store.read' },
      { path: '/listings', title: '在线商品', icon: Link, permission: 'channel.listing.read' },
      { path: '/orders', title: '订单管理', icon: Tickets, permission: 'order.read' },
      { path: '/sync-runs', title: '同步任务', icon: Timer, permission: 'task.read' },
    ],
  },
  {
    title: '客服管理',
    items: [
      { path: '/service/tiktok-returns', title: 'TikTok 退款退货', icon: Service, permission: 'after_sales.read' },
      { path: '/service/after-sales', title: '售后处理', icon: Finished, permission: 'after_sales.read' },
    ],
  },
  {
    title: '团队与设置',
    items: [
      { path: '/settings/products', title: '基础设置', icon: SetUp, permission: 'catalog.product.read' },
      { path: '/members', title: '成员管理', icon: User, permission: 'member.read' },
      { path: '/roles', title: '角色权限', icon: Key, permission: 'role.manage' },
      { path: '/audit-logs', title: '操作日志', icon: Document, permission: 'audit.read' },
    ],
  },
]

/** 平台管理分组菜单：仅平台管理员 / 运维可见（后端独立校验）。 */
export const platformMenuGroups: MenuGroup[] = [
  {
    title: '概览',
    items: [{ path: '/platform/overview', title: '控制台总览', icon: DataBoard }],
  },
  {
    title: '客户业务',
    items: [{ path: '/platform/tenants', title: '租户管理', icon: OfficeBuilding }],
  },
  {
    title: '基础设施与运维',
    items: [
      { path: '/platform/instances', title: '实例与服务器', icon: Monitor },
      { path: '/platform/monitoring', title: '监控与同步', icon: DataLine },
      { path: '/platform/operations', title: '发布与维护', icon: Tickets },
    ],
  },
  {
    title: '平台设置',
    items: [
      { path: '/platform/system-config', title: '系统配置', icon: SetUp },
      { path: '/platform/logs', title: '审计与日志', icon: Document },
    ],
  },
]

export const tenantMenuItems: MenuItem[] = tenantMenuGroups.flatMap((group) => group.items)
export const platformMenuItems: MenuItem[] = platformMenuGroups.flatMap((group) => group.items)
