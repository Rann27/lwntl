import { Switch } from '@/components/ui/switch'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Label } from '@/components/ui/label'
/**
 * LWNTL Prompt and Worker Panel
 * Center panel: worker selection, system prompt, instruction prompt, sliders
 */

import { useEffect, useState } from 'react'
import { AlertCircle, Copy, ExternalLink, Info, Library, RotateCcw, Save } from 'lucide-react'
import { getProfileTemplates, describeRequestParams, listPromptPresets, duplicatePromptPreset } from '../api'
import type { RequestParams } from '../api'
import { useI18n } from '../i18n'
import { PROVIDERS } from '../types'
import type { AppConfig, PromptPreset, Series, WorkerStatus } from '../types'
import { PromptPresetLibrary } from './PromptPresetLibrary'
import { ChatGPTPlanBadge } from './ChatGPTCard'
import { approxTokens, presetLabel, resolvePrompt } from '../utils/promptPresets'
import type { ResolvedPrompt } from '../utils/promptPresets'

interface PromptModelPanelProps {
  config: AppConfig | null
  series: Series | null
  instructions: string
  onInstructionsChange: (val: string) => void
  systemPrompt: string
  onSystemPromptChange: (val: string) => void
  onSave: (config: AppConfig, instructions: string, systemPrompt: string, workerId: string, iterationLock: boolean, autoFixCjk: boolean, revisionPass: boolean, lookupEnabled: boolean, lookupChapters: number, systemPromptPreset: string, glossaryExtraction: boolean) => void
  workerStatuses?: WorkerStatus[]
  loading?: boolean
}

const SOURCE_BADGE: Record<ResolvedPrompt['source'], { label: string; bg: string; fg: string }> = {
  series: { label: 'Teks series', bg: 'var(--bg-yellow)', fg: 'var(--fg-yellow)' },
  series_preset: { label: 'Preset series', bg: 'var(--bg-cyan)', fg: 'var(--fg-cyan)' },
  profile: { label: 'Template profil', bg: 'var(--bg-green)', fg: 'var(--fg-green)' },
  profile_preset: { label: 'Preset profil', bg: 'var(--bg-green)', fg: 'var(--fg-green)' },
  auto: { label: 'Otomatis', bg: 'var(--bg-purple)', fg: 'var(--fg-purple)' },
  none: { label: 'Kosong', bg: 'var(--bg-red)', fg: 'var(--fg-red)' },
}

function describe(r: ResolvedPrompt): string {
  switch (r.source) {
    case 'profile': return 'template profil'
    case 'profile_preset': return `preset profil: ${r.preset?.name}`
    case 'auto': return `otomatis: ${r.preset?.name}`
    case 'none': return 'tanpa system prompt'
    default: return ''
  }
}

const TEMPLATE_VARS = [
  { variable: '{source_language}', description: 'Bahasa sumber series (contoh: Japanese)' },
  { variable: '{target_language}', description: 'Bahasa target terjemahan (contoh: Indonesian)' },
  { variable: '{title}', description: 'Judul series' },
]

// Slider stops for max output tokens. The slider snaps to these; the number input
// next to it still accepts any value in between. "K" follows the existing 128000
// convention (×1000), so the top stop is 1,024,000.
const MAX_TOKEN_PRESETS = [
  4000, 8000, 16000, 32000, 64000, 128000,
  156000, 200000, 256000, 300000, 384000, 512000,
  640000, 720000, 856000, 912000, 1024000,
]
const MAX_TOKEN_LIMIT = MAX_TOKEN_PRESETS[MAX_TOKEN_PRESETS.length - 1]

// Slider stops for the model's total context window (input budget indicator).
const CONTEXT_PRESETS = [
  32000, 64000, 128000, 200000, 256000, 400000,
  512000, 640000, 800000, 1000000, 2000000,
]
const CONTEXT_LIMIT = CONTEXT_PRESETS[CONTEXT_PRESETS.length - 1]

/** Index of the preset closest to `value`: lets a custom value still position the slider. */
function nearestPresetIndex(presets: number[], value: number): number {
  let best = 0
  for (let i = 1; i < presets.length; i++) {
    if (Math.abs(presets[i] - value) < Math.abs(presets[best] - value)) best = i
  }
  return best
}

function formatTokens(value: number): string {
  // Plain "1024K": no locale grouping, which would render as an ambiguous "1.024K".
  return value >= 1000 && value % 1000 === 0
    ? `${value / 1000}K`
    : value.toLocaleString()
}

export function PromptModelPanel({
  config,
  series,
  instructions,
  onInstructionsChange,
  systemPrompt,
  onSystemPromptChange,
  onSave,
  workerStatuses = [],
  loading,
}: PromptModelPanelProps) {
  const [workerId, setWorkerId] = useState(series?.workerId || config?.workers?.[0]?.id || '')
  const [temperature, setTemperature] = useState(config?.temperature ?? 0.3)
  const [maxTokens, setMaxTokens] = useState(config?.maxTokensPerIteration ?? 16000)
  const [maxContext, setMaxContext] = useState(config?.maxContextTokens ?? 128000)
  const [glossaryPreFilter, setGlossaryPreFilter] = useState(config?.glossaryPreFilter ?? true)
  const [iterationLock, setIterationLock] = useState(series?.iterationLock ?? true)
  const [autoFixCjk, setAutoFixCjk] = useState(series?.autoFixCjk ?? false)
  const [revisionPass, setRevisionPass] = useState(series?.revisionPass ?? false)
  const [glossaryExtraction, setGlossaryExtraction] = useState(series?.glossaryExtraction ?? true)
  const [lookupEnabled, setLookupEnabled] = useState(series?.lookupEnabled ?? false)
  const [lookupChapters, setLookupChapters] = useState(series?.lookupChapters ?? 1)
  const [dirty, setDirty] = useState(false)
  const [defaultPrompt, setDefaultPrompt] = useState('')
  const [defaultInstructions, setDefaultInstructions] = useState('')
  const [profilePreset, setProfilePreset] = useState('')
  const [loadingDefault, setLoadingDefault] = useState(false)
  const [presets, setPresets] = useState<PromptPreset[]>([])
  const [preset, setPreset] = useState(series?.systemPromptPreset ?? '')
  // "Own text" is a choice of its own: it stays selected while the text is
  // still empty, so picking it and then typing does not flip back to a preset.
  const [customMode, setCustomMode] = useState(!!systemPrompt.trim())
  const [libraryOpen, setLibraryOpen] = useState(false)
  const { t } = useI18n()

  useEffect(() => {
    setPreset(series?.systemPromptPreset ?? '')
    setCustomMode(!!(series?.systemPrompt ?? '').trim())
  }, [series?.id])

  useEffect(() => {
    listPromptPresets(true).then(setPresets).catch(() => setPresets([]))
  }, [])

  useEffect(() => {
    if (!config) return
    setWorkerId(series?.workerId || config.workers?.[0]?.id || '')
    setTemperature(config.temperature)
    setMaxTokens(config.maxTokensPerIteration)
    setMaxContext(config.maxContextTokens ?? 128000)
    setGlossaryPreFilter(config.glossaryPreFilter ?? true)
    setIterationLock(series?.iterationLock ?? true)
    setAutoFixCjk(series?.autoFixCjk ?? false)
    setRevisionPass(series?.revisionPass ?? false)
    setGlossaryExtraction(series?.glossaryExtraction ?? true)
    setLookupEnabled(series?.lookupEnabled ?? false)
    setLookupChapters(series?.lookupChapters ?? 1)
  }, [config, series?.workerId])

  useEffect(() => {
    setLoadingDefault(true)
    getProfileTemplates()
      .then((tpl) => {
        setDefaultPrompt(tpl.systemPromptTemplate)
        setDefaultInstructions(tpl.instructionsTemplate)
        setProfilePreset(tpl.systemPromptPreset ?? '')
      })
      .catch(() => { setDefaultPrompt(''); setDefaultInstructions(''); setProfilePreset('') })
      .finally(() => setLoadingDefault(false))
  }, [])

  const promptInputs = {
    profileText: defaultPrompt, profilePreset,
    seriesInstructions: instructions, profileInstructions: defaultInstructions,
    sourceLanguage: series?.sourceLanguage ?? '', targetLanguage: series?.targetLanguage ?? '', presets,
  }
  const resolved = resolvePrompt({ ...promptInputs, seriesText: customMode ? systemPrompt : '', seriesPreset: customMode ? '' : preset })
  const inherited = resolvePrompt({ ...promptInputs, seriesText: '', seriesPreset: '' })
  const promptChoice = customMode ? '__custom' : preset
  const builtinPresets = presets.filter(p => p.builtin)
  const userPresets = presets.filter(p => !p.builtin)

  const choosePrompt = (value: string) => {
    if (value === '__custom') {
      // Start from what is in effect now, so "own text" means editing it.
      if (!systemPrompt.trim()) onSystemPromptChange(resolved.text)
      setCustomMode(true)
    } else {
      setCustomMode(false)
      setPreset(value)
      onSystemPromptChange('')
    }
    setDirty(true)
  }

  const duplicateAndUse = async () => {
    if (!resolved.preset) return
    const copy = await duplicatePromptPreset(resolved.preset.id)
    setPresets(await listPromptPresets(true))
    setCustomMode(false)
    setPreset(copy.id)
    onSystemPromptChange('')
    setDirty(true)
    setLibraryOpen(true)
  }

  // Instructions are optional: an all-in-one system prompt needs no second
  // section. A placeholder-only value ("-", ".") counts as empty, matching how
  // the backend treats it, so the field reflects what is actually sent.
  const hasMeaning = (t: string) => /[0-9A-Za-z぀-ヿ一-鿿가-힯]/.test(t)
  const effectiveDefaultInstructions = hasMeaning(defaultInstructions) ? defaultInstructions : ''
  const isCustomInstructions = hasMeaning(instructions)
  // The profile template only applies when this series has nothing of its own.
  const templateInUse = !isCustomInstructions && effectiveDefaultInstructions.length > 0
  const instructionsActive = isCustomInstructions || templateInUse
  const workers = config?.workers || []
  const selectedWorker = workers.find((w) => w.id === workerId)
  const statusByWorker = new Map(workerStatuses.map((w) => [w.id, w]))
  const selectedStatus = selectedWorker ? statusByWorker.get(selectedWorker.id) : null
  const tempMax = selectedWorker?.provider === 'deepseek' ? 2.0 : 1.0
  // What the worker's model really accepts: some refuse temperature outright
  // (GPT-6, Claude 5.x, Kimi), DeepSeek ignores it while thinking.
  const [reqParams, setReqParams] = useState<RequestParams | null>(null)
  useEffect(() => {
    if (!selectedWorker) { setReqParams(null); return }
    describeRequestParams(selectedWorker.provider, selectedWorker.model, selectedWorker.reasoning).then(setReqParams).catch(() => setReqParams(null))
  }, [selectedWorker?.provider, selectedWorker?.model, config])
  const deepseekThinkingOn = selectedWorker?.provider === 'deepseek' && !!config?.deepseekThinking
  const temperatureIgnored = deepseekThinkingOn || reqParams?.temperature === false

  // Clamp temperature when switching away from DeepSeek
  useEffect(() => {
    if (temperature > tempMax) {
      setTemperature(tempMax)
      setDirty(true)
    }
  }, [workerId])

  const handleSave = () => {
    if (!config) return
    onSave(
      {
        ...config,
        temperature,
        maxTokensPerIteration: maxTokens,
        maxContextTokens: maxContext,
        glossaryPreFilter,
      },
      instructions,
      systemPrompt,
      workerId,
      iterationLock,
      autoFixCjk,
      revisionPass,
      lookupEnabled,
      lookupChapters,
      customMode ? '' : preset,
      glossaryExtraction,
    )
    setDirty(false)
  }

  return (
    <div className="flex flex-col h-full overflow-y-auto" style={{ borderRadius: 'var(--radius)',  backgroundColor: 'var(--color-surface)', border: '1px solid var(--color-border)', boxShadow: 'var(--shadow-sm)' }}>
      <div className="flex items-center justify-between px-4 py-3" style={{ borderBottom: '1px solid var(--color-border)' }}>
        <span style={{ fontFamily: 'var(--font-body)', fontWeight: 600, fontSize: '14px', textTransform: 'none', letterSpacing: 'normal', color: 'var(--color-text)' }}>
          {t.seriesSettings.promptModel}
        </span>
        {dirty && (
          <div className="flex items-center gap-1" style={{ color: 'var(--fg-yellow,#FFEF33)' }}>
            <AlertCircle size={12} />
            <span style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none' }}>{t.seriesSettings.notSaved}</span>
          </div>
        )}
      </div>

      <div className="flex-1 p-4 space-y-5" style={{ minHeight: 0, overflowY: 'auto' }}>
        <div>
          <Label className="block mb-1.5" style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: 'normal', color: 'var(--color-text-muted)' }}>
            {t.seriesSettings.worker}
          </Label>
          <select aria-label={t.seriesSettings.worker}
            value={workerId}
            onChange={(e) => { setWorkerId(e.target.value); setDirty(true) }}
            className="ui-input"
            style={{ cursor: 'pointer', backgroundColor: 'var(--color-surface)', color: 'var(--color-text)', borderColor: 'var(--color-border)' }}
          >
            {workers.map((worker) => {
              const status = statusByWorker.get(worker.id)
              const activeCount = status?.activeCount ?? 0
              const maxConcurrent = status?.maxConcurrent ?? 1
              const busyLabel = activeCount > 0 ? ` - busy (${activeCount}/${maxConcurrent})` : ''
              const providerLabel = PROVIDERS[worker.provider]?.label || worker.provider
              const modelLabel = PROVIDERS[worker.provider]?.displayNames?.[worker.model] || worker.model
              return (
                <option key={worker.id} value={worker.id}>
                  {worker.label} - {modelLabel} ({providerLabel}){busyLabel}
                </option>
              )
            })}
          </select>
          {selectedWorker && !config?.[PROVIDERS[selectedWorker.provider]?.apiKeyName as keyof AppConfig] && (
            <p style={{ fontSize: '12px', color: 'var(--fg-red,#FF3C3C)', marginTop: '4px', fontWeight: 600 }}>
              API key worker ini belum diisi - {t.topbar.settings}
            </p>
          )}
          {selectedStatus?.active && (
            <p style={{ fontSize: '12px', color: 'var(--fg-yellow,#FFEF33)', marginTop: '4px', fontWeight: 600 }}>
              Worker sedang aktif ({selectedStatus.activeCount ?? 1}/{selectedStatus.maxConcurrent ?? 1} slot). Slot tersisa untuk series ini jika ada.
            </p>
          )}
        </div>

        {selectedWorker && (
          <div className="flex items-center justify-between gap-3 px-3 py-2" style={{ borderRadius: 'var(--radius)',  border: '1px solid var(--color-border)', backgroundColor: 'var(--color-surface-2)' }}>
            <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text-muted)', textTransform: 'none' }}>
              {PROVIDERS[selectedWorker.provider]?.label || selectedWorker.provider}
            </span>
            <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text)' }}>
              {PROVIDERS[selectedWorker.provider]?.displayNames?.[selectedWorker.model] || selectedWorker.model}
            </span>
            {PROVIDERS[selectedWorker.provider]?.docsUrl && (
              <a aria-label="Provider documentation" href={PROVIDERS[selectedWorker.provider]?.docsUrl} target="_blank" rel="noreferrer" style={{ color: 'var(--color-text-muted)' }}>
                <ExternalLink size={13} />
              </a>
            )}
          </div>
        )}
        {selectedWorker?.provider === 'chatgpt' && <ChatGPTPlanBadge />}

        <div style={{ height: '2px', backgroundColor: 'var(--color-separator)' }} />

        <div>
          <div className="flex items-center justify-between mb-1.5">
            <Label style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: 'normal', color: 'var(--color-text-muted)' }}>
              {t.seriesSettings.systemPrompt}
            </Label>
            <span style={{ fontSize: '12px', fontWeight: 600, color: SOURCE_BADGE[resolved.source].fg, background: SOURCE_BADGE[resolved.source].bg, padding: '2px 6px', textTransform: 'none' }}>
              {SOURCE_BADGE[resolved.source].label}
            </span>
          </div>
          <div className="flex gap-2 mb-2">
            <select
              aria-label="System prompt preset"
              value={promptChoice}
              onChange={(e) => choosePrompt(e.target.value)}
              className="ui-input"
              style={{ flex: 1, cursor: 'pointer', fontSize: '12px', backgroundColor: 'var(--color-surface)', color: 'var(--color-text)', borderColor: 'var(--color-border)' }}
            >
              <option value="">Ikuti profil: {describe(inherited)}</option>
              <option value="__custom">Teks khusus series ini</option>
              <optgroup label="Preset bawaan (hanya baca)">
                {builtinPresets.map(p => <option key={p.id} value={p.id}>{presetLabel(p)}</option>)}
              </optgroup>
              {userPresets.length > 0 && (
                <optgroup label="Preset milikku">
                  {userPresets.map(p => <option key={p.id} value={p.id}>{presetLabel(p)}</option>)}
                </optgroup>
              )}
            </select>
            <Button aria-label="Lihat, duplikat, dan edit preset" variant="default" type="button" onClick={() => setLibraryOpen(true)} className="flex items-center gap-1"
              style={{ fontSize: '12px', padding: '4px 10px', backgroundColor: 'var(--bg-cyan,#00F7FF)', color: 'var(--on-accent,#111)' }} title="Lihat, duplikat, dan edit preset">
              <Library size={12} /> Preset
            </Button>
          </div>
          <Textarea aria-label={loadingDefault ? t.common.loading : 'System prompt...'}
            value={customMode ? systemPrompt : resolved.text}
            readOnly={!customMode}
            onChange={(e) => { onSystemPromptChange(e.target.value); setDirty(true) }}
            placeholder={loadingDefault ? t.common.loading : 'System prompt...'}
            className="ui-textarea"
            style={{ minHeight: '200px', fontSize: '12px', fontFamily: "'Inter', monospace", backgroundColor: customMode ? 'var(--color-surface)' : 'var(--color-surface-2)', color: 'var(--color-text)', borderColor: 'var(--color-border)' }}
          />
          <div className="flex items-center gap-2 mt-1.5 flex-wrap" style={{ fontSize: '12px', color: 'var(--color-text-muted)' }}>
            <span>≈{approxTokens(customMode ? systemPrompt : resolved.text).toLocaleString()} token</span>
            {!customMode && resolved.text && (
              <>
                <span>· hanya baca: </span>
                <Button variant="ghost" type="button" onClick={() => choosePrompt('__custom')}
                  style={{ borderRadius: 'var(--radius)',  fontSize: '12px', fontWeight: 600, border: '1px solid var(--color-border)', background: 'transparent', color: 'var(--color-text)', padding: '1px 6px', cursor: 'pointer', textTransform: 'none' }}>
                  Salin jadi teks series
                </Button>
                {resolved.preset && (
                  <Button variant="ghost" type="button" onClick={duplicateAndUse} className="flex items-center gap-1"
                    style={{ borderRadius: 'var(--radius)',  fontSize: '12px', fontWeight: 600, border: '1px solid var(--color-border)', background: 'transparent', color: 'var(--color-text)', padding: '1px 6px', cursor: 'pointer', textTransform: 'none' }}>
                    <Copy size={10} /> Duplikat preset & pakai
                  </Button>
                )}
              </>
            )}
          </div>
          <PromptPresetLibrary open={libraryOpen} onClose={() => setLibraryOpen(false)} onChanged={setPresets}
            initialId={resolved.preset?.id ?? preset} />
          <div className="mt-2 p-2.5" style={{ borderRadius: 'var(--radius)',  backgroundColor: 'var(--color-surface-2)', border: '1px solid var(--color-separator)', fontSize: '12px' }}>
            <div className="flex items-center gap-1 mb-1.5" style={{ fontWeight: 600, color: 'var(--color-text-muted)' }}>
              <Info size={11} /> {t.seriesSettings.templateVars}
            </div>
            <div className="space-y-0.5">
              {TEMPLATE_VARS.map((tv) => (
                <div key={tv.variable} className="flex items-start gap-2">
                  <code style={{ fontFamily: 'monospace', fontWeight: 500, color: 'var(--foreground)', backgroundColor: 'var(--card)', borderRadius: '4px', padding: '2px 5px', fontSize: '12px', whiteSpace: 'nowrap', flexShrink: 0 }}>
                    {tv.variable}
                  </code>
                  <span style={{ color: 'var(--color-text-muted)', fontSize: '12px' }}>{tv.description}</span>
                </div>
              ))}
            </div>
            <p style={{ marginTop: '6px', color: 'var(--color-text-subtle)', fontSize: '12px', lineHeight: 1.4 }}>
              {t.seriesSettings.templateVarsDesc}
            </p>
          </div>
        </div>

        <div style={{ height: '2px', backgroundColor: 'var(--color-separator)' }} />

        <div>
          <div className="flex items-center justify-between mb-1.5">
            <Label style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: 'normal', color: 'var(--color-text-muted)' }}>
              {t.seriesSettings.instructionPrompt}
              {!instructionsActive && (
                <span style={{ borderRadius: 'var(--radius)',  marginLeft: '8px', fontSize: '12px', fontWeight: 600, padding: '1px 6px', backgroundColor: 'var(--color-surface-2)', border: '1px solid var(--color-separator)', color: 'var(--color-text-subtle)', letterSpacing: 'normal' }}>
                  Tidak dipakai
                </span>
              )}
            </Label>
            {(isCustomInstructions || templateInUse) && (
              <div className="flex items-center gap-2">
                <span style={{ fontSize: '12px', fontWeight: 600, color: isCustomInstructions ? 'var(--fg-yellow,#FFEF33)' : 'var(--foreground)', background: isCustomInstructions ? 'var(--accent)' : 'var(--bg-green,#28E272)', padding: '2px 6px', textTransform: 'none' }}>
                  {isCustomInstructions ? t.seriesSettings.custom : t.seriesSettings.default}
                </span>
                {isCustomInstructions && (
                  <Button aria-label="Reset ke default template" variant="ghost"
                    type="button"
                    onClick={() => { onInstructionsChange(''); setDirty(true) }}
                    className="flex items-center gap-1"
                    style={{ borderRadius: 'var(--radius)',  fontSize: '12px', fontWeight: 600, color: 'var(--color-text-muted)', border: 'none', background: 'transparent', cursor: 'pointer', textTransform: 'none' }}
                    title="Reset ke default template"
                  >
                    <RotateCcw size={10} /> Reset
                  </Button>
                )}
              </div>
            )}
          </div>
          <Textarea aria-label={loadingDefault
              ? t.common.loading
              : effectiveDefaultInstructions
                ? 'Kosong → memakai template profil di bawah. Isi untuk menimpanya.'
                : 'Kosong → instructions tidak dikirim ke model.'}
            value={instructions}
            onChange={(e) => { onInstructionsChange(e.target.value); setDirty(true) }}
            placeholder={loadingDefault
              ? t.common.loading
              : effectiveDefaultInstructions
                ? 'Kosong → memakai template profil di bawah. Isi untuk menimpanya.'
                : 'Kosong → instructions tidak dikirim ke model.'}
            className="ui-textarea"
            style={{ minHeight: '80px', fontSize: '13px', backgroundColor: 'var(--color-surface)', color: 'var(--color-text)', borderColor: 'var(--color-border)' }}
          />
          {templateInUse ? (
            <div className="mt-2 px-2.5 py-2" style={{ borderRadius: 'var(--radius)',  border: '1px solid var(--color-separator)', backgroundColor: 'var(--color-surface-2)' }}>
              <div className="flex items-center justify-between gap-2 mb-1">
                <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text-muted)', textTransform: 'none', letterSpacing: 'normal' }}>
                  Template profil sedang dipakai
                </span>
                <Button variant="ghost"
                  type="button"
                  onClick={() => { onInstructionsChange(effectiveDefaultInstructions); setDirty(true) }}
                  style={{ borderRadius: 'var(--radius)',  fontSize: '12px', fontWeight: 600, border: '1px solid var(--color-border)', background: 'transparent', color: 'var(--color-text-muted)', padding: '2px 8px', cursor: 'pointer', textTransform: 'none', flexShrink: 0 }}
                >
                  Salin ke sini
                </Button>
              </div>
              <p style={{ fontSize: '12px', color: 'var(--color-text-subtle)', margin: 0, lineHeight: 1.5 }}>
                Untuk mematikan instructions di Semua series pada profil ini, kosongkan
                Instructions Template lewat menu Profile Templates.
              </p>
            </div>
          ) : (
            <p style={{ fontSize: '12px', color: 'var(--color-text-subtle)', marginTop: '4px' }}>
              {isCustomInstructions
                ? t.seriesSettings.instructionDesc
                : 'Tidak dipakai: system prompt jalan sendiri. Kosongkan saja jika sudah all-in-one.'}
            </p>
          )}
        </div>

        <div style={{ height: '2px', backgroundColor: 'var(--color-separator)' }} />

        <div>
          <div className="flex items-center justify-between mb-1.5">
            <div className="flex items-center gap-2">
              <Label style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: 'normal', color: 'var(--color-text-muted)' }}>{t.seriesSettings.maxTokens}</Label>
              <span style={{ borderRadius: 'var(--radius)',  fontSize: '12px', fontWeight: 600, padding: '1px 6px', backgroundColor: 'var(--color-surface-2)', border: '1px solid var(--color-separator)', color: 'var(--color-text-muted)', letterSpacing: 'normal' }}>
                output
              </span>
            </div>
            <span style={{ fontSize: '13px', fontWeight: 600, fontVariantNumeric: 'tabular-nums', color: 'var(--color-text)' }}>
              {formatTokens(maxTokens)}
            </span>
          </div>
          <div className="flex items-center gap-3">
            <Input
              aria-label="Maximum output tokens preset"
              type="range"
              min={0}
              max={MAX_TOKEN_PRESETS.length - 1}
              step={1}
              value={nearestPresetIndex(MAX_TOKEN_PRESETS, maxTokens)}
              onChange={(e) => { setMaxTokens(MAX_TOKEN_PRESETS[parseInt(e.target.value)]); setDirty(true) }}
              className="flex-1"
              style={{ accentColor: 'var(--fg-cyan,#00F7FF)' }}
            />
            <Input
              aria-label="Maximum output tokens"
              type="number"
              value={maxTokens}
              onChange={(e) => {
                const v = parseInt(e.target.value)
                setMaxTokens(isNaN(v) ? 16000 : Math.min(Math.max(v, 1000), MAX_TOKEN_LIMIT))
                setDirty(true)
              }}
              className="ui-input"
              style={{ width: '104px', padding: '4px 8px', fontSize: '12px', fontVariantNumeric: 'tabular-nums', backgroundColor: 'var(--color-surface)', color: 'var(--color-text)', borderColor: 'var(--color-border)' }}
              min={1000}
              max={MAX_TOKEN_LIMIT}
            />
          </div>
          <p style={{ fontSize: '12px', color: 'var(--color-text-subtle)', marginTop: '4px' }}>
            Batas panjang output per iterasi. Slider menempel ke preset; isi angka manual untuk nilai bebas.
          </p>
        </div>

        <div>
          <div className="flex items-center justify-between mb-1.5">
            <div className="flex items-center gap-2">
              <Label style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: 'normal', color: 'var(--color-text-muted)' }}>
                Context Window
              </Label>
              <span style={{ borderRadius: 'var(--radius)',  fontSize: '12px', fontWeight: 600, padding: '1px 6px', backgroundColor: 'var(--color-surface-2)', border: '1px solid var(--color-separator)', color: 'var(--color-text-muted)', letterSpacing: 'normal' }}>
                input
              </span>
            </div>
            <span style={{ fontSize: '13px', fontWeight: 600, fontVariantNumeric: 'tabular-nums', color: 'var(--color-text)' }}>
              {formatTokens(maxContext)}
            </span>
          </div>
          <div className="flex items-center gap-3">
            <Input
              aria-label="Context window preset"
              type="range"
              min={0}
              max={CONTEXT_PRESETS.length - 1}
              step={1}
              value={nearestPresetIndex(CONTEXT_PRESETS, maxContext)}
              onChange={(e) => { setMaxContext(CONTEXT_PRESETS[parseInt(e.target.value)]); setDirty(true) }}
              className="flex-1"
              style={{ accentColor: 'var(--fg-cyan,#00F7FF)' }}
            />
            <Input
              aria-label="Context window tokens"
              type="number"
              value={maxContext}
              onChange={(e) => {
                const v = parseInt(e.target.value)
                setMaxContext(isNaN(v) ? 128000 : Math.min(Math.max(v, 4000), CONTEXT_LIMIT))
                setDirty(true)
              }}
              className="ui-input"
              style={{ width: '104px', padding: '4px 8px', fontSize: '12px', fontVariantNumeric: 'tabular-nums', backgroundColor: 'var(--color-surface)', color: 'var(--color-text)', borderColor: 'var(--color-border)' }}
              min={4000}
              max={CONTEXT_LIMIT}
            />
          </div>
          <p style={{ fontSize: '12px', color: 'var(--color-text-subtle)', marginTop: '4px' }}>
            Total context window model. Indikator di chapter memakai sisa setelah dikurangi Max Tokens:{' '}
            <strong style={{ color: 'var(--color-text-muted)' }}>
              {formatTokens(Math.max(maxContext - Math.min(maxTokens, Math.floor(maxContext / 2)), 0))} untuk input
            </strong>.
          </p>
        </div>

        <div>
          <div className="flex items-center justify-between mb-1.5">
            <div className="flex items-center gap-2">
              <Label style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: 'normal', color: 'var(--color-text-muted)' }}>{t.seriesSettings.temperature}</Label>
              {tempMax === 2.0 && (
                <span style={{ fontSize: '12px', fontWeight: 600, padding: '1px 6px', backgroundColor: 'var(--bg-cyan,#00F7FF)', color: 'var(--on-accent,#111)', letterSpacing: 'normal' }}>
                  max 2.0 · DeepSeek
                </span>
              )}
              {temperatureIgnored && (
                <span
                  title={deepseekThinkingOn ? 'DeepSeek thinking mode aktif: temperature tidak berpengaruh' : (reqParams?.notes.join(' · ') || 'Model ini tidak menerima temperature')}
                  style={{ fontSize: '12px', fontWeight: 600, padding: '1px 6px', backgroundColor: 'var(--bg-yellow,#FFEF33)', color: 'var(--on-accent,#111)', letterSpacing: 'normal' }}
                >
                  {deepseekThinkingOn ? 'diabaikan · thinking On' : 'tidak dikirim · model'}
                </span>
              )}
            </div>
            <span style={{ fontSize: '13px', fontWeight: 600, fontVariantNumeric: 'tabular-nums', color: 'var(--color-text)' }}>{temperature.toFixed(1)}</span>
          </div>
          <div className="flex items-center gap-3">
            <Input aria-label="Temperature slider" type="range" min={0} max={tempMax} step={0.1} value={temperature} onChange={(e) => { setTemperature(parseFloat(e.target.value)); setDirty(true) }} className="flex-1" style={{ accentColor: 'var(--fg-cyan,#00F7FF)' }} />
            <Input aria-label="Temperature" type="number" value={temperature} onChange={(e) => { setTemperature(parseFloat(e.target.value) || 0.3); setDirty(true) }} className="ui-input" style={{ width: '70px', padding: '4px 8px', fontSize: '12px', fontVariantNumeric: 'tabular-nums', backgroundColor: 'var(--color-surface)', color: 'var(--color-text)', borderColor: 'var(--color-border)' }} min={0} max={tempMax} step={0.1} />
          </div>
        </div>

        <div style={{ borderRadius: 'var(--radius)',  border: '1px solid var(--color-border)', backgroundColor: 'var(--color-surface-2)' }}>
          <div className="flex items-center justify-between px-3 py-2.5">
            <div>
              <span style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: '0.4px', color: 'var(--color-text)' }}>
                Look Up
              </span>
              <p style={{ fontSize: '12px', color: 'var(--color-text-muted)', marginTop: '2px', lineHeight: 1.5 }}>
                {lookupEnabled
                  ? 'Bawa teks terjemahan + istilah bab sebelumnya sebagai acuan gaya. Rolling memory otomatis melewati bab yang sudah dibawa.'
                  : 'Bawa bab sebelumnya utuh agar suara narasi dan istilah konsisten di batas bab.'}
              </p>
            </div>
            <Switch aria-label="Look Up" checked={lookupEnabled} onCheckedChange={value => { setLookupEnabled(value); setDirty(true) }} className="ml-3" />
          </div>
          {lookupEnabled && (
            <div className="px-3 pb-3" style={{ borderTop: '1px solid var(--color-separator)', paddingTop: '10px' }}>
              <div className="flex items-center justify-between mb-1.5">
                <Label style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: '0.4px', color: 'var(--color-text-muted)' }}>
                  Jumlah bab
                </Label>
                <span style={{ fontSize: '13px', fontWeight: 600, fontVariantNumeric: 'tabular-nums', color: 'var(--color-text)' }}>
                  {lookupChapters}
                </span>
              </div>
              <div className="flex items-center gap-3">
                <Input
                  aria-label="Look up chapter count slider"
                  type="range" min={1} max={5} step={1} value={lookupChapters}
                  onChange={(e) => { setLookupChapters(parseInt(e.target.value)); setDirty(true) }}
                  className="flex-1" style={{ accentColor: 'var(--fg-orange,#FFCF77)' }}
                />
                <Input
                  aria-label="Look up chapter count"
                  type="number" min={1} max={10} value={lookupChapters}
                  onChange={(e) => { const v = parseInt(e.target.value); setLookupChapters(isNaN(v) ? 1 : Math.min(Math.max(v, 1), 10)); setDirty(true) }}
                  className="ui-input"
                  style={{ width: '58px', padding: '4px 8px', fontSize: '12px', fontVariantNumeric: 'tabular-nums', backgroundColor: 'var(--color-surface)', color: 'var(--color-text)', borderColor: 'var(--color-border)' }}
                />
              </div>
              <p style={{ fontSize: '12px', color: 'var(--color-text-subtle)', marginTop: '5px', lineHeight: 1.5 }}>
                Bab panjang (LN): 1 sudah cukup. Bab pendek (WN): 3 ke atas. Ada pagar 60K karakter: bab paling baru diprioritaskan.
              </p>
            </div>
          )}
        </div>

        <div className="flex items-center justify-between px-3 py-2.5" style={{ borderRadius: 'var(--radius)',  border: '1px solid var(--color-border)', backgroundColor: 'var(--color-surface-2)' }}>
          <div>
            <span style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: '0.4px', color: 'var(--color-text)' }}>
              Revision Pass
            </span>
            <p style={{ fontSize: '12px', color: 'var(--color-text-muted)', marginTop: '2px', lineHeight: 1.5 }}>
              {revisionPass
                ? 'Model membaca ulang draft-nya sendiri dan memperbaiki prosa: repetisi struktur, atribusi mubazir, ritme. +1 call per chapter.'
                : 'Pass kedua untuk kualitas prosa. Draft tetap dipakai kalau hasil revisi gagal cek struktur.'}
            </p>
          </div>
          <Switch aria-label="Revision pass" checked={revisionPass} onCheckedChange={value => { setRevisionPass(value); setDirty(true) }} className="ml-3" />
        </div>

        <div className="flex items-center justify-between px-3 py-2.5" style={{ borderRadius: 'var(--radius)',  border: '1px solid var(--color-border)', backgroundColor: 'var(--color-surface-2)' }}>
          <div>
            <span style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: '0.4px', color: 'var(--color-text)' }}>
              AutoFix CJK
            </span>
            <p style={{ fontSize: '12px', color: 'var(--color-text-muted)', marginTop: '2px' }}>
              {autoFixCjk
                ? 'Post-processing aktif: CJK noise diperbaiki per baris setelah tiap chapter (simbol seperti 「」 dikecualikan)'
                : 'Perbaiki sisa karakter CJK otomatis setelah translation, berbasis baris + konteks'}
            </p>
          </div>
          <Switch aria-label="AutoFix CJK" checked={autoFixCjk} onCheckedChange={value => { setAutoFixCjk(value); setDirty(true) }} className="ml-3" />
        </div>

        <div className="flex items-center justify-between px-3 py-2.5" style={{ borderRadius: 'var(--radius)',  border: '1px solid var(--color-border)', backgroundColor: 'var(--color-surface-2)' }}>
          <div>
            <span style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: '0.4px', color: 'var(--color-text)' }}>
              Ekstraksi glosarium (call terpisah)
            </span>
            <p style={{ fontSize: '12px', color: 'var(--color-text-muted)', marginTop: '2px', lineHeight: 1.5 }}>
              {glossaryExtraction
                ? 'Kalau terjemahan tidak menyertakan tabel glosarium, satu call tambahan mengekstrak istilah dari raw + terjemahan. Call ini tidak melihat glosarium series.'
                : 'Mati: istilah baru hanya diambil dari tabel yang ditulis model penerjemah (yang melihat glosarium). Bab tanpa tabel tidak menambah istilah.'}
            </p>
          </div>
          <Switch aria-label="Ekstraksi glosarium" checked={glossaryExtraction} onCheckedChange={value => { setGlossaryExtraction(value); setDirty(true) }} className="ml-3" />
        </div>

        <div className="flex items-center justify-between px-3 py-2.5" style={{ borderRadius: 'var(--radius)',  border: '1px solid var(--color-border)', backgroundColor: 'var(--color-surface-2)' }}>
          <div>
            <span style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: '0.4px', color: 'var(--color-text)' }}>
              {t.seriesSettings.glossaryPreFilter}
            </span>
            <p style={{ fontSize: '12px', color: 'var(--color-text-muted)', marginTop: '2px' }}>
              {t.seriesSettings.glossaryPreFilterDesc}
            </p>
          </div>
          <Switch aria-label="Glossary pre-filter" checked={glossaryPreFilter} onCheckedChange={value => { setGlossaryPreFilter(value); setDirty(true) }} className="ml-3" />
        </div>

        <div className="flex items-center justify-between px-3 py-2.5" style={{ borderRadius: 'var(--radius)',  border: '1px solid var(--color-border)', backgroundColor: 'var(--color-surface-2)' }}>
          <div>
            <span style={{ fontSize: '12px', fontWeight: 600, textTransform: 'none', letterSpacing: '0.4px', color: 'var(--color-text)' }}>
              Iteration Lock
            </span>
            <p style={{ fontSize: '12px', color: 'var(--color-text-muted)', marginTop: '2px' }}>
              {iterationLock
                ? 'Max 1 iterasi: aman untuk chapter yang muat dalam 1 output'
                : 'Multi-iterasi aktif: translator akan lanjutkan jika konten belum selesai'}
            </p>
          </div>
          <Switch aria-label="Iteration lock" checked={iterationLock} onCheckedChange={value => { setIterationLock(value); setDirty(true) }} className="ml-3" />
        </div>
      </div>

      <div style={{ borderTop: '1px solid var(--color-border)', padding: '12px 16px' }}>
        <Button variant="default" onClick={handleSave} disabled={loading} className="flex items-center justify-center gap-2 w-full" style={{ opacity: loading ? 0.5 : 1 }}>
          <Save size={16} />
          {loading ? t.common.saving : t.seriesSettings.saveSettings}
        </Button>
      </div>
    </div>
  )
}
