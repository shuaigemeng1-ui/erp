import type { Decimal, EntityId } from './common'

export interface OrderItem {
  id: EntityId
  external_item_id?: string | null
  external_sku_id?: string | null
  sku_id?: EntityId | null
  sku_code?: string | null
  product_name?: string | null
  quantity: Decimal
  unit_price?: Decimal | null
  discount_amount?: Decimal | null
  item_status?: string | null
  mapping_status?: string | null
}

export interface OrderStatusHistory {
  id: EntityId
  from_status?: string | null
  to_status: string
  platform_status?: string | null
  source?: string | null
  changed_at?: string
}

export interface OrderStockEffect {
  id: EntityId
  order_item_id: EntityId
  sku_id?: EntityId | null
  sku_code?: string | null
  stock_place_id: EntityId
  applied_quantity: Decimal
  target_quantity: Decimal
  status: string
  last_task_id?: EntityId | null
}

export interface Order {
  id: EntityId
  store_id: EntityId
  store_name?: string
  channel: string
  external_order_no: string
  status: string
  platform_status?: string | null
  currency: string
  total_amount: Decimal
  buyer_name?: string | null
  placed_at?: string | null
  abnormal_reason?: string | null
  created_at?: string
}

export interface OrderDetail extends Order {
  items: OrderItem[]
  status_history: OrderStatusHistory[]
  stock_effects: OrderStockEffect[]
  raw?: Record<string, unknown> | null
}

export interface OrderSummary extends Order {
  commerce_platform?: string
  order_type?: string
  fulfillment_type?: string
  delivery_type?: string
  payment_method_name?: string
  is_cod?: boolean | null
  is_sample_order?: boolean | null
  is_on_hold_order?: boolean | null
  buyer_message?: string
  paid_at?: string | null
  rts_at?: string | null
  rts_sla_at?: string | null
  tts_sla_at?: string | null
  collection_due_at?: string | null
  delivery_sla_at?: string | null
  cancel_sla_at?: string | null
  item_count: number
  history_count: number
  stock_effect_count: number
}

export interface OrderItemDetail extends OrderItem {
  platform_sku_id?: string
  item_name?: string
  sku_name?: string
  seller_sku?: string
  sku_image?: string
  original_price?: Decimal | null
  package_id?: string
  package_status?: string
  tracking_number?: string
  shipping_provider_name?: string
  is_gift?: boolean
}

export interface OrderFulfillment {
  buyer: {
    name: string
    email: string
    message: string
  }
  recipient: {
    name: string
    phone_number: string
    full_address: string
    address_lines: string[]
    post_town: string
    region_code: string
    postal_code: string
    district_summary: string
  }
  shipping: {
    fulfillment_type: string
    delivery_type: string
    delivery_option_name: string
    shipping_type: string
    shipping_provider: string
    tracking_number: string
    warehouse_id: string
    package_ids: string[]
    paid_at?: string | null
    rts_at?: string | null
    rts_sla_at?: string | null
    tts_sla_at?: string | null
    collection_due_at?: string | null
    delivery_sla_at?: string | null
    cancel_sla_at?: string | null
  }
}

export interface OrderPaymentLine {
  key: string
  label: string
  category: string
  amount: Decimal | string
}

export interface OrderPayment {
  currency: string
  total_amount: Decimal
  payment_method_name: string
  payment_card_type: string
  is_cod?: boolean | null
  paid_at?: string | null
  breakdown: OrderPaymentLine[]
}

export interface OrderStockEffectDetail extends OrderStockEffect {
  product_name?: string
  stock_place_name?: string
}

export interface OrderRawPayload {
  raw_id?: EntityId | null
  channel: string
  fetched_at?: string | null
  payload: Record<string, unknown>
}
