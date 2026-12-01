export interface SelectionKeyword {
  keyword_id: string
  name: string
}

export interface SelectionProfile {
  profile_id: string
  name: string
  version: number
  keywords: SelectionKeyword[]
}

export interface SelectionSpace {
  space_id: string
  name: string
  profiles: SelectionProfile[]
}

export interface SelectionTargetsResponse {
  schema_version: string
  spaces: SelectionSpace[]
  deep_link_origin?: string | null
}

export interface SelectionTarget {
  space_id: string
  profile_id: string
  keyword_id: string
  expected_profile_version: number
}

export interface SelectionPreviewRow {
  row_key: string
  item_id: string
  valid: boolean
  reason: string | null
}

export interface SelectionPreviewCounts {
  total: number
  valid: number
  invalid: number
}

export interface SelectionPreview {
  schema_version: string
  preview_id: string
  preview_hash: string
  expires_at: string
  target: SelectionTarget
  counts: SelectionPreviewCounts
  rows: SelectionPreviewRow[]
}

export interface SelectionReceiptItem {
  row_key: string
  source_item_id: string
  product_id?: string | null
  outcome?: string | null
  rejected_reason?: string | null
  [key: string]: unknown
}

export interface SelectionReceipt {
  schema_version: string
  action_id: string
  preview_id: string
  committed_at: string
  target: SelectionTarget
  counts: Record<string, number>
  items: SelectionReceiptItem[]
}

export type SelectionBusinessState =
  | 'candidate'
  | 'tracking'
  | 'paused'
  | 'ignored'
  | 'none'
  | 'unknown'

export interface SelectionStatusItem {
  item_id: string
  state: SelectionBusinessState
  product_id: string | null
  relation_version: number | null
}

export interface SelectionStatusResponse {
  schema_version: string
  space_id: string
  checked_at: string
  items: SelectionStatusItem[]
}

export interface SelectionPreviewPayload {
  result_set: string
  query: {
    ai_recommended_only: boolean
    keyword_recommended_only: boolean
    exact_title_only?: boolean
    sort_by: 'crawl_time' | 'publish_time' | 'price' | 'keyword_hit_count'
    sort_order: 'asc' | 'desc'
    page: number
    limit: number
  }
  selected: Array<{ item_id: string; display_fingerprint: string }>
  target: SelectionTarget
  request_id: string
}

export interface SelectionConfirmPayload {
  client_action_id: string
  preview_hash: string
  row_keys: string[]
  target: SelectionTarget
}

/** 本地待核对记录：只保存非秘密标识，不保存商品正文或令牌。 */
export interface PendingSelectionAction {
  actionId: string
  previewId: string
  previewHash: string
  target: SelectionTarget
  rowKeys: string[]
  createdAt: string
}