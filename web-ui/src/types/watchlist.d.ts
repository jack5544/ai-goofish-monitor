export type WatchTargetStatus = 'none' | 'tracking' | 'paused'

export interface WatchTargetStatusItem {
  item_id: string
  target_id: number | null
  status: WatchTargetStatus
  updated_at: string | null
}

export interface WatchTargetStatusResponse {
  items: WatchTargetStatusItem[]
}

export interface WatchTargetRecord {
  id: number
  space_id: string
  product_id: string
  source_item_id: string
  link: string
  status: Exclude<WatchTargetStatus, 'none'>
  tracking_interval_hours: number
  source_result_filename: string | null
  created_source: string
  created_at: string
  updated_at: string
}
