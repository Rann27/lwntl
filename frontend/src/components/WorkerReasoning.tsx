/**
 * WorkerReasoning: thinking / reasoning settings of one worker.
 *
 * Each worker keeps its own values (worker.reasoning, keyed like the old
 * provider-wide config fields). A value the worker has not set yet shows the
 * provider-wide one, which is what the backend falls back to as well. What is
 * actually sent is shown by RequestParamsPreview right below.
 */

import { useEffect, useState } from 'react'
import { Switch } from '@/components/ui/switch'
import { listProviderModels } from '../api'
import type { AppConfig, WorkerProfile } from '../types'

type Value = string | boolean
type Reasoning = Record<string, Value>

const LABEL: Record<string, string> = {
  default: 'Default', none: 'None', off: 'Off', minimal: 'Minimal', low: 'Low', medium: 'Med',
  high: 'High', xhigh: 'XHigh', max: 'Max', ultra: 'Ultra',
}
const opts = (...levels: string[]): [string, string][] => levels.map(l => [l, LABEL[l] ?? l])

interface Control {
  key: string
  kind: 'toggle' | 'options'
  title: string
  desc: string
  options?: [string, string][]
  /** Shown only when this returns true (e.g. effort only while thinking is on). */
  when?: (r: Reasoning, model: string) => boolean
}

const GATEWAY_LEVELS = opts('default', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')

const SPEC: Record<string, Control[]> = {
  zhipuai: [
    { key: 'zhipuaiThinking', kind: 'toggle', title: 'Thinking', desc: 'GLM-5.3 dan 5.3-Flash selalu berpikir; Off hanya berlaku untuk model lain.' },
    { key: 'zhipuaiReasoningEffort', kind: 'options', title: 'Reasoning effort', options: opts('default', 'low', 'medium', 'high', 'xhigh', 'max'),
      desc: 'Mulai GLM-5.2. GLM-5.3 / 5.3-Flash hanya Low/High/Max (lainnya dipetakan). Default = Max.',
      when: (r, m) => r.zhipuaiThinking !== false || /^glm-5\.3(-flash)?$/i.test(m) },
  ],
  qwen: [
    { key: 'qwenThinking', kind: 'toggle', title: 'Thinking', desc: 'Qwen 3.7/3.8 berpikir secara default. Off = jawab langsung (lebih cepat dan murah).' },
  ],
  openai: [
    { key: 'openaiReasoningEffort', kind: 'options', title: 'Reasoning effort', options: opts('default', 'none', 'low', 'medium', 'high', 'xhigh', 'max'),
      desc: 'GPT-6 selalu reasoning. None hanya ada di GPT-6 Luna (model lain otomatis ke Low). Default = bawaan model.' },
  ],
  gemini: [
    { key: 'geminiReasoningEffort', kind: 'options', title: 'Thinking level', options: opts('default', 'low', 'medium', 'high'),
      desc: 'Gemini 3 tidak bisa mematikan thinking; level mengatur kedalamannya.' },
  ],
  anthropic: [
    { key: 'anthropicEffort', kind: 'options', title: 'Effort', options: opts('default', 'low', 'medium', 'high', 'xhigh', 'max'),
      desc: 'Claude 5.x berpikir adaptif: effort mengatur kedalaman sekaligus biaya.' },
  ],
  xai: [
    { key: 'xaiReasoningEffort', kind: 'options', title: 'Reasoning effort', options: opts('low', 'medium', 'high', 'xhigh'),
      desc: 'Grok 4.6/4.7 menerima XHigh; 4.5 maksimal High; 4.3 dan 4.20 tidak menerima effort.' },
  ],
  moonshot: [
    { key: 'moonshotReasoningEffort', kind: 'options', title: 'Effort (Kimi K3)', options: opts('default', 'low', 'high', 'max'),
      desc: 'Berlaku untuk Kimi K3. Default = Max.', when: (_r, m) => !/^kimi-k2\.6/i.test(m) },
    { key: 'moonshotThinking', kind: 'toggle', title: 'Thinking (Kimi K2.6)',
      desc: 'K2.6 bisa menjawab tanpa berpikir. K2.7 Code selalu berpikir.', when: (_r, m) => /^kimi-k2\.6/i.test(m) },
  ],
  deepseek: [
    { key: 'deepseekThinking', kind: 'toggle', title: 'Thinking', desc: 'Saat aktif, DeepSeek mengabaikan temperature.' },
    { key: 'deepseekReasoningEffort', kind: 'options', title: 'Reasoning effort', options: opts('low', 'high', 'max'),
      desc: 'Kedalaman berpikir saat thinking aktif.', when: r => r.deepseekThinking === true },
  ],
  mimo: [
    { key: 'mimoThinking', kind: 'toggle', title: 'Thinking', desc: 'Off = jawab langsung.' },
    { key: 'mimoReasoningEffort', kind: 'options', title: 'Reasoning effort', options: opts('low', 'medium', 'high'),
      desc: 'Kedalaman berpikir saat thinking aktif (MiMo V2.6 hanya on/off).', when: (r, m) => r.mimoThinking !== false && !/^mimo-v2\.6/i.test(m) },
  ],
  chatgpt: [
    { key: 'chatgptReasoningEffort', kind: 'options', title: 'Reasoning', options: opts('default', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'),
      desc: 'Model paket ChatGPT tidak bisa mematikan reasoning. Level yang tidak ada di model ini dipetakan ke yang terdekat.' },
  ],
  openrouter: [
    { key: 'openrouterReasoning', kind: 'options', title: 'Reasoning', options: opts('default', 'off', 'low', 'medium', 'high', 'xhigh', 'max'),
      desc: 'Diterjemahkan per model dari katalog OpenRouter; Off diabaikan bila model wajib berpikir.' },
  ],
  experiential: [
    { key: 'gatewayReasoningEffort', kind: 'options', title: 'Reasoning effort', options: GATEWAY_LEVELS,
      desc: 'Sama untuk semua model: Experiential belum memublikasikan level per model. Level yang tidak didukung diturunkan ke yang terdekat (atau ditolak); penyesuaiannya tercatat di log worker.' },
  ],
  uncensoredllm: [
    { key: 'gatewayReasoningEffort', kind: 'options', title: 'Reasoning effort', options: GATEWAY_LEVELS,
      desc: 'UncensoredLLM tidak mendokumentasikan parameter ini (bisa diabaikan). Thinking di sana dipilih lewat varian model: -thinking atau -fast.' },
  ],
  openaicompat: [
    { key: 'gatewayReasoningEffort', kind: 'options', title: 'Reasoning effort', options: GATEWAY_LEVELS,
      desc: 'Dikirim sebagai reasoning_effort standar OpenAI. Biarkan Default bila server tidak mengenalnya.' },
  ],
}

/** Providers whose levels can come from the model catalog (per model). */
const CATALOG_LEVELS = new Set(['chatgpt', 'experiential', 'uncensoredllm', 'openaicompat'])

/**
 * Models served through the OpenAI-compatible gateways whose real modes are
 * known but not published in the gateway's catalog. Tencent HY4 / HY4 Flash
 * only have thinking ("high") or no thinking: every level but None still thinks
 * fully (checked against Experiential Labs: minimal 42 reasoning tokens, none 0).
 */
const GATEWAY_MODEL_LEVELS: { test: RegExp; levels: string[]; note: string }[] = [
  { test: /^hy4(-flash)?$/i, levels: ['none', 'high'],
    note: 'HY4 hanya punya dua mode (dokumentasi Tencent): High = thinking aktif (bawaan), None = tanpa thinking. Level lain tetap berpikir penuh.' },
]
const GATEWAYS = new Set(['experiential', 'uncensoredllm', 'openaicompat'])

export function hasReasoningSettings(provider: string) {
  return (SPEC[provider]?.length ?? 0) > 0
}

export function WorkerReasoning({ worker, config, onChange }: {
  worker: WorkerProfile
  config: AppConfig
  onChange: (reasoning: Reasoning) => void
}) {
  const controls = SPEC[worker.provider] ?? []
  const [levels, setLevels] = useState<string[] | null>(null)

  useEffect(() => {
    setLevels(null)
    if (!CATALOG_LEVELS.has(worker.provider) || !worker.model) return
    let alive = true
    listProviderModels(worker.provider)
      .then(cat => {
        const hit = cat.models.find(m => m.id === worker.model)
        if (alive && hit?.reasoningLevels?.length) setLevels(hit.reasoningLevels)
      })
      .catch(() => {})
    return () => { alive = false }
  }, [worker.provider, worker.model])

  if (!controls.length) return null
  const cfg = config as unknown as Record<string, Value | undefined>
  const current: Reasoning = {}
  for (const c of controls) current[c.key] = worker.reasoning?.[c.key] ?? cfg[c.key] ?? (c.kind === 'toggle' ? false : 'default')
  const set = (key: string, value: Value) => onChange({ ...current, [key]: value })

  return (
    <div className="mt-2 flex flex-col gap-2 rounded-lg px-3 py-2.5" style={{ border: '1px solid var(--color-border)', backgroundColor: 'var(--color-surface)' }}>
      {controls.filter(c => !c.when || c.when(current, worker.model)).map(c => {
        if (c.kind === 'toggle') {
          return (
            <div key={c.key} className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text)' }}>{c.title}</p>
                <p style={{ fontSize: '11px', color: 'var(--color-text-muted)', lineHeight: 1.45 }}>{c.desc}</p>
              </div>
              <Switch aria-label={`${c.title}: ${worker.label}`} checked={current[c.key] === true}
                onCheckedChange={v => set(c.key, v)} className="mt-0.5 shrink-0" />
            </div>
          )
        }
        let options = c.options ?? []
        let desc = c.desc
        const known = GATEWAYS.has(worker.provider) ? GATEWAY_MODEL_LEVELS.find(k => k.test.test(worker.model)) : undefined
        const modelLevels = levels ?? known?.levels
        if (modelLevels && CATALOG_LEVELS.has(worker.provider)) {
          options = [['default', 'Default'], ...modelLevels.map(l => [l, LABEL[l] ?? l] as [string, string])]
          // A saved level the model does not have stays visible, so it can be switched off.
          const saved = String(current[c.key])
          if (!options.some(([v]) => v === saved)) options.push([saved, `${LABEL[saved] ?? saved} (tidak didukung)`])
        }
        if (!levels && known) desc = known.note
        return (
          <div key={c.key}>
            <p style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text)' }}>{c.title}</p>
            <p style={{ fontSize: '11px', color: 'var(--color-text-muted)', lineHeight: 1.45 }}>{desc}</p>
            <div role="radiogroup" aria-label={`${c.title}: ${worker.label}`} className="mt-1.5 flex flex-wrap gap-1">
              {options.map(([v, label]) => {
                const on = current[c.key] === v
                return (
                  <button key={v} type="button" role="radio" aria-checked={on} onClick={() => set(c.key, v)}
                    className="rounded-md px-2 py-0.5 text-[11px] font-semibold transition-colors"
                    style={{
                      border: `1px solid ${on ? 'var(--fg-blue)' : 'var(--color-border)'}`,
                      backgroundColor: on ? 'var(--bg-blue)' : 'transparent',
                      color: on ? 'var(--fg-blue)' : 'var(--color-text-muted)',
                    }}>
                    {label}
                  </button>
                )
              })}
            </div>
          </div>
        )
      })}
    </div>
  )
}
