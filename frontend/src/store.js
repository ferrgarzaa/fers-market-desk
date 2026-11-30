// Shared reactive state + the single browser<->backend WebSocket.
import { reactive } from 'vue'

export const state = reactive({
  connected: false,          // browser <-> backend WebSocket
  symbol: 'BTC-USD',
  interval: '1m',
  symbols: [],
  intervals: ['1m', '5m', '15m'],
  status: null,              // latest server status message
  ticks: {},                 // symbol -> { price, source_time_ms, received_ms, dir, flash, ... }
  events: [],                // feed events (newest first)
  observations: [],          // recent stored observations for the selected symbol
  replay: { active: false, index: 0, count: 0, done: false },
  now: Date.now(),
  // Part 4.2
  toasts: [],                // recent simulated orders/fills shown as pop-ups
  backtest: null,            // last backtest result
  backtestBusy: false,
  backtestError: '',
  // Part 4.3
  aiDecisions: [],           // newest first
  aiBusy: false,
  chat: [],                  // assistant conversation: {who: user|ai|system, kind, text, model, mocked, img}
  chatBusy: false,
  voice: { state: 'off', error: '', model: '', mocked: false, listening: false, speaking: false, muted: false },
})

export const chartApi = { capture: null }   // ChartPanel registers a screenshot function here

export function pushChat(m) {
  state.chat.push({ t: Date.now(), ...m })
  if (state.chat.length > 200) state.chat.splice(0, state.chat.length - 200)
}

function toast(kind, text) {
  const id = Math.random()
  state.toasts.push({ id, kind, text })
  setTimeout(() => { state.toasts = state.toasts.filter((t) => t.id !== id) }, 6000)
}

const chartListeners = new Set()
export function onChartMessage(fn) {
  chartListeners.add(fn)
  return () => chartListeners.delete(fn)
}

let ws = null
let retry = 0

export function send(msg) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg))
}

export function connect() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  ws = new WebSocket(`${proto}://${location.host}/ws`)
  ws.onopen = () => {
    state.connected = true
    retry = 0
    send({ action: 'subscribe', symbol: state.symbol, interval: state.interval })
  }
  ws.onclose = () => {
    state.connected = false
    setTimeout(connect, Math.min(1000 * 2 ** retry++, 10000))
  }
  ws.onmessage = (e) => handle(JSON.parse(e.data))
}

function updateTick(t) {
  const prev = state.ticks[t.symbol]
  let dir = prev?.dir || 'flat'
  if (prev && t.price > prev.price) dir = 'up'
  else if (prev && t.price < prev.price) dir = 'down'
  const changed = !prev || prev.price !== t.price
  state.ticks[t.symbol] = { ...t, dir, flash: (prev?.flash || 0) + (changed ? 1 : 0) }
}

function handle(m) {
  switch (m.type) {
    case 'status':
      state.status = m.status
      state.symbols = m.status.symbols
      state.intervals = m.status.intervals
      for (const [sym, t] of Object.entries(m.status.last_tick || {})) {
        if (!state.ticks[sym]) updateTick(t)
      }
      break
    case 'tick':
      updateTick(m.tick)
      break
    case 'feed_event':
      state.events.unshift(m.event)
      state.events.splice(60)
      break
    case 'events':
      state.events = m.events
      break
    case 'observations':
      state.observations = m.rows
      break
    case 'replay_start':
      state.replay = { active: true, index: 0, count: m.count, done: false }
      break
    case 'replay_candle':
      state.replay.index = m.index + 1
      break
    case 'replay_done':
      state.replay.done = true
      break
    case 'snapshot':
      state.replay = { active: false, index: 0, count: 0, done: false }
      break
    case 'order':
      if (m.order.status === 'skipped') toast('skip', `SIGNAL ${m.order.side} ${m.order.symbol} skipped: ${m.order.note}`)
      else toast('order', `SIGNAL ${m.order.side} ${m.order.symbol} → order pending (fills at next candle open)`)
      break
    case 'proposal':
      toast('order', `SMA proposes ${m.proposal.side} ${m.proposal.symbol} → asking the AI to confirm…`)
      break
    case 'ai_decision': {
      const d = m.decision
      state.aiDecisions = [d, ...state.aiDecisions.filter((x) => x.id !== d.id)].slice(0, 50)
      toast(d.final_action === 'HOLD' ? 'skip' : d.final_action === 'BUY' ? 'buy' : 'sell',
        `AI ${d.status.toUpperCase()}: ${d.proposed} ${d.symbol} → ${d.final_action}${d.order ? ' (order ' + d.order.status + ')' : ''}`)
      break
    }
    case 'fill':
      toast(m.fill.side === 'BUY' ? 'buy' : 'sell',
        `SIM FILL ${m.fill.side} ${m.fill.qty.toPrecision(4)} ${m.fill.symbol} @ ${m.fill.fill_price.toFixed(2)}` +
        (m.fill.side === 'SELL' ? ` · P/L ${m.fill.realized_pnl.toFixed(2)}` : ''))
      break
  }
  if (['snapshot', 'candle', 'indicators_tail', 'replay_start', 'replay_candle', 'replay_done'].includes(m.type)) {
    chartListeners.forEach((fn) => fn(m))
  }
}

export function selectSymbol(symbol) {
  state.symbol = symbol
  send({ action: 'subscribe', symbol, interval: state.interval })
}
export function selectInterval(interval) {
  state.interval = interval
  send({ action: 'subscribe', symbol: state.symbol, interval })
}
export function startReplay(speed = 40) { send({ action: 'replay', speed }) }
export function stopReplay() { send({ action: 'stop_replay' }) }

export async function setOutage(enabled) {
  await fetch('/api/feed/outage', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  })
}

export async function runBacktest(fast, slow) {
  state.backtestBusy = true
  state.backtestError = ''
  try {
    const r = await fetch('/api/backtest', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ symbol: state.symbol, interval: state.interval, fast, slow }),
    })
    const body = await r.json()
    if (!r.ok) throw new Error(body.detail || r.statusText)
    state.backtest = body
  } catch (e) {
    state.backtestError = String(e.message || e)
  } finally {
    state.backtestBusy = false
  }
}

async function postJSON(url, body) {
  const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    const d = data.detail
    const msg = typeof d === 'object' && d ? `${d.kind}: ${d.message}` : (d || r.statusText)
    throw new Error(`HTTP ${r.status} – ${msg}`)
  }
  return data
}

export async function loadDecisions() {
  try { state.aiDecisions = await (await fetch('/api/ai/decisions?limit=30')).json() } catch {}
}

export async function askAI(execute) {
  state.aiBusy = true
  try {
    await postJSON('/api/ai/decision', { symbol: state.symbol, execute })
  } catch (e) {
    toast('skip', `AI decision failed: ${e.message}`)
  } finally { state.aiBusy = false }
}

export async function sendChat(text) {
  pushChat({ who: 'user', kind: 'chat', text })
  state.chatBusy = true
  const messages = state.chat.filter((m) => m.kind === 'chat').map((m) => ({ role: m.who === 'user' ? 'user' : 'assistant', text: m.text }))
  try {
    const r = await postJSON('/api/ai/chat', { messages })
    pushChat({ who: 'ai', kind: 'chat', text: r.reply, model: r.model, mocked: r.mocked, latency: r.latency_ms })
  } catch (e) {
    pushChat({ who: 'system', kind: 'error', text: `Chatbot unavailable – ${e.message}` })
  } finally { state.chatBusy = false }
}

export async function analyzeChart(question) {
  if (!chartApi.capture) return
  const img = chartApi.capture()
  pushChat({ who: 'user', kind: 'vision', text: question || 'What does this chart show?', img })
  state.chatBusy = true
  try {
    const r = await postJSON('/api/ai/vision', { image: img, question, symbol: state.symbol, interval: state.interval })
    pushChat({ who: 'ai', kind: 'vision', text: r.analysis, model: r.model, mocked: r.mocked, latency: r.latency_ms })
  } catch (e) {
    pushChat({ who: 'system', kind: 'error', text: `Vision model unavailable – ${e.message}` })
  } finally { state.chatBusy = false }
}

export async function resetAccount() {
  await fetch('/api/account/reset', { method: 'POST' })
}

loadDecisions()
setInterval(() => { state.now = Date.now() }, 250)
setInterval(() => send({ action: 'observations' }), 2000)
