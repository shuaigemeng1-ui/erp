import { http, requestPage } from './http'
import { segment, tenantPath } from './paths'
import type {
  AfterSalesOrderContext,
  AfterSalesTicket,
  AfterSalesTicketUpsertPayload,
  CatalogSkuOption,
  EntityId,
  PageParams,
  PagedData,
  QueryParams,
  TikTokRejectReason,
  TikTokReturnOrder,
  TikTokReturnSyncResult,
} from '@/types'

export interface AfterSalesQuery extends PageParams {
  order_id?: EntityId
  status?: string
  service_type?: string
  q?: string
}

export interface TikTokReturnQuery extends PageParams {
  store_id?: EntityId
  record_kind?: string
  return_type?: string
  return_status?: string
  q?: string
}

export const afterSalesApi = {
  // ---------------- 订单售后处理工单 ----------------
  orderContext(tenantId: EntityId, orderId: EntityId): Promise<AfterSalesOrderContext> {
    return http.get<AfterSalesOrderContext>(
      tenantPath(tenantId, `/customer-service/orders/${segment(orderId)}/context`),
    )
  },

  searchCatalogSkus(tenantId: EntityId, q = '', limit = 30): Promise<CatalogSkuOption[]> {
    return http.get<CatalogSkuOption[]>(
      tenantPath(tenantId, '/customer-service/catalog-skus'),
      { q, limit },
      { silent: true },
    )
  },

  tickets(tenantId: EntityId, query: AfterSalesQuery = {}): Promise<PagedData<AfterSalesTicket>> {
    return requestPage<AfterSalesTicket>(
      tenantPath(tenantId, '/customer-service/after-sales'),
      query as QueryParams,
    )
  },

  ticket(tenantId: EntityId, ticketId: EntityId): Promise<AfterSalesTicket> {
    return http.get<AfterSalesTicket>(
      tenantPath(tenantId, `/customer-service/after-sales/${segment(ticketId)}`),
    )
  },

  createOrderTicket(
    tenantId: EntityId,
    orderId: EntityId,
    payload: AfterSalesTicketUpsertPayload,
  ): Promise<AfterSalesTicket> {
    return http.post<AfterSalesTicket>(
      tenantPath(tenantId, `/customer-service/orders/${segment(orderId)}/after-sales`),
      payload,
    )
  },

  resubmitTicket(
    tenantId: EntityId,
    ticketId: EntityId,
    payload: AfterSalesTicketUpsertPayload,
  ): Promise<AfterSalesTicket> {
    return http.put<AfterSalesTicket>(
      tenantPath(tenantId, `/customer-service/after-sales/${segment(ticketId)}`),
      payload,
    )
  },

  approveTicket(tenantId: EntityId, ticketId: EntityId, reviewNote = ''): Promise<AfterSalesTicket> {
    return http.post<AfterSalesTicket>(
      tenantPath(tenantId, `/customer-service/after-sales/${segment(ticketId)}/approve`),
      { review_note: reviewNote },
    )
  },

  returnTicket(tenantId: EntityId, ticketId: EntityId, reviewNote: string): Promise<AfterSalesTicket> {
    return http.post<AfterSalesTicket>(
      tenantPath(tenantId, `/customer-service/after-sales/${segment(ticketId)}/return`),
      { review_note: reviewNote },
    )
  },

  deleteTicket(tenantId: EntityId, ticketId: EntityId): Promise<{ deleted: boolean; id: string }> {
    return http.delete<{ deleted: boolean; id: string }>(
      tenantPath(tenantId, `/customer-service/after-sales/${segment(ticketId)}`),
    )
  },

  // ---------------- TikTok 退款退货 ----------------
  tiktokReturns(
    tenantId: EntityId,
    query: TikTokReturnQuery = {},
  ): Promise<PagedData<TikTokReturnOrder>> {
    return requestPage<TikTokReturnOrder>(
      tenantPath(tenantId, '/customer-service/tiktok-returns'),
      query as QueryParams,
    )
  },

  syncTikTokReturns(tenantId: EntityId, storeId?: EntityId): Promise<TikTokReturnSyncResult> {
    return http.post<TikTokReturnSyncResult>(
      tenantPath(tenantId, '/customer-service/tiktok-returns/sync'),
      storeId ? { store_id: storeId } : {},
    )
  },

  tiktokReturnRecords(
    tenantId: EntityId,
    recordId: EntityId,
  ): Promise<{ records: Array<Record<string, unknown>> }> {
    return http.get<{ records: Array<Record<string, unknown>> }>(
      tenantPath(tenantId, `/customer-service/tiktok-returns/${segment(recordId)}/records`),
    )
  },

  tiktokRejectReasons(
    tenantId: EntityId,
    recordId: EntityId,
    decision: string,
  ): Promise<TikTokRejectReason[]> {
    return http.get<TikTokRejectReason[]>(
      tenantPath(tenantId, `/customer-service/tiktok-returns/${segment(recordId)}/reject-reasons`),
      { decision },
      { silent: true },
    )
  },

  approveTikTokReturn(
    tenantId: EntityId,
    recordId: EntityId,
    payload: { decision: string; buyer_keep_item?: boolean },
  ): Promise<TikTokReturnOrder> {
    return http.post<TikTokReturnOrder>(
      tenantPath(tenantId, `/customer-service/tiktok-returns/${segment(recordId)}/approve`),
      payload,
    )
  },

  rejectTikTokReturn(
    tenantId: EntityId,
    recordId: EntityId,
    payload: { decision: string; reject_reason: string; comment?: string },
  ): Promise<TikTokReturnOrder> {
    return http.post<TikTokReturnOrder>(
      tenantPath(tenantId, `/customer-service/tiktok-returns/${segment(recordId)}/reject`),
      payload,
    )
  },
}
