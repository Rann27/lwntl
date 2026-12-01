/**
 * McpSection: connect LWNTL to Antigravity through MCP.
 *
 * The agent in Antigravity (signed in with the user's Google AI plan) does the
 * translating; LWNTL's MCP server (mcp_server.py) hands it each chapter with the
 * rules and glossary, gates every part with the chapter checks, and stores the
 * result. Installing writes the `lwntl` entry into Antigravity's mcp_config.json
 * (backed up first) and copies the `lwntl-translate` skill; nothing happens
 * without the button.
 */

import { useEffect, useState } from 'react'
import { Check, Copy, Loader2, Plug, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { getMcpSetup, installMcpAntigravity } from '../api'
import type { McpSetup } from '../api'

const card: React.CSSProperties = { border: '1px solid var(--color-border)', borderRadius: 'var(--radius-lg, 12px)', backgroundColor: 'var(--color-surface)' }
const muted: React.CSSProperties = { fontSize: '12px', color: 'var(--color-text-muted)', lineHeight: 1.55 }
const code: React.CSSProperties = { fontFamily: 'monospace', fontSize: '12px', padding: '1px 5px', borderRadius: '4px', backgroundColor: 'var(--color-surface-2)', color: 'var(--color-text)' }

function StatusRow({ ok, label, path }: { ok: boolean; label: string; path: string }) {
  return (
    <div className="flex items-start gap-2">
      <span aria-hidden style={{ marginTop: '2px', color: ok ? 'var(--fg-green,#28E272)' : 'var(--color-text-muted)' }}>
        {ok ? <Check size={15} /> : <X size={15} />}
      </span>
      <div className="min-w-0">
        <p style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-text)' }}>{label}: {ok ? 'terpasang' : 'belum'}</p>
        <p style={{ ...muted, wordBreak: 'break-all' }}>{path}</p>
      </div>
    </div>
  )
}

export function McpSection() {
  const [setup, setSetup] = useState<McpSetup | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')
  const [copied, setCopied] = useState('')

  useEffect(() => {
    getMcpSetup().then(setSetup).catch(e => setErr(e instanceof Error ? e.message : String(e)))
  }, [])

  const install = async () => {
    setBusy(true); setErr(''); setMsg('')
    try {
      setSetup(await installMcpAntigravity())
      setMsg('Terpasang. Restart Antigravity (atau Refresh di Manage MCP Servers) supaya server dan skill-nya terbaca.')
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  const copy = async (key: string, text: string) => {
    try { await navigator.clipboard.writeText(text); setCopied(key); window.setTimeout(() => setCopied(''), 1500) } catch { /* clipboard blocked */ }
  }

  const installed = !!setup?.configInstalled && !!setup?.skillInstalled

  return (
    <div className="flex flex-col gap-5">
      <div className="p-6" style={card}>
        <h2 className="flex items-center gap-2 mb-2" style={{ fontFamily: 'var(--font-body)', fontWeight: 600, fontSize: '20px', color: 'var(--color-text)' }}>
          <Plug size={20} /> Antigravity (MCP)
        </h2>
        <p style={muted}>
          Terjemahkan memakai paket Google AI di Antigravity. Agent Antigravity yang menerjemahkan; LWNTL menyerahkan tiap bab
          beserta aturan preset, glosarium terfilter, dan ringkasan bab sebelumnya, lalu mengecek setiap setoran (ilustrasi, sisa
          huruf sumber, dialog atau penanda adegan yang hilang) dan menyimpannya seperti hasil terjemahan biasa. LWNTL sendiri
          tidak memanggil model apa pun di mode ini.
        </p>

        {setup && !setup.supported && (
          <p style={{ ...muted, color: 'var(--fg-orange,#FFB020)', marginTop: '10px' }}>
            Mode MCP butuh LWNTL yang dijalankan dari source (run.bat), bukan versi build.
          </p>
        )}

        {setup && (
          <div className="mt-4 flex flex-col gap-3">
            <StatusRow ok={setup.configInstalled} label="Server MCP di Antigravity" path={setup.configPath} />
            <StatusRow ok={setup.skillInstalled} label={`Skill /${setup.skillName}`} path={setup.skillPath} />
            {setup.configError && <p style={{ ...muted, color: 'var(--fg-red,#FF3C3C)' }}>{setup.configError}</p>}
          </div>
        )}

        <div className="mt-4 flex flex-wrap items-center gap-2">
          <Button onClick={install} disabled={busy || !setup?.supported} className="gap-1.5">
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Plug size={14} />}
            {installed ? 'Perbarui pemasangan' : 'Pasang ke Antigravity'}
          </Button>
          <span style={muted}>mcp_config.json yang ada dicadangkan dulu ke .json.bak; server lain di dalamnya tidak diubah.</span>
        </div>
        {err && <p style={{ fontSize: '12px', fontWeight: 600, color: 'var(--fg-red,#FF3C3C)', marginTop: '8px' }}>{err}</p>}
        {msg && <p style={{ fontSize: '12px', fontWeight: 600, color: 'var(--fg-green,#28E272)', marginTop: '8px' }}>✓ {msg}</p>}
      </div>

      <div className="p-6" style={card}>
        <h3 style={{ fontWeight: 600, fontSize: '15px', color: 'var(--color-text)', marginBottom: '8px' }}>Cara memakai</h3>
        <ol className="flex flex-col gap-2" style={{ ...muted, paddingLeft: '18px', listStyle: 'decimal' }}>
          <li>Pasang, lalu restart Antigravity.</li>
          <li>
            Izinkan alat LWNTL sekali supaya agent tidak minta persetujuan di setiap bab: tambahkan{' '}
            <code style={code}>{setup?.permission ?? 'mcp(lwntl/*)'}</code> ke daftar izin Antigravity.
            {setup && (
              <Button variant="ghost" size="xs" className="ml-1 gap-1" onClick={() => copy('perm', setup.permission)}>
                <Copy size={11} /> {copied === 'perm' ? 'Tersalin' : 'Salin'}
              </Button>
            )}
          </li>
          <li>Di chat agent Antigravity, ketik <code style={code}>/lwntl-translate</code> diikuti judul series. Profil yang dipakai adalah profil yang sedang aktif di LWNTL.</li>
          <li>LWNTL boleh tetap terbuka: status bab berganti jadi Done secara live. Bab yang sedang diterjemahkan di LWNTL tidak akan disentuh agent.</li>
          <li>Setelah semua bab, agent menjalankan QA pass (scan, perbaikan aman, cek ke sumber). Ekspor DOCX dari LWNTL seperti biasa.</li>
        </ol>
      </div>

      {setup && (
        <div className="p-6" style={card}>
          <div className="flex items-center justify-between gap-2" style={{ marginBottom: '8px' }}>
            <h3 style={{ fontWeight: 600, fontSize: '15px', color: 'var(--color-text)' }}>Konfigurasi manual</h3>
            <Button variant="outline" size="xs" className="gap-1" onClick={() => copy('snippet', setup.snippet)}>
              <Copy size={11} /> {copied === 'snippet' ? 'Tersalin' : 'Salin JSON'}
            </Button>
          </div>
          <p style={muted}>Untuk klien MCP lain, atau kalau mcp_config.json ingin diedit sendiri.</p>
          <pre aria-label="Konfigurasi MCP" style={{ ...code, display: 'block', padding: '10px 12px', marginTop: '8px', whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{setup.snippet}</pre>
        </div>
      )}
    </div>
  )
}
