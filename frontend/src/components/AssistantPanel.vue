<script setup>
import { nextTick, ref, watch } from 'vue'
import { analyzeChart, sendChat, state } from '../store.js'
import { sendSampleQuestion, startVoice, stopVoice } from '../voice.js'
import { fmtTimeET } from '../format.js'

const text = ref('')
const body = ref(null)
const suggestions = ['How is my simulated account doing?', 'Why did the AI hold the last trade?', 'What did the last backtest show?']

function send(t) {
  const v = (t ?? text.value).trim()
  if (!v || state.chatBusy) return
  text.value = ''
  sendChat(v)
}
watch(() => state.chat.length, async () => { await nextTick(); if (body.value) body.value.scrollTop = body.value.scrollHeight })
const voiceLabel = () => ({ off: '🎙 Start voice', connecting: '… connecting', ready: '■ Stop voice', error: '🎙 Retry voice' }[state.voice.state])
function toggleVoice() { state.voice.state === 'ready' || state.voice.state === 'connecting' ? stopVoice() : startVoice() }
</script>

<template>
  <section class="panel">
    <div class="panel-head">Assistant · chat · vision · live voice
      <span class="sub">grounded in workstation data</span></div>
    <div ref="body" class="panel-body convo" data-testid="assistant">
      <div v-if="!state.chat.length" class="muted hint">
        Ask about prices, the strategy, the account, AI decisions or the backtest. 📷 sends a screenshot of the chart
        to the vision model. 🎙 starts a two-way spoken conversation (Gemini Live).
        <div class="sugg"><button v-for="s in suggestions" :key="s" @click="send(s)">{{ s }}</button></div>
      </div>
      <div v-for="(m, i) in state.chat" :key="i" class="msg" :class="m.who" data-testid="chat-msg">
        <div class="who">
          {{ m.who === 'user' ? 'YOU' : m.who === 'ai' ? 'AI' : 'SYSTEM' }}
          <span v-if="m.kind === 'voice'" class="tag">voice</span>
          <span v-if="m.kind === 'vision'" class="tag">vision</span>
          <span v-if="m.mocked" class="tag warn">MOCK</span>
          <span v-if="m.model && m.who === 'ai'" class="muted"> · {{ m.model }}{{ m.latency ? ' · ' + m.latency + ' ms' : '' }}</span>
          <span class="muted t">{{ fmtTimeET(m.t) }}</span>
        </div>
        <img v-if="m.img" :src="m.img" class="thumb" alt="chart sent to the vision model" />
        <div class="text" :class="{ down: m.kind === 'error' }">{{ m.text }}</div>
      </div>
      <div v-if="state.chatBusy" class="muted">AI is thinking…</div>
    </div>
    <div class="voice-bar" :class="state.voice.state">
      <span class="dot" :class="state.voice.state === 'ready' ? 'live' : state.voice.state === 'connecting' ? 'wait' : state.voice.state === 'error' ? 'bad' : ''"></span>
      <span data-testid="voice-state">VOICE {{ state.voice.state.toUpperCase() }}</span>
      <span v-if="state.voice.state === 'ready'" class="muted">{{ state.voice.mocked ? 'MOCK' : state.voice.model }}
        · {{ state.voice.speaking ? '🔊 speaking' : state.voice.listening ? '🎤 listening' : '' }}</span>
      <span v-if="state.voice.state === 'error'" class="down err">{{ state.voice.error }}</span>
      <button v-if="state.voice.state === 'ready'" class="sample" :disabled="state.voice.sending" data-testid="voice-sample"
              title="Plays a recorded spoken question into the live session (no microphone needed)"
              @click="sendSampleQuestion()">{{ state.voice.sending ? 'sending…' : '🔊 Ask sample question' }}</button>
    </div>
    <div class="input">
      <input v-model="text" placeholder="Ask the assistant…" data-testid="chat-input" @keydown.enter="send()" />
      <button :disabled="state.chatBusy" data-testid="chat-send" @click="send()">Send</button>
      <button :disabled="state.chatBusy" data-testid="vision-btn" title="Send the chart image to the vision model" @click="analyzeChart(text.trim()); text = ''">📷</button>
      <button :class="{ active: state.voice.state === 'ready' }" data-testid="voice-btn" @click="toggleVoice">{{ voiceLabel() }}</button>
    </div>
  </section>
</template>

<style scoped>
.convo { display: flex; flex-direction: column; gap: 6px; }
.hint { font-size: 11px; line-height: 1.5; }
.sugg { display: flex; flex-direction: column; gap: 4px; margin-top: 6px; }
.sugg button { text-transform: none; text-align: left; }
.msg { padding: 4px 6px; border-left: 3px solid var(--line); background: #191426; font-size: 12px; }
.msg.user { border-color: var(--accent); }
.msg.ai { border-color: var(--down); }
.msg.system { border-color: var(--muted); font-size: 11px; color: var(--muted); }
.who { font-size: 9px; letter-spacing: .08em; font-weight: 700; color: var(--muted); margin-bottom: 2px; }
.tag { border: 1px solid currentColor; padding: 0 3px; margin-left: 4px; color: var(--accent); }
.tag.warn { color: var(--warn); }
.t { float: right; }
.text { white-space: pre-wrap; line-height: 1.4; }
.thumb { max-width: 100%; max-height: 90px; border: 1px solid var(--line); margin: 3px 0; }
.voice-bar { display: flex; gap: 8px; align-items: center; padding: 4px 8px; font-size: 11px; border-top: 1px solid var(--line); background: #0e0b16; flex-wrap: wrap; }
.err { font-size: 10px; }
.sample { margin-left: auto; text-transform: none; padding: 2px 6px; }
.input { display: flex; gap: 4px; padding: 6px; border-top: 1px solid var(--line); }
.input input { flex: 1; min-width: 0; background: var(--bg); color: var(--text); border: 1px solid var(--line); font-family: var(--font); padding: 5px; }
</style>
