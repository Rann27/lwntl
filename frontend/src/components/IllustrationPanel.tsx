/**
 * IllustrationPanel: put illustrations back where the source has them.
 *
 * When the model drops a placeholder the translator reinserts it. Before the CRLF
 * fix that reinsertion counted paragraphs wrong and put the image under the
 * chapter title. This panel finds images far from their source position (or
 * missing), lets the series' worker match the source lines around each image to
 * the translated paragraphs, and moves only the ones the user ticks. Text is
 * never changed; each changed chapter is archived to version history first.
 */

import { useMemo, useState } from 'react'
import { Loader2, Image as ImageIcon, ChevronUp, ChevronDown, Sparkles, Search } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { illustrationPreview, illustrationApply } from '../api'
import type { IllustrationPreview, IllustrationProposal } from '../api'

const box: React.CSSProperties = { border: '1px solid var(--color-border)', padding: '10px 12px', backgroundColor: 'var(--color-surface)' }
const muted: React.CSSProperties = { fontSize: '11px', color: 'var(--color-text-muted)', lineHeight: 1.5 }

const keyOf = (p: IllustrationProposal) => `${p.chapterId}|${p.id}`

function Badge({ tone, children }: { tone: 'green' | 'orange' | 'muted'; children: React.ReactNode }) {
  const color = tone === 'green' ? 'var(--fg-green,#28E272)' : tone === 'orange' ? 'var(--fg-orange,#FFB020)' : 'var(--color-text-muted)'
  return (
    <span style={{ fontSize: '10px', fontWeight: 600, padding: '0 6px', border: `1px solid ${color}`, color, borderRadius: 'var(--radius)' }}>
      {children}
    </span>
  )
}

function Spot({ before, after, marker }: { before: string; after: string; marker: string }) {
  return (
    <div style={{ fontSize: '11px', lineHeight: 1.5 }}>
      <div style={{ color: 'var(--color-text-muted)' }}>{before || '(awal bab)'}</div>
      <div style={{ fontWeight: 600, color: 'var(--color-text)', margin: '2px 0' }}>▸ {marker}</div>
      <div style={{ color: 'var(--color-text-muted)' }}>{after || '(akhir bab)'}</div>
    </div>
  )
}

export function IllustrationPanel({ seriesId, disabled, onApplied }: {
  seriesId: string
  disabled?: boolean
  onApplied: () => void
}) {
  const [result, setResult] = useState<IllustrationPreview | null>(null)
  const [busy, setBusy] = useState<'scan' | 'apply' | null>(null)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [slots, setSlots] = useState<Record<string, number>>({})

  const run = async (useAi: boolean) => {
    setBusy('scan'); setErr(''); setMsg(''); setResult(null)
    try {
      const r = await illustrationPreview(seriesId, useAi)
      setResult(r)
      setPicked(new Set(r.items.filter(p => p.sure).map(keyOf)))
      setSlots(Object.fromEntries(r.items.map(p => [keyOf(p), p.toSlot])))
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(null) }
  }

  const apply = async () => {
    if (!result) return
    setBusy('apply'); setErr('')
    try {
      const items = result.items.filter(p => picked.has(keyOf(p)))
        .map(p => ({ chapterId: p.chapterId, id: p.id, slot: slots[keyOf(p)] ?? p.toSlot, fingerprint: p.fingerprint }))
      const r = await illustrationApply(seriesId, items)
      setMsg(`${r.moved} ilustrasi dipindahkan di ${r.chapters} bab. Versi sebelumnya tersimpan di riwayat bab.`
        + (r.skipped.length ? ` Dilewati: ${r.skipped.join('; ')}.` : ''))
      setResult(null)
      onApplied()
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(null) }
  }

  // Slots the panel can show both neighbours for: inside the paragraphs sent along.
  const range = (p: IllustrationProposal): [number, number] => {
    const first = p.around[0]?.n ?? p.toSlot
    const last = p.around[p.around.length - 1]?.n ?? p.toSlot
    return [first === 1 ? 0 : first, last]
  }

  const nudge = (p: IllustrationProposal, delta: number) => {
    const k = keyOf(p)
    const cur = slots[k] ?? p.toSlot
    const [lo, hi] = range(p)
    const next = Math.min(hi, Math.max(lo, cur + delta))
    setSlots(prev => ({ ...prev, [k]: next }))
    setPicked(prev => new Set(prev).add(k))
  }

  const pickedCount = useMemo(() => result ? result.items.filter(p => picked.has(keyOf(p))).length : 0, [result, picked])

  return (
    <div className="flex flex-col gap-3">
      <p style={{ fontSize: '12px', color: 'var(--color-text-muted)', lineHeight: 1.6 }}>
        Cari ilustrasi yang posisinya jauh dari posisinya di raw (misalnya jatuh tepat di bawah judul bab) atau hilang dari terjemahan.
        AI dari worker series mencocokkan baris sumber di sekitar tiap gambar dengan paragraf terjemahan, lalu memeriksa ulang jawabannya.
        Teks tidak diubah, hanya baris placeholder yang dipindah. Setiap bab yang berubah diarsipkan dulu ke riwayat versinya.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="default" onClick={() => run(true)} disabled={!!busy} className="flex items-center gap-1.5"
          style={{ fontSize: '12px' }}>
          {busy === 'scan' ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />}
          Periksa dengan AI
        </Button>
        <Button variant="outline" onClick={() => run(false)} disabled={!!busy} className="flex items-center gap-1.5"
          style={{ fontSize: '12px' }} title="Tanpa token: posisi hanya diperkirakan dari panjang teks">
          <Search size={13} /> Periksa tanpa AI
        </Button>
        {busy === 'scan' && <span style={muted}>Memeriksa… tiap gambar yang meragukan butuh 1–4 panggilan AI.</span>}
      </div>
      {err && <p style={{ fontSize: '12px', color: 'var(--fg-red,#FF3C3C)', fontWeight: 600 }}>{err}</p>}
      {msg && <p style={{ fontSize: '12px', color: 'var(--fg-green,#28E272)', fontWeight: 600 }}>✓ {msg}</p>}

      {result && (
        <>
          <p style={muted}>
            {result.items.length === 0
              ? `Semua ilustrasi sudah di posisinya${result.checkedChapters ? ` (${result.checkedChapters} bab diperiksa ulang)` : ''}.`
              : `${result.items.length} ilustrasi perlu dipindah${result.worker ? ` · dicek dengan ${result.worker}` : ' · posisi perkiraan, tanpa AI'}. `
                + 'Yang bertanda "Pasti" sudah dicentang; yang "Perlu dicek" periksa dulu, geser dengan ▲▼ bila perlu.'}
          </p>
          {result.errors.length > 0 && <p style={{ fontSize: '11px', color: 'var(--fg-orange,#FFB020)' }}>{result.errors.join(' · ')}</p>}

          {result.items.map(p => {
            const k = keyOf(p)
            const slot = slots[k] ?? p.toSlot
            const at = (n: number) => p.around.find(a => a.n === n)?.text
            const [lo, hi] = range(p)
            const before = slot === p.toSlot ? p.to.before : slot === 0 ? '' : (at(slot) ?? '…')
            const after = slot === p.toSlot ? p.to.after : (at(slot + 1) ?? '…')
            const file = p.placeholder.replace(/^.*?:\s*/, '') || p.placeholder
            return (
              <div key={k} style={{ ...box, borderLeft: `3px solid ${picked.has(k) ? 'var(--fg-green,#28E272)' : 'var(--color-border)'}` }}>
                <div className="flex items-center gap-2 flex-wrap" style={{ marginBottom: '6px' }}>
                  <Input type="checkbox" aria-label={`Pindahkan ${file} di bab ${p.chapterNumber}`} checked={picked.has(k)}
                    style={{ width: '14px', height: '14px', accentColor: 'var(--fg-green,#28E272)' }}
                    onChange={e => setPicked(prev => { const n = new Set(prev); e.target.checked ? n.add(k) : n.delete(k); return n })} />
                  <ImageIcon size={13} />
                  <span style={{ fontSize: '12px', fontWeight: 600 }}>Bab {p.chapterNumber}</span>
                  <span style={{ fontSize: '11px', fontFamily: 'monospace', color: 'var(--color-text-muted)' }}>{file}</span>
                  <Badge tone="muted">{p.kind === 'missing' ? 'Hilang' : 'Salah tempat'}</Badge>
                  {p.method === 'estimate'
                    ? <Badge tone="orange">Perkiraan</Badge>
                    : p.sure ? <Badge tone="green">Pasti</Badge> : <Badge tone="orange">Perlu dicek</Badge>}
                </div>
                <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))' }}>
                  <div>
                    <div style={{ ...muted, fontWeight: 600 }}>Di raw ({p.sourcePercent}%)</div>
                    <Spot before={p.sourceBefore} after={p.sourceAfter} marker="gambar" />
                  </div>
                  <div>
                    <div style={{ ...muted, fontWeight: 600 }}>
                      {p.kind === 'missing' ? 'Sekarang' : `Sekarang (${p.fromPercent}%)`}
                    </div>
                    {p.from
                      ? <Spot before={p.from.before} after={p.from.after} marker="gambar" />
                      : <p style={muted}>Tidak ada di terjemahan.</p>}
                  </div>
                  <div>
                    <div className="flex items-center gap-1" style={{ ...muted, fontWeight: 600 }}>
                      Usulan{slot === p.toSlot ? ` (${p.toPercent}%)` : ' (digeser)'}
                      <Button variant="ghost" size="xs" aria-label="Geser ke atas satu paragraf" title="Satu paragraf ke atas"
                        onClick={() => nudge(p, -1)} disabled={slot <= lo}><ChevronUp size={12} /></Button>
                      <Button variant="ghost" size="xs" aria-label="Geser ke bawah satu paragraf" title="Satu paragraf ke bawah"
                        onClick={() => nudge(p, 1)} disabled={slot >= hi}><ChevronDown size={12} /></Button>
                    </div>
                    <Spot before={before} after={after} marker="gambar di sini" />
                  </div>
                </div>
              </div>
            )
          })}

          {result.items.length > 0 && (
            <div className="flex items-center justify-between">
              <span style={muted}>{pickedCount} dipilih{disabled ? ' · series sedang diproses' : ''}</span>
              <Button variant="default" onClick={apply} disabled={!!busy || disabled || pickedCount === 0}
                className="flex items-center gap-1.5"
                style={{ backgroundColor: 'var(--bg-green,#28E272)', color: 'var(--on-accent,#111)', fontSize: '12px', opacity: (busy || disabled || pickedCount === 0) ? 0.5 : 1 }}>
                {busy === 'apply' ? <Loader2 size={13} className="animate-spin" /> : <ImageIcon size={13} />}
                Pindahkan ilustrasi
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  )
}
