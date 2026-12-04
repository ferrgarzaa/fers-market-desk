// Two-way live speech: microphone -> 16 kHz PCM16 -> /ws/voice (backend relays to Gemini Live)
// and 24 kHz PCM16 audio back -> speakers. Transcripts are appended to the assistant conversation.
import { pushChat, state } from './store.js'

const WORKLET = `
class PCM16Capture extends AudioWorkletProcessor {
  constructor() { super(); this.ratio = sampleRate / 16000; this.pos = 0; this.out = new Int16Array(640); this.n = 0 }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0]
    if (!ch) return true
    // linear resampling from the context rate (e.g. 48 kHz) down to 16 kHz
    while (this.pos < ch.length - 1) {
      const i = Math.floor(this.pos), f = this.pos - i
      const s = Math.max(-1, Math.min(1, ch[i] * (1 - f) + ch[i + 1] * f))
      this.out[this.n++] = s < 0 ? s * 0x8000 : s * 0x7fff
      if (this.n === this.out.length) { this.port.postMessage(this.out.buffer, [this.out.buffer]); this.out = new Int16Array(640); this.n = 0 }
      this.pos += this.ratio
    }
    this.pos -= ch.length
    return true
  }
}
registerProcessor('pcm16-capture', PCM16Capture)
`

let ws = null, micCtx = null, micStream = null, playCtx = null, playHead = 0
let playing = []

function b64FromBuffer(buf) {
  const bytes = new Uint8Array(buf)
  let s = ''
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000))
  return btoa(s)
}

function play(b64, mime) {
  if (!playCtx) return
  const rate = Number((/rate=(\d+)/.exec(mime || '') || [])[1] || 24000)
  const bin = atob(b64)
  const n = bin.length >> 1
  const buf = playCtx.createBuffer(1, n, rate)
  const data = buf.getChannelData(0)
  for (let i = 0; i < n; i++) {
    let v = bin.charCodeAt(2 * i) | (bin.charCodeAt(2 * i + 1) << 8)
    if (v >= 0x8000) v -= 0x10000
    data[i] = v / 0x8000
  }
  const src = playCtx.createBufferSource()
  src.buffer = buf
  src.connect(playCtx.destination)
  playHead = Math.max(playHead, playCtx.currentTime + 0.02)
  src.start(playHead)
  playHead += buf.duration
  playing.push(src)
  src.onended = () => { playing = playing.filter((p) => p !== src) }
  state.voice.speaking = true
  clearTimeout(play._t)
  play._t = setTimeout(() => { state.voice.speaking = false }, (playHead - playCtx.currentTime) * 1000 + 100)
}

function stopPlayback() {
  playing.forEach((s) => { try { s.stop() } catch {} })
  playing = []
  if (playCtx) playHead = playCtx.currentTime
  state.voice.speaking = false
}

async function startMic() {
  try {
    micStream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } })
  } catch (e) {
    // keep the session open: the 🔊 sample question can still be sent through the same pipeline
    state.voice.micError = `${e.name || e}`
    pushChat({ who: 'system', kind: 'error', text: `Microphone unavailable (${e.name || e}). The voice session stays open: use 🔊 Ask sample question, or allow microphone access and restart voice.` })
    return
  }
  micCtx = new AudioContext()
  const url = URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }))
  await micCtx.audioWorklet.addModule(url)
  const src = micCtx.createMediaStreamSource(micStream)
  const node = new AudioWorkletNode(micCtx, 'pcm16-capture')
  node.port.onmessage = (e) => {
    if (ws && ws.readyState === WebSocket.OPEN && !state.voice.muted) ws.send(JSON.stringify({ type: 'audio', data: b64FromBuffer(e.data) }))
  }
  const sink = micCtx.createGain()
  sink.gain.value = 0
  src.connect(node).connect(sink).connect(micCtx.destination)
  state.voice.listening = true
}

function cleanup() {
  stopPlayback()
  micStream?.getTracks().forEach((t) => t.stop())
  micStream = null
  micCtx?.close().catch(() => {})
  micCtx = null
  playCtx?.close().catch(() => {})
  playCtx = null
  state.voice.listening = false
}

function fail(kind, detail) {
  state.voice.state = 'error'
  state.voice.error = detail
  pushChat({ who: 'system', kind: 'error', text: `Voice ${kind === 'microphone' ? 'microphone' : 'session'} error (${kind}): ${detail}` })
  try { ws?.close() } catch {}
  cleanup()
}

let lastTranscript = null
function transcript(who, text) {
  const last = state.chat[state.chat.length - 1]
  if (last && last === lastTranscript && last.who === who && last.kind === 'voice') last.text += text
  else { pushChat({ who, kind: 'voice', text, model: state.voice.model, mocked: state.voice.mocked }); lastTranscript = state.chat[state.chat.length - 1] }
}

export async function startVoice() {
  if (ws) return
  state.voice = { state: 'connecting', error: '', model: '', mocked: false, listening: false, speaking: false, muted: false }
  playCtx = new AudioContext()            // created inside the click handler so audio may play
  playHead = 0
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  ws = new WebSocket(`${proto}://${location.host}/ws/voice`)
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data)
    switch (m.type) {
      case 'status':
        if (m.state === 'ready') {
          state.voice.state = 'ready'; state.voice.model = m.model; state.voice.mocked = !!m.mocked
          pushChat({ who: 'system', text: `🎙 Voice session ready (${m.mocked ? 'MOCK' : 'Gemini Live · ' + m.model}). Speak now.` })
          startMic()
        } else if (m.state === 'connecting') state.voice.state = 'connecting'
        else if (m.state === 'closed' && state.voice.state !== 'error') state.voice.state = 'off'
        break
      case 'audio': play(m.data, m.mime); break
      case 'transcript': transcript(m.who, m.text); break
      case 'tool': pushChat({ who: 'system', text: `🛠 voice assistant called ${m.name} (fresh workstation state)` }); break
      case 'interrupted': stopPlayback(); break
      case 'turn_complete': lastTranscript = null; break
      case 'warning': pushChat({ who: 'system', text: `⚠ ${m.text}` }); break
      case 'error': fail(m.kind, m.detail); break
    }
  }
  ws.onerror = () => { if (state.voice.state !== 'error') fail('connection', 'cannot reach the backend voice endpoint') }
  ws.onclose = () => {
    ws = null
    cleanup()
    if (state.voice.state !== 'error') { state.voice.state = 'off'; pushChat({ who: 'system', text: '🎙 Voice session ended.' }) }
  }
}

export function stopVoice() {
  if (!ws) return
  try { ws.send(JSON.stringify({ type: 'stop' })) } catch {}
  try { ws.close() } catch {}
}

export function sendVoiceText(text) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'text', text }))
}

// Demo/accessibility: send a pre-recorded spoken question (synthetic voice, espeak-ng) through the
// SAME audio pipeline as the microphone: decode -> 16 kHz PCM16 -> 40 ms chunks -> /ws/voice.
export async function sendSampleQuestion(url = '/sample-question.wav') {
  if (!ws || state.voice.state !== 'ready' || state.voice.sending) return
  state.voice.sending = true
  state.voice.muted = true                       // pause the real microphone while the clip plays
  try {
    const bytes = await (await fetch(url)).arrayBuffer()
    const ctx = new AudioContext()
    const decoded = await ctx.decodeAudioData(bytes.slice(0))
    const src = ctx.createBufferSource()
    src.buffer = decoded
    src.connect(ctx.destination)
    src.start()                                  // so the question is heard in the recording
    const off = new OfflineAudioContext(1, Math.ceil(decoded.duration * 16000), 16000)
    const s2 = off.createBufferSource()
    s2.buffer = decoded
    s2.connect(off.destination)
    s2.start()
    const pcm = (await off.startRendering()).getChannelData(0)
    pushChat({ who: 'system', text: '🔊 Sent a recorded spoken question (synthetic voice) through the live audio pipeline.' })
    // Sent back-to-back (not paced by timers): background tabs throttle setTimeout, and gaps inside
    // the clip made the model's voice-activity detection end the turn after the first word.
    const chunk = 1600                               // 100 ms per message
    const total = pcm.length + 16000 * 1.0          // + 1 s of trailing silence
    for (let i = 0; i < total; i += chunk) {
      const out = new Int16Array(chunk)
      for (let j = 0; j < chunk; j++) {
        const v = i + j < pcm.length ? Math.max(-1, Math.min(1, pcm[i + j])) : 0
        out[j] = v < 0 ? v * 0x8000 : v * 0x7fff
      }
      if (!ws || ws.readyState !== WebSocket.OPEN) break
      ws.send(JSON.stringify({ type: 'audio', data: b64FromBuffer(out.buffer) }))
    }
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'audio_end' }))  // explicit end of turn
    setTimeout(() => ctx.close(), 500)
  } catch (e) {
    pushChat({ who: 'system', kind: 'error', text: `Could not send the sample question: ${e}` })
  } finally {
    state.voice.muted = false
    state.voice.sending = false
  }
}
