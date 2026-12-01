import type {
  ConditionReport,
  LibraryConfig,
  LibraryPage,
  LibraryQuery,
} from '@/types/selectionLibrary.d.ts'
import { http } from '@/lib/http'

// 浏览器只调用同源只读 BFF；自研地址与令牌只存在于服务端。
export async function getLibraryConfig(): Promise<LibraryConfig> {
  return await http('/api/selection-library/config')
}

export async function getLibraryPage(query: LibraryQuery): Promise<LibraryPage> {
  return await http('/api/selection-library/library', {
    params: {
      space_id: query.space_id,
      disposition: query.disposition,
      q: query.q,
      min_price: query.min_price,
      max_price: query.max_price,
      sort_by: query.sort_by,
      sort_order: query.sort_order,
      limit: query.limit,
      offset: query.offset,
    },
  })
}

export async function getConditionReport(
  spaceId: string,
  productId: number | string
): Promise<ConditionReport> {
  return await http(
    `/api/selection-library/products/${encodeURIComponent(String(productId))}/condition-report`,
    { params: { space_id: spaceId } }
  )
}

export function mediaAssetUrl(assetId: number): string {
  return `/api/selection-library/media/${encodeURIComponent(String(assetId))}`
}