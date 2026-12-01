import { http } from '@/lib/http'
import type {
  WatchTargetRecord,
  WatchTargetStatus,
  WatchTargetStatusResponse,
} from '@/types/watchlist.d.ts'

export async function getWatchTargetStatuses(itemIds: string[]): Promise<WatchTargetStatusResponse> {
  return await http('/api/watchlist/targets/status', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ item_ids: itemIds }),
  })
}

export async function addWatchTarget(resultSet: string, itemId: string): Promise<{ created: boolean; target: WatchTargetRecord }> {
  return await http('/api/watchlist/targets', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ result_set: resultSet, item_id: itemId }),
  })
}

export async function updateWatchTarget(targetId: number, status: Exclude<WatchTargetStatus, 'none'>): Promise<{ target: WatchTargetRecord }> {
  return await http(`/api/watchlist/targets/${targetId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ status }),
  })
}
