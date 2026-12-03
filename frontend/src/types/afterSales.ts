import type { Decimal, EntityId } from './common'
import type { OrderItemDetail } from './sales'

export type AfterSalesStatus =
  | 'pending_approval'
  | 'approved'
  | 'returned_for_revision'
  | 'deleted'

export interface AfterSalesItemInput {
  source_type: 'order_item' | 'catalog_sku'
  order_item_id?: EntityId | null
  sku_id?: EntityId | null
  quantity: number
}

export interface AfterSalesTicketUpsertPayload {
  include_refund: boolean
  include_reship: boolean
  include_return: boolean
  refund_amount: number | string
  refund_reason: string
  reship_follow_order: boolean
  reship_stock_place_id?: EntityId | null
  reship_shipping_method: string
  reship_recipient_name: string
  reship_recipient_phone: string
  reship_address: string
  reship_items: AfterSalesItemInput[]
  return_stock_place_id?: EntityId | null
  return_tracking_number: string
  return_items: AfterSalesItemInput[]
  remark: string
}

export interface AfterSalesTicketItem {
  id: EntityId
  ticket_id: EntityId
  item_role: 'reship' | 'return' | string
  source_type: 'order_item' | 'catalog_sku' | string
  order_item_id?: EntityId | null
  product_id?: EntityId | null
  sku_id?: EntityId | null
  sku_code: string
  item_name: string
  sku_name: string
  image_url: string
  quantity: number
}

export interface AfterSalesTicket {
  id: EntityId
  ticket_no: string
  order_id: EntityId
  store_id: EntityId
  store_name: string
  external_order_no: string
  channel: string
  include_refund: boolean
  include_reship: boolean
  include_return: boolean
  status: AfterSalesStatus | string
  currency: string
  order_paid_amount: Decimal
  refund_amount: Decimal
  refund_reason: string
  reship_follow_order: boolean
  reship_stock_place_id?: EntityId | null
  reship_stock_place_name: string
  reship_shipping_method: string
  reship_recipient_name: string
  reship_recipient_phone: string
  reship_address: string
  return_stock_place_id?: EntityId | null
  return_stock_place_name: string
  return_tracking_number: string
  remark: string
  submitted_by: EntityId
  submitted_by_name: string
  submitted_at?: string | null
  reviewed_by?: EntityId | null
  reviewed_by_name: string
  reviewed_at?: string | null
  review_note: string
  created_at?: string | null
  updated_at?: string | null
  reship_items: AfterSalesTicketItem[]
  return_items: AfterSalesTicketItem[]
}

export interface AfterSalesStockPlace {
  id: EntityId
  code: string
  name: string
  is_default: boolean
}

export interface AfterSalesOrderContext {
  order_id: EntityId
  store_id: EntityId
  store_name: string
  external_order_no: string
  channel: string
  status: string
  currency: string
  order_paid_amount: Decimal
  allocated_refund_amount: Decimal
  remaining_refundable_amount: Decimal
  default_shipping_method: string
  default_recipient_name: string
  default_recipient_phone: string
  default_address: string
  order_items: OrderItemDetail[]
  stock_places: AfterSalesStockPlace[]
}

export interface CatalogSkuOption {
  sku_id: EntityId
  product_id: EntityId
  sku_code: string
  product_name: string
  sku_name: string
  image_url: string
}

export interface TikTokReturnOrder {
  id: EntityId
  store_id: EntityId
  store_name: string
  record_kind: 'return' | 'cancellation' | string
  external_return_id: string
  external_order_no: string
  order_id?: EntityId | null
  return_type: string
  return_status: string
  role: string
  return_reason: string
  return_reason_text: string
  currency: string
  refund_subtotal: Decimal
  refund_shipping_fee: Decimal
  refund_tax: Decimal
  refund_total: Decimal
  return_tracking_number: string
  return_provider_name: string
  return_method: string
  is_quick_refund: boolean
  line_items_json: Array<Record<string, unknown>>
  platform_created_at?: string | null
  platform_updated_at?: string | null
  synced_at?: string | null
}

export interface TikTokReturnSyncResult {
  synced_returns: number
  synced_cancellations: number
  stores: number
  errors: string[]
}

export interface TikTokRejectReason {
  name: string
  text: string
}
