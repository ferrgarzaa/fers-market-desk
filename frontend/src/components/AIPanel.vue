<script setup>
import { computed } from 'vue'
import { askAI, state } from '../store.js'
import { fmtBarET, fmtTimeET } from '../format.js'

const ai = computed(() => state.status?.ai)
const providerLabel = computed(() => {
  const a = ai.value
  if (!a) return { text: '…', cls: 'muted' }
  if (a.provider === 'none') return { text: 'AI UNAVAILABLE · no key', cls: 'down' }
  if (a.mocked) return { text: 'MOCK AI (tests)', cls: 'warn' }
  return { text: 'GEMINI LIVE', cls: 'up' }
})
const statusCls = (s) => ({ accepted: 'up', held: 'warn', skipped: 'muted', rejected: 'down', ai_error: 'down', fallback_sma: 'accent' }[s] || 'muted')
const pretty = (o) => JSON.stringify(o, null, 1)
</script>

<template>
  <section class="panel">
    <div class="panel-head">AI decisions · SMA proposes, AI confirms
      <span class="pill" :class="providerLabel.cls" data-testid="ai-provider">{{ providerLabel.text }}</span></div>
    <div class="panel-body">
      <div class="meta muted">
        text {{ ai?.text_model || '—' }} · live {{ ai?.live_model || '—' }} ·
        calls today {{ ai?.calls_today ?? 0 }}/{{ ai?.max_calls_per_day ?? '—' }} ·
        min conf {{ ai?.min_confidence }} · on failure: {{ ai?.fallback === 'sma' ? 'use SMA' : 'HOLD' }}
        <div v-if="ai?.setup_error" class="down">setup: {{ ai.setup_error }}</div>
        <div v-if="ai?.detail" class="down">{{ ai.detail }}</div>
      </div>
      <div class="row">
        <button :disabled="state.aiBusy" data-testid="ask-ai" @click="askAI(false)">Ask AI · {{ state.symbol }} (dry run)</button>
        <button class="active" :disabled="state.aiBusy" data-testid="ask-ai-act" @click="askAI(true)">Ask AI &amp; act</button>
      </div>
      <div v-if="!state.aiDecisions.length" class="muted small">No decisions yet. Each completed-candle SMA cross is sent here automatically; you can also ask now.</div>
      <div v-for="d in state.aiDecisions" :key="d.id" class="dec" data-testid="ai-decision">
        <div class="line1">
          <span class="muted">{{ fmtTimeET(d.time_ms) }}</span>
          <b>{{ d.symbol }}</b>
          <span class="muted">{{ d.trigger === 'sma_cross' ? 'SMA cross' : 'manual' }}</span>
          <span>proposed <b :class="d.proposed === 'BUY' ? 'up' : d.proposed === 'SELL' ? 'down' : 'muted'">{{ d.proposed }}</b></span>
          <span v-if="d.ai_action">→ AI <b>{{ d.ai_action }}</b> <span class="muted">{{ d.confidence != null ? (d.confidence * 100).toFixed(0) + '%' : '' }}</span></span>
          <span class="pill" :class="statusCls(d.status)">{{ d.status.toUpperCase() }}</span>
          <span v-if="d.mocked" class="pill warn">MOCK</span>
        </div>
        <div v-if="d.explanation" class="expl">“{{ d.explanation }}”</div>
        <div class="reason">
          <b :class="d.final_action === 'HOLD' ? 'warn' : 'up'">{{ d.final_action === 'HOLD' ? 'NO TRADE' : 'ACTION ' + d.final_action }}</b>
          <span class="muted"> · {{ d.reason }}</span>
          <span v-if="d.order_id"> · order #{{ d.order_id }} {{ d.order_status }}</span>
          <span v-else-if="d.final_action !== 'HOLD' && !d.executed" class="muted"> · dry run, not executed</span>
        </div>
        <div class="checks">
          <span v-for="c in d.checks" :key="c.name" class="chk" :class="c.ok ? 'up' : 'down'" :title="c.detail">{{ c.ok ? '✓' : '✗' }} {{ c.name }}</span>
          <span v-if="d.latency_ms" class="muted">{{ d.latency_ms }} ms · {{ d.model }}</span>
        </div>
        <details>
          <summary class="muted">context sent / raw answer</summary>
          <pre>{{ pretty(d.context) }}</pre>
          <pre v-if="d.raw_response">{{ d.raw_response }}</pre>
        </details>
      </div>
    </div>
  </section>
</template>

<style scoped>
.meta { font-size: 10px; margin-bottom: 6px; line-height: 1.4; }
.row { display: flex; gap: 6px; margin-bottom: 6px; }
.row button { flex: 1; }
.small { font-size: 11px; }
.dec { border: 1px solid var(--line); background: #191426; padding: 5px 6px; margin-bottom: 5px; font-size: 11px; }
.line1 { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.expl { margin: 4px 0; color: #e9d5ff; font-style: italic; }
.reason { margin: 2px 0; }
.checks { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 3px; font-size: 10px; }
.chk { border: 1px solid currentColor; padding: 0 3px; }
details summary { cursor: pointer; font-size: 10px; margin-top: 3px; }
pre { max-height: 160px; overflow: auto; font-size: 9px; background: var(--bg); padding: 4px; white-space: pre-wrap; word-break: break-all; }
</style>
