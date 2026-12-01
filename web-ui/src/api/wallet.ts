import { http } from '@/lib/http'

export type FundingKind = 'recharge' | 'gift' | 'compensation' | 'correction'
export type WalletEntry = {
  id: string; kind: FundingKind | 'registration_gift' | 'ai_charge'; amount: string; balance_after: string
  created_at: string; reversed_entry_id: string | null; receipt?: string; reason?: string
}
export type Wallet = {
  balance: string; available: string; held: string; pending: string; version: number; registration_gift: 'granted' | 'exhausted' | 'not_applicable'
  entries: WalletEntry[]
}
export type WalletUser = { id: string; email: string; verified_at: string; balance: string }
export type FundingPreview = {
  id: string; user_id: string; email: string; kind: FundingKind; amount: string
  balance_before: string; balance_after: string; expires_at: number
  receipt: string | null; reason: string | null; reversed_entry_id: string | null
}

export const walletApi = {
  own: (offset = 0) => http<Wallet>('/api/wallet', { params: { offset } }),
  users: (offset = 0) => http<{ users: WalletUser[] }>('/api/admin/users', { params: { offset } }),
  user: (id: string, offset = 0) => http<Wallet>(
    '/api/admin/users/' + encodeURIComponent(id) + '/wallet', { params: { offset } },
  ),
  preview: (id: string, payload: object) => http<FundingPreview>(
    '/api/admin/users/' + encodeURIComponent(id) + '/funding/preview',
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) },
  ),
  confirm: (id: string) => http<WalletEntry>(
    '/api/admin/funding/' + encodeURIComponent(id) + '/confirm', { method: 'POST' },
  ),
}
