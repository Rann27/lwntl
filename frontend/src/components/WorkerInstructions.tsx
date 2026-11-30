/**
 * WorkerInstructions: extra prompt rules for one worker's model.
 *
 * Some models have habits the series prompt does not cure (copying the source's
 * ―― as dashes, leaking CJK characters). Rules written here travel with the
 * chapter text only for requests on this worker, and the dash clean-up rewrites
 * the finished translation, so other workers and the built-in presets stay
 * untouched.
 */

import { Textarea } from '@/components/ui/textarea'
import { Switch } from '@/components/ui/switch'
import { Button } from '@/components/ui/button'
import { Wand2 } from 'lucide-react'
import type { WorkerProfile } from '../types'

// Phrased as what to write, never naming the dash: in testing with HY4 Flash, rules
// that named the dash raised its count (47 -> 63 per 1,000 words), while this
// positive phrasing, sent with the chapter, cut it by a third. The rest is handled
// by the dash clean-up switch.
export const DASH_CJK_TEMPLATE = `Write punctuation the way a carefully edited published novel in the target language does: pauses inside a sentence take commas, explanations take a colon or a new sentence, and speech that trails off takes an ellipsis (...). Replace the Japanese or Chinese punctuation of the source with the target language's own equivalents.

The output must not contain a single Chinese or Japanese character, not even inside a word, a name, or a sound effect. Translate it, or romanize it if it is a name.`

export function WorkerInstructions({ worker, onChange, onDashCleanup, onStutterCleanup }: {
  worker: WorkerProfile
  onChange: (text: string) => void
  onDashCleanup: (on: boolean) => void
  onStutterCleanup: (on: boolean) => void
}) {
  const text = worker.promptAddendum ?? ''
  return (
    <details className="mt-2 rounded-lg px-3 py-2" style={{ border: '1px solid var(--color-border)', backgroundColor: 'var(--color-surface)' }}
      open={!!text || !!worker.dashCleanup || !!worker.stutterCleanup || undefined}>
      <summary className="cursor-pointer select-none" style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text)' }}>
        Perbaikan khusus model{text || worker.dashCleanup || worker.stutterCleanup ? '' : ' (opsional)'}
      </summary>
      <div className="mt-2 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text)' }}>Rapikan dash otomatis</p>
          <p style={{ fontSize: '11px', color: 'var(--color-text-muted)', lineHeight: 1.45 }}>
            Tanpa AI, setelah tiap bab selesai: dash di tengah kalimat jadi koma, dash dari sumber (――) dibuang,
            ucapan yang terpotong tetap. Untuk model yang memakai dash berlebihan (mis. HY4).
          </p>
        </div>
        <Switch aria-label={`Rapikan dash otomatis: ${worker.label}`} checked={!!worker.dashCleanup}
          onCheckedChange={onDashCleanup} className="mt-0.5 shrink-0" />
      </div>
      <div className="mt-2 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text)' }}>Rapikan gagap otomatis</p>
          <p style={{ fontSize: '11px', color: 'var(--color-text-muted)', lineHeight: 1.45 }}>
            Tanpa AI, hanya di dialog: koma gagap yang tersalin dari sumber jadi tanda hubung ("Fe, Fento" → "Fe-Fento",
            "Fen, to" → "Fen-to"). Koma yang wajar ("No, nothing") tidak disentuh.
          </p>
        </div>
        <Switch aria-label={`Rapikan gagap otomatis: ${worker.label}`} checked={!!worker.stutterCleanup}
          onCheckedChange={onStutterCleanup} className="mt-0.5 shrink-0" />
      </div>
      <p style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text)', marginTop: '10px' }}>
        Instruksi khusus{text ? ` (${text.length} karakter)` : ''}
      </p>
      <p style={{ fontSize: '11px', color: 'var(--color-text-muted)', lineHeight: 1.45, marginTop: '4px' }}>
        Dikirim bersama teks bab, hanya untuk request dari worker ini. Cocok untuk kebiasaan buruk satu model
        tanpa mengubah preset atau worker lain.
      </p>
      <Textarea aria-label={`Instruksi khusus: ${worker.label}`} value={text} onChange={e => onChange(e.target.value)}
        placeholder="Contoh: Pakai koma untuk jeda di dalam kalimat."
        className="mt-2 min-h-24 text-xs" style={{ fontFamily: 'monospace' }} />
      <div className="mt-1.5 flex flex-wrap items-center gap-2">
        <Button type="button" variant="outline" size="xs" className="gap-1"
          onClick={() => onChange(text.includes('carefully edited published novel') ? text : (text.trim() ? `${text.trim()}\n\n${DASH_CJK_TEMPLATE}` : DASH_CJK_TEMPLATE))}
          title="Tanda baca ala novel terbitan dan larangan huruf CJK, untuk model seperti HY4">
          <Wand2 size={11} /> Template: tanda baca & CJK
        </Button>
        {text && (
          <Button type="button" variant="ghost" size="xs" onClick={() => onChange('')}>Kosongkan</Button>
        )}
      </div>
    </details>
  )
}
