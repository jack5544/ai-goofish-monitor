<script setup lang="ts">
import { ref, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { ResultItem } from '@/types/result.d.ts'
import type { SelectionBusinessState } from '@/types/selection.d.ts'
import type { WatchTargetStatusItem } from '@/types/watchlist.d.ts'
import {
  Card,
  CardContent,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import Badge from '@/components/ui/badge/Badge.vue'
import { Button } from '@/components/ui/button'
import { ExternalLink, TrendingUp, TrendingDown, Info, User, Clock, CheckCircle2, XCircle, AlertCircle, EyeOff, Eye, Check, ShoppingBag, Loader2, Pause, Play, Radar } from 'lucide-vue-next'
import { formatDateTime } from '@/i18n'

interface Props {
  item: ResultItem
  selectable?: boolean
  selected?: boolean
  businessState?: SelectionBusinessState | null
  watchTarget?: WatchTargetStatusItem | null
  watchPending?: boolean
  watchError?: string | null
  watchEnabled?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  selectable: false,
  selected: false,
  businessState: null,
  watchTarget: null,
  watchPending: false,
  watchError: null,
  watchEnabled: false,
})
const emit = defineEmits<{
  (e: 'toggle-block', item: ResultItem): void
  (e: 'select', item: ResultItem): void
  (e: 'quick-import', item: ResultItem): void
  (e: 'track', item: ResultItem): void
  (e: 'pause-track', item: ResultItem): void
  (e: 'resume-track', item: ResultItem): void
}>()
const { t } = useI18n()

const info = props.item.商品信息
const seller = props.item.卖家信息
const ai = props.item.ai_analysis
const priceInsight = props.item.price_insight

const isRecommended = ai?.is_recommended === true
const recommendationStatus = computed(() => {
  if (ai?.is_recommended === true) return { label: t('results.card.strongRecommend'), color: 'bg-emerald-500', icon: CheckCircle2, text: 'text-emerald-600', bg: 'bg-emerald-50' }
  if (ai?.is_recommended === false) return { label: t('results.card.notRecommended'), color: 'bg-rose-500', icon: XCircle, text: 'text-rose-600', bg: 'bg-rose-50' }
  return { label: t('results.card.pending'), color: 'bg-amber-500', icon: AlertCircle, text: 'text-amber-600', bg: 'bg-amber-50' }
})

const imageUrl = info.商品图片列表?.[0] || info.商品主图链接 || ''
const crawlTime = props.item.爬取时间
  ? formatDateTime(props.item.爬取时间, { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
  : t('common.unknown')
const matchScore = ai?.value_score ?? 0
const isHidden = computed(() => props.item._effective_hidden === true || props.item._status === 'hidden')
const isRuleHidden = computed(() => props.item._hidden_reason === 'rule')
const canToggleBlock = computed(() => props.item._hidden_reason !== 'rule' && props.item._hidden_reason !== 'expired')
const hiddenLabel = computed(() => {
  if (props.item._hidden_reason === 'rule') return t('results.card.blacklisted')
  if (props.item._hidden_reason === 'expired') return t('results.card.expired')
  return t('results.card.hidden')
})

const businessBadge = computed(() => {
  const state = props.businessState
  if (!state || state === 'none') return null
  const styles: Record<Exclude<SelectionBusinessState, 'none'>, { label: string; className: string }> = {
    candidate: { label: t('selection.status.candidate'), className: 'bg-amber-500/90 text-white border-none' },
    tracking: { label: t('selection.status.tracking'), className: 'bg-emerald-500/90 text-white border-none' },
    paused: { label: t('selection.status.paused'), className: 'bg-slate-500/90 text-white border-none' },
    ignored: { label: t('selection.status.ignored'), className: 'bg-slate-400/90 text-white border-none' },
    unknown: { label: t('selection.status.unknown'), className: 'bg-white/80 text-slate-600 border-none' },
  }
  return styles[state]
})

const expanded = ref(false)
const localWatchStatus = computed(() => props.watchTarget?.status || 'none')
</script>

<template>
  <Card class="group flex flex-col h-full border-none shadow-glass hover:shadow-card-hover transition-all duration-300 rounded-2xl overflow-hidden bg-white/80 backdrop-blur-sm" :class="{ 'opacity-50': isHidden, 'ring-2 ring-primary ring-offset-2': selected }">
    <!-- Image Header -->
    <div class="relative aspect-[4/3] overflow-hidden">
      <div class="absolute inset-0 bg-slate-200 animate-pulse" v-if="!imageUrl"></div>
      <img
        v-else
        :src="imageUrl"
        :alt="info.商品标题"
        class="w-full h-full object-cover transition-transform duration-500 group-hover:scale-110"
        loading="lazy"
      />
      <!-- Hidden overlay -->
      <div v-if="isHidden" class="absolute inset-0 bg-black/30 flex items-center justify-center">
        <span class="text-white/80 text-xs font-semibold uppercase tracking-wider">{{ hiddenLabel }}</span>
      </div>
      <!-- Overlays -->
      <div class="absolute top-3 left-3 flex flex-wrap items-center gap-2">
        <button
          v-if="selectable && !isHidden"
          type="button"
          @click="emit('select', props.item)"
          :aria-pressed="selected"
          :aria-label="selected ? t('selection.card.deselect') : t('selection.card.select')"
          class="flex h-7 w-7 items-center justify-center rounded-full border shadow-sm backdrop-blur-md transition-colors"
          :class="selected ? 'border-primary bg-primary text-white' : 'border-white/70 bg-white/80 text-slate-500 hover:bg-white'"
        >
          <Check v-if="selected" class="h-4 w-4" />
        </button>
        <Badge v-if="isRecommended && !isHidden" variant="default" class="bg-emerald-500/90 backdrop-blur-md border-none shadow-sm">
          {{ t('results.card.curated') }}
        </Badge>
        <Badge v-if="isRuleHidden" variant="secondary" class="bg-slate-900/75 text-white border-none backdrop-blur-md shadow-sm">
          {{ t('results.card.blacklisted') }}
        </Badge>
        <Badge v-if="businessBadge" variant="secondary" class="backdrop-blur-md shadow-sm" :class="businessBadge.className">
          {{ businessBadge.label }}
        </Badge>
      </div>
      <div class="absolute top-3 right-3 flex gap-1.5">
        <button
          v-if="canToggleBlock"
          type="button"
          @click="emit('toggle-block', props.item)"
          :aria-label="isHidden ? t('results.card.unblock') : t('results.card.block')"
          class="flex rounded-full bg-white/30 p-1.5 text-white backdrop-blur-md border border-white/40 shadow-sm opacity-100 transition-opacity sm:opacity-0 sm:group-hover:opacity-100 sm:focus-visible:opacity-100 hover:bg-white/50"
        >
          <EyeOff v-if="!isHidden" class="w-4 h-4" />
          <Eye v-else class="w-4 h-4" />
        </button>
         <a
           :href="info.商品链接"
           target="_blank"
           rel="noopener noreferrer"
           :aria-label="t('results.card.detail')"
           class="flex rounded-full bg-white/30 p-1.5 text-white backdrop-blur-md border border-white/40 shadow-sm opacity-100 transition-opacity sm:opacity-0 sm:group-hover:opacity-100 sm:focus-visible:opacity-100"
         >
            <ExternalLink class="w-4 h-4" />
         </a>
      </div>
    </div>

    <CardHeader class="p-4 pb-2">
      <div class="flex justify-between items-start gap-3">
        <CardTitle class="text-base font-semibold text-slate-800 line-clamp-2 leading-snug flex-grow h-10">
          <a :href="info.商品链接" target="_blank" rel="noopener noreferrer" class="hover:text-primary transition-colors">
            {{ info.商品标题 }}
          </a>
        </CardTitle>
      </div>
      <div class="flex items-baseline gap-1 mt-2">
        <span class="text-2xl font-bold text-rose-600 tracking-tight">{{ info.当前售价 }}</span>
        <span v-if="info['商品原价']" class="text-xs text-slate-400 line-through mb-1">{{ info['商品原价'] }}</span>
      </div>
    </CardHeader>

    <CardContent class="p-4 pt-2 flex-grow">
      <!-- AI Insight Section -->
      <div class="rounded-xl p-3 border border-slate-100" :class="recommendationStatus.bg">
        <div class="flex items-center justify-between mb-2">
          <div class="flex items-center gap-2">
            <component :is="recommendationStatus.icon" class="w-4 h-4" :class="recommendationStatus.text" />
            <span class="text-sm font-bold" :class="recommendationStatus.text">{{ recommendationStatus.label }}</span>
          </div>
          <div class="flex items-center gap-1">
             <span class="text-[10px] font-medium uppercase tracking-wider text-slate-400">AI Match</span>
             <span class="text-sm font-black" :class="recommendationStatus.text">{{ matchScore }}%</span>
          </div>
        </div>
        
        <div class="w-full h-1.5 bg-white/50 rounded-full overflow-hidden mb-3">
          <div 
            class="h-full transition-all duration-1000 ease-out rounded-full" 
            :class="recommendationStatus.color"
            :style="{ width: `${matchScore}%` }"
          ></div>
        </div>

        <p class="text-xs leading-relaxed text-slate-600" :class="{ 'line-clamp-2': !expanded }">
           {{ ai?.reason || t('results.card.analyzing') }}
        </p>
        
        <button
          type="button"
          v-if="ai?.reason && ai.reason.length > 50"
          @click="expanded = !expanded" 
          class="mt-1 text-[10px] font-bold uppercase text-primary/70 hover:text-primary transition-colors flex items-center gap-1"
        >
          {{ expanded ? t('results.card.collapse') : t('results.card.expand') }}
          <Info class="w-3 h-3" />
        </button>
      </div>

      <!-- Price Stats Grid -->
      <div v-if="priceInsight?.observation_count" class="mt-4 grid grid-cols-2 gap-3">
        <div class="bg-slate-50/50 p-2.5 rounded-xl border border-slate-100/50 group/stat">
          <div class="flex items-center gap-1.5 text-[10px] font-medium text-slate-400 mb-1">
            <TrendingUp class="w-3 h-3" /> {{ t('results.card.marketAvg') }}
          </div>
          <div class="text-sm font-bold text-slate-700">
            {{ priceInsight.market_avg_price ? `¥${priceInsight.market_avg_price}` : '—' }}
          </div>
        </div>
        <div class="bg-slate-50/50 p-2.5 rounded-xl border border-slate-100/50">
          <div class="flex items-center gap-1.5 text-[10px] font-medium text-slate-400 mb-1">
            <TrendingDown class="w-3 h-3" /> {{ t('results.card.historicalLow') }}
          </div>
          <div class="text-sm font-bold text-slate-700">
            {{ priceInsight.min_price ? `¥${priceInsight.min_price}` : '—' }}
          </div>
        </div>
      </div>
    </CardContent>

    <div
      v-if="!isHidden && (watchEnabled || localWatchStatus !== 'none')"
      class="px-4 pb-3"
    >
      <Button
        v-if="localWatchStatus === 'tracking'"
        type="button"
        size="sm"
        variant="outline"
        class="w-full border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100 hover:text-emerald-800"
        :disabled="watchPending"
        :aria-busy="watchPending"
        @click="emit('pause-track', props.item)"
      >
        <Loader2 v-if="watchPending" class="animate-spin" />
        <Pause v-else />
        {{ watchPending ? t('watchTargets.card.updating') : t('watchTargets.card.tracking') }}
      </Button>
      <Button
        v-else-if="localWatchStatus === 'paused'"
        type="button"
        size="sm"
        variant="secondary"
        class="w-full"
        :disabled="watchPending"
        :aria-busy="watchPending"
        @click="emit('resume-track', props.item)"
      >
        <Loader2 v-if="watchPending" class="animate-spin" />
        <Play v-else />
        {{ watchPending ? t('watchTargets.card.updating') : t('watchTargets.card.resume') }}
      </Button>
      <Button
        v-else
        type="button"
        size="sm"
        variant="outline"
        class="w-full"
        :disabled="watchPending"
        :aria-busy="watchPending"
        @click="emit('track', props.item)"
      >
        <Loader2 v-if="watchPending" class="animate-spin" />
        <Radar v-else />
        {{ watchPending ? t('watchTargets.card.adding') : t('watchTargets.card.add') }}
      </Button>
      <p v-if="watchError" class="mt-2 text-xs leading-5 text-rose-600" role="alert">
        {{ watchError }}
      </p>
    </div>

    <CardFooter class="px-4 py-3 bg-slate-50/30 border-t border-slate-100/60 flex items-center justify-between text-[10px]">
      <div class="flex items-center gap-3 text-slate-400">
        <div class="flex items-center gap-1">
          <User class="w-3 h-3" />
          <span class="truncate max-w-[60px]">{{ seller.卖家昵称 || info.卖家昵称 || t('results.card.anonymous') }}</span>
        </div>
        <div class="flex items-center gap-1">
          <Clock class="w-3 h-3" />
          <span>{{ crawlTime }}</span>
        </div>
      </div>
      <div class="flex items-center gap-3">
        <button
          v-if="selectable && !isHidden"
          type="button"
          @click="emit('quick-import', props.item)"
          class="flex items-center gap-1 rounded-full px-2 py-1 font-bold text-slate-600 transition-colors hover:bg-primary/10 hover:text-primary"
        >
          <ShoppingBag class="w-3 h-3" /> {{ t('selection.card.quickImport') }}
        </button>
        <a :href="info.商品链接" target="_blank" rel="noopener noreferrer" class="flex items-center gap-1 text-primary font-bold hover:gap-1.5 transition-all">
          {{ t('results.card.detail') }} <ExternalLink class="w-3 h-3" />
        </a>
      </div>
    </CardFooter>
  </Card>
</template>
