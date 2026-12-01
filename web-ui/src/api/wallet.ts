import type { TaskRunSummary } from '@/api/tasks'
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
export type WalletUser = {
  id: string; email: string; verified_at: string; state: 'verified'
  balance: string; available: string; held: string; task_count: number
}
export type FundingPreview = {
  id: string; user_id: string; email: string; kind: FundingKind; amount: string
  balance_before: string; balance_after: string; expires_at: number
  receipt: string | null; reason: string | null; reversed_entry_id: string | null
}


type SupportTask = {
  id: number; task_name: string; keyword: string; decision_mode: string; cron: string | null
  enabled: boolean; is_running: boolean; max_pages: number
  analyze_images: boolean; visual_filter_enabled: boolean; require_exact_title: boolean
}

export type AdminUserSupport = {
  wallet: Omit<Wallet, 'entries'>
  tasks: SupportTask[]
  generation_jobs: { id: string; state: string; error_code: string | null; operation_id: string | null; settlement_state: string | null }[]
}

export type AdminTaskSupport = {
  task: SupportTask
  summary: TaskRunSummary
  operations: {
    id: string; purpose: string; state: string; provider_host: string; model: string; item_id: string | null
    charged: string; held: string; supplier_known: string; unknown_attempts: number; resolution: string | null
    attempts: {
      id: string; protocol: string; http_status: number | null; error_kind: string | null; risk_code: string | null
      request_ref: string | null; supplier_cost: string | null; input_tokens: number | null; output_tokens: number | null
    }[]
  }[]
}

export const walletApi = {
  own: (offset = 0) => http<Wallet>('/api/wallet', { params: { offset } }),
  users: (offset = 0) => http<{ users: WalletUser[] }>('/api/admin/users', { params: { offset } }),
  user: (id: string, offset = 0) => http<Wallet>(
    '/api/admin/users/' + encodeURIComponent(id) + '/wallet', { params: { offset } },
  ),
  userSupport: (id: string, offset = 0) => http<AdminUserSupport>(
    '/api/admin/users/' + encodeURIComponent(id) + '/support', { params: { offset } },
  ),
  taskSupport: (id: string, taskId: number, runId?: string, offset = 0) => http<AdminTaskSupport>(
    '/api/admin/users/' + encodeURIComponent(id) + '/support/tasks/' + taskId, { params: { run_id: runId, offset } },
  ),
  preview: (id: string, payload: object) => http<FundingPreview>(
    '/api/admin/users/' + encodeURIComponent(id) + '/funding/preview',
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) },
  ),
  confirm: (id: string) => http<WalletEntry>(
    '/api/admin/funding/' + encodeURIComponent(id) + '/confirm', { method: 'POST' },
  ),
}
