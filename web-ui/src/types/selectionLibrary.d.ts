export interface LibrarySpace {
  space_id: string
  name: string
}

export interface LibraryConfig {
  schema_version: string
  spaces: LibrarySpace[]
  deep_link_origin?: string | null
  workspace_deep_link?: string | null
}

export interface LibraryMediaEntry {
  asset_id: number | null
  position: number
  status: string
}

export interface LibraryItem {
  product_id: number
  source_item_id?: string | null
  link?: string | null
  title: string
  price_raw?: string | null
  price_amount?: string | null
  currency: string
  source_status: string
  disposition: string
  version: number
  last_seen_at?: string | null
  last_success_at?: string | null
  observation_count: number
  latest_observed_at?: string | null
  media_status: string
  media_cached_count: number
  media_total_count: number
  cover_status: string
  cover_asset_id?: number | null
  media: LibraryMediaEntry[]
  deep_link?: string | null
}

export interface LibraryPage {
  schema_version: string
  space_id: string
  items: LibraryItem[]
  total: number
  limit: number
  offset: number
  deep_link_origin?: string | null
}

export interface LibraryQuery {
  space_id: string
  disposition?: string
  q?: string
  min_price?: string
  max_price?: string
  sort_by?: 'last_seen_at' | 'price_amount' | 'id'
  sort_order?: 'asc' | 'desc'
  limit?: number
  offset?: number
}

export interface ConditionReportEvidence {
  asset_id: number
  position: number
}

export interface ConditionReport {
  schema_version: string
  space_id: string
  product_id: number
  status: string
  generated_at?: string | null
  report: Record<string, unknown> | null
  evidence: ConditionReportEvidence[]
  deep_link?: string | null
}