/**
 * CorrectionsPanel: apply a reviewer's correction prompt to the translations.
 *
 * The reviewer reads the exported .docx and points at its paragraph numbers
 * ("#3254", "298, 314, …", 0-based). LWNTL rebuilds the same export in memory and
 * maps each number to the chapter paragraph it came from (or reads a reviewed
 * .docx and locates its paragraphs by text). The series' worker splits the prompt
 * into fixes and rewrites each target paragraph with its source lines at hand.
 * Nothing is saved until the user applies the ticked fixes; each changed chapter
 * is archived to version history first.
 */

import { useMemo, useState } from 'react'
import { Loader2, ListChecks, Wand2, FileText, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { correctionsPrepare, correctionsApply, pickDocxFile } from '../api'
import type { CorrectionPreview, CorrectionRow } from '../api'

const box: React.CSSProperties = { border: '1px solid var(--color-border)', padding: '10px 12px', backgroundColor: 'var(--color-surface)' }
const muted: React.CSSProperties = { fontSize: '11px', color: 'var(--color-text-muted)', lineHeight: 1.5 }

const keyOf = (r: CorrectionRow) => `${r.item}|${r.docxIndex}`
const isSafe = (r: CorrectionRow) => r.status === 'ready' && !!r.changed && r.quoteMatches !== false && !r.note

function Badge({ tone, children }: { tone: 'green' | 'orange' | 'red' | 'muted'; children: React.ReactNode }) {
  const color = { green: 'var(--fg-green,#28E272)', orange: 'var(--fg-orange,#FFB020)', red: 'var(--fg-red,#FF3C3C)', muted: 'var(--color-text-muted)' }[tone]
  return <span style={{ fontSize: '10px', fontWeight: 600, padding: '0 6px', border: `1px solid ${color}`, color, borderRadius: 'var(--radius)' }}>{children}</span>
}

export function CorrectionsPanel({ seriesId, disabled, onApplied }: {
  seriesId: string
  disabled?: boolean
  onApplied: () => void
}) {
  const [prompt, setPrompt] = useState('')
  const [docx, setDocx] = useState<{ path: string; name: string } | null>(null)
  const [writeDocx, setWriteDocx] = useState(true)
  const [busy, setBusy] = useState<'prepare' | 'apply' | null>(null)
  const [preview, setPreview] = useState<CorrectionPreview | null>(null)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [edits, setEdits] = useState<Record<string, string>>({})
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')

  const prepare = async () => {
    setBusy('prepare'); setErr(''); setMsg(''); setPreview(null)
    try {
      const res = await correctionsPrepare(seriesId, prompt, docx?.path)
      setPreview(res)
      setPicked(new Set(res.rows.filter(isSafe).map(keyOf)))
      setEdits({})
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(null) }
  }

  const apply = async () => {
    if (!preview) return
    setBusy('apply'); setErr('')
    try {
      const rows = preview.rows.filter(r => picked.has(keyOf(r)) && r.chapterId != null && r.para != null)
        .map(r => ({ chapterId: r.chapterId!, para: r.para!, before: r.before ?? '', after: edits[keyOf(r)] ?? r.after ?? '',
          docxIndex: r.docxIndex, docxText: r.docxText ?? '' }))
      const toFile = preview.docxPath && writeDocx ? preview.docxPath : undefined
      const res = await correctionsApply(seriesId, rows, toFile)
      const skipped = [...res.skipped, ...(res.docx?.skipped ?? [])]
      setMsg(`${res.applied} koreksi diterapkan di ${res.chapters} bab (versi sebelumnya di riwayat bab).`
        + (res.docx ? ` ${res.docx.written} paragraf ditulis ke ${docx?.name ?? 'docx'}; cadangannya ${res.docx.backup.split(/[\\/]/).pop()}.` : '')
        + (skipped.length ? ` Dilewati: ${skipped.join('; ')}.` : ''))
      setPreview(null)
      onApplied()
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(null) }
  }

  const groups = useMemo(() => {
    if (!preview) return []
    return preview.items.map((it, i) => ({ ...it, index: i, rows: preview.rows.filter(r => r.item === i) }))
  }, [preview])
  const pickedCount = preview ? preview.rows.filter(r => picked.has(keyOf(r))).length : 0

  return (
    <div className="flex flex-col gap-3">
      <p style={{ fontSize: '12px', color: 'var(--color-text-muted)', lineHeight: 1.6 }}>
        Tempel prompt koreksi dari reviewer yang menyebut nomor paragraf docx hasil ekspor (mis. <code>#3254</code>, dihitung dari 0).
        LWNTL membuat ulang ekspor yang sama lalu mencari bab dan paragraf asal tiap nomor; worker series memecah prompt
        menjadi butir dan menulis ulang tiap paragraf dengan baris sumbernya. Tidak ada yang disimpan sebelum kamu menerapkan.
      </p>
      <Textarea aria-label="Prompt koreksi" value={prompt} onChange={e => setPrompt(e.target.value)}
        placeholder={'1. #3254: Remove the em dash after "Luka" …'} className="min-h-32 text-xs" style={{ fontFamily: 'monospace' }} />
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" className="gap-1.5" title={docx?.path}
          onClick={async () => { try { const r = await pickDocxFile(); if (!r.cancelled) setDocx({ path: r.path, name: r.name ?? r.path }) } catch (e) { setErr(e instanceof Error ? e.message : String(e)) } }}>
          <FileText size={13} /> {docx ? docx.name : 'Pilih docx yang direview (opsional)'}
        </Button>
        {docx && (
          <Button variant="ghost" size="sm" aria-label="Lepas docx" onClick={() => setDocx(null)}>
            <X size={13} />
          </Button>
        )}
        <Button onClick={prepare} disabled={!!busy || !prompt.trim()} className="gap-1.5">
          {busy === 'prepare' ? <Loader2 size={13} className="animate-spin" /> : <ListChecks size={13} />}
          Siapkan koreksi
        </Button>
      </div>
      {docx && (
        <label className="flex items-center gap-2" style={{ fontSize: '12px', color: 'var(--color-text)', cursor: 'pointer' }}>
          <Input type="checkbox" checked={writeDocx} onChange={e => setWriteDocx(e.target.checked)}
            style={{ width: '14px', height: '14px', accentColor: 'var(--fg-green,#28E272)' }} />
          Terapkan juga ke file {docx.name} (disalin dulu ke .bak.docx; tutup file-nya di Word sebelum menerapkan)
        </label>
      )}
      <p style={muted}>
        Tanpa docx, nomornya dicocokkan dengan ekspor dari data sekarang: tepat selama bab belum diubah sejak ekspor yang direview.
        Dengan docx, paragrafnya dicari lewat teksnya. Biaya: 1 panggilan untuk membaca prompt + 1 per paragraf.
      </p>
      {busy === 'prepare' && <p style={muted}>Menyiapkan… beberapa puluh paragraf bisa butuh satu-dua menit.</p>}
      {err && <p style={{ fontSize: '12px', fontWeight: 600, color: 'var(--fg-red,#FF3C3C)' }}>{err}</p>}
      {msg && <p style={{ fontSize: '12px', fontWeight: 600, color: 'var(--fg-green,#28E272)' }}>✓ {msg}</p>}

      {preview && (
        <>
          <p style={muted}>
            {preview.rows.length} paragraf dari {preview.items.length} butir{preview.worker ? ` · ditulis ulang oleh ${preview.worker}` : ''}
            {' · '}nomor dicocokkan dengan {preview.mapSource === 'reviewed' ? 'docx yang direview' : 'ekspor dari data sekarang'}.
            Yang aman sudah dicentang; periksa yang bertanda kuning atau merah.
          </p>
          {groups.map(g => (
            <div key={g.index} style={box}>
              <p style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text)', marginBottom: '6px' }}>{g.index + 1}. {g.instruction}</p>
              <div className="flex flex-col gap-2">
                {g.rows.map(r => {
                  const k = keyOf(r)
                  const value = edits[k] ?? r.after ?? ''
                  return (
                    <div key={k} style={{ borderTop: '1px dashed var(--color-border)', paddingTop: '6px' }}>
                      <div className="flex items-center gap-2 flex-wrap">
                        <Input type="checkbox" aria-label={`Terapkan koreksi paragraf ${r.docxIndex}`} checked={picked.has(k)}
                          disabled={r.status !== 'ready'} style={{ width: '14px', height: '14px', accentColor: 'var(--fg-green,#28E272)' }}
                          onChange={e => setPicked(prev => { const n = new Set(prev); e.target.checked ? n.add(k) : n.delete(k); return n })} />
                        <span style={{ fontSize: '11px', fontFamily: 'monospace', color: 'var(--color-text)' }}>
                          #{r.docxIndex}{r.chapterNumber != null ? ` → Bab ${r.chapterNumber} ¶${r.para}` : ''}
                        </span>
                        {r.status === 'unresolved' && <Badge tone="red">Tidak ditemukan</Badge>}
                        {r.status === 'error' && <Badge tone="red">Gagal</Badge>}
                        {r.status === 'ready' && r.changed === false && <Badge tone="orange">Tidak berubah</Badge>}
                        {r.quoteMatches === false && <Badge tone="orange">Kutipan tidak ada di paragraf</Badge>}
                        {r.note && r.status === 'ready' && <Badge tone="orange">Perlu dicek</Badge>}
                        {isSafe(r) && <Badge tone="green">Siap</Badge>}
                      </div>
                      {r.note && <p style={{ ...muted, marginTop: '2px' }}>{r.note}</p>}
                      {r.before != null && (
                        <p style={{ fontSize: '12px', color: 'var(--fg-red,#FF3C3C)', textDecoration: 'line-through', whiteSpace: 'pre-wrap', marginTop: '4px' }}>{r.before}</p>
                      )}
                      {r.status === 'ready' && (
                        <Textarea aria-label={`Hasil koreksi paragraf ${r.docxIndex}`} value={value}
                          onChange={e => { setEdits(prev => ({ ...prev, [k]: e.target.value })); setPicked(prev => new Set(prev).add(k)) }}
                          className="mt-1 min-h-14 text-xs" style={{ color: 'var(--color-text)' }} />
                      )}
                      {r.status === 'unresolved' && r.docxText && <p style={{ ...muted, marginTop: '2px' }}>Teks di docx: {r.docxText}</p>}
                    </div>
                  )
                })}
              </div>
            </div>
          ))}
          <div className="flex items-center justify-between">
            <span style={muted}>{pickedCount} dipilih{disabled ? ' · series sedang diproses' : ''}</span>
            <Button onClick={apply} disabled={!!busy || disabled || pickedCount === 0} className="gap-1.5"
              style={{ backgroundColor: 'var(--bg-green,#28E272)', color: 'var(--on-accent,#111)', opacity: (busy || disabled || pickedCount === 0) ? 0.5 : 1 }}>
              {busy === 'apply' ? <Loader2 size={13} className="animate-spin" /> : <Wand2 size={13} />}
              Terapkan koreksi
            </Button>
          </div>
        </>
      )}
    </div>
  )
}
