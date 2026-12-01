import type {
  SelectionConfirmPayload,
  SelectionPreview,
  SelectionPreviewPayload,
  SelectionReceipt,
  SelectionStatusResponse,
  SelectionTargetsResponse,
} from '@/types/selection.d.ts'
import { http } from '@/lib/http'

// 浏览器只调用同源 BFF；自研后端地址与令牌永远不会出现在前端。
export async function getSelectionTargets(): Promise<SelectionTargetsResponse> {
  return await http('/api/selection-bridge/targets')
}

export async function createSelectionPreview(
  payload: SelectionPreviewPayload
): Promise<SelectionPreview> {
  return await http('/api/selection-bridge/previews', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export async function confirmSelectionPreview(
  previewId: string,
  payload: SelectionConfirmPayload
): Promise<SelectionReceipt> {
  return await http(
    `/api/selection-bridge/previews/${encodeURIComponent(previewId)}/confirm`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  )
}

export async function getSelectionReceipt(actionId: string): Promise<SelectionReceipt> {
  return await http(`/api/selection-bridge/receipts/${encodeURIComponent(actionId)}`)
}

export async function querySelectionStatus(
  spaceId: string,
  itemIds: string[]
): Promise<SelectionStatusResponse> {
  return await http('/api/selection-bridge/status-query', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ space_id: spaceId, item_ids: itemIds }),
  })
}