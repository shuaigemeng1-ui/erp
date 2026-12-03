export const AFTER_SALES_STATUS_LABELS: Record<string, string> = {
  pending_approval: '等待审批',
  approved: '审批通过',
  returned_for_revision: '退回修改',
  deleted: '已删除',
}

export function afterSalesStatusText(status?: string | null): string {
  if (!status) return '-'
  return AFTER_SALES_STATUS_LABELS[status] ?? status
}

export function afterSalesStatusTagType(
  status?: string | null,
): 'success' | 'warning' | 'danger' | 'info' {
  if (status === 'approved') return 'success'
  if (status === 'pending_approval') return 'warning'
  if (status === 'returned_for_revision') return 'danger'
  return 'info'
}

export const TIKTOK_RETURN_TYPE_LABELS: Record<string, string> = {
  REFUND: '仅退款',
  RETURN_AND_REFUND: '退货退款',
  REPLACEMENT: '换货',
  CANCEL: '买家取消',
}

export const TIKTOK_RETURN_STATUS_LABELS: Record<string, string> = {
  RETURN_OR_REFUND_REQUEST_PENDING: '待审核',
  REFUND_OR_RETURN_REQUEST_REJECT: '已拒绝',
  AWAITING_BUYER_SHIP: '待买家寄回',
  BUYER_SHIPPED_ITEM: '买家已寄回',
  REJECT_RECEIVE_PACKAGE: '拒收退件',
  RETURN_OR_REFUND_REQUEST_SUCCESS: '退款成功',
  RETURN_OR_REFUND_REQUEST_COMPLETE: '已完成',
  RETURN_OR_REFUND_REQUEST_CANCEL: '买家已取消',
  REPLACEMENT_REQUEST_PENDING: '换货待审核',
  REPLACEMENT_REQUEST_COMPLETE: '换货完成',
  REPLACEMENT_REQUEST_CANCEL: '换货已取消',
  CANCELLATION_REQUEST_PENDING: '取消待审核',
  CANCELLATION_REQUEST_SUCCESS: '取消成功',
  CANCELLATION_REQUEST_CANCEL: '已撤销取消',
  CANCELLATION_REQUEST_COMPLETE: '取消完成',
}

export function tiktokReturnTypeText(type?: string | null): string {
  if (!type) return '-'
  return TIKTOK_RETURN_TYPE_LABELS[type] ?? type
}

export function tiktokReturnStatusText(status?: string | null): string {
  if (!status) return '-'
  return TIKTOK_RETURN_STATUS_LABELS[status] ?? status
}

export function tiktokReturnStatusTagType(
  status?: string | null,
): 'success' | 'warning' | 'danger' | 'info' {
  const s = (status ?? '').toUpperCase()
  if (s.includes('PENDING') || s.includes('AWAITING') || s.includes('SHIPPED')) return 'warning'
  if (s.includes('COMPLETE') || s.includes('SUCCESS')) return 'success'
  if (s.includes('REJECT')) return 'danger'
  return 'info'
}
