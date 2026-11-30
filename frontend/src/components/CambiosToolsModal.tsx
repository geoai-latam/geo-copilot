/**
 * PR 9 (pinning): «N herramientas cambiaron». Lo que cambió en cada herramienta de un servidor
 * respecto de lo aprobado —resaltando lo GEO, que decide qué geometría del usuario sale hacia el
 * servidor— y «Aprobar todas», que aprueba exactamente lo que se ve (si el servidor cambió entre
 * ver y aprobar, el backend responde 409: se recarga y se vuelve a revisar).
 */
import { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, Check, Loader2, MapPin, X } from 'lucide-react'

import { ApiError, mcpApi, type CambiosServidor, type McpServerStatus } from '@/services/api'
import { resumenCambios, valorDiff } from './connections.helpers'

interface Props {
  server: string
  onCerrar: () => void
  onAprobadas: () => void
}

export function CambiosToolsModal({ server, onCerrar, onAprobadas }: Props) {
  const [cambios, setCambios] = useState<CambiosServidor | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [aprobando, setAprobando] = useState(false)

  const cargar = useCallback(() => {
    mcpApi.changes(server).then(setCambios).catch((e) => setError(e instanceof Error ? e.message : String(e)))
  }, [server])
  useEffect(cargar, [cargar])

  const aprobarTodas = async () => {
    if (!cambios) return
    setAprobando(true)
    setError(null)
    try {
      await mcpApi.approveAll(server, Object.fromEntries(cambios.tools.map((t) => [t.tool, t.huella])))
      onAprobadas()
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setError('El servidor cambió mientras revisabas: estos son los cambios de ahora. Revísalos de nuevo.')
        cargar()
      } else {
        setError(e instanceof Error ? e.message : String(e))
      }
    } finally {
      setAprobando(false)
    }
  }

  const n = cambios?.tools.length ?? 0
  return (
    <div className="modal-backdrop" onClick={onCerrar}>
      <div className="modal" role="dialog" aria-label={`Cambios en ${server}`} data-testid="modal-cambios"
           onClick={(e) => e.stopPropagation()} style={{ maxWidth: 720 }}>
        <div className="modal-head">
          <AlertTriangle className="w-4 h-4" style={{ color: 'var(--warn)' }} />
          <h3>{cambios ? `${n} ${n === 1 ? 'herramienta cambió' : 'herramientas cambiaron'} en ${server}` : 'Cambios'}</h3>
          <button className="icon-btn close" onClick={onCerrar} aria-label="Cerrar"><X className="w-4 h-4" /></button>
        </div>
        <div className="modal-body" style={{ maxHeight: '60vh', overflowY: 'auto' }}>
          {error && <div className="chip danger" role="alert" style={{ whiteSpace: 'normal', marginBottom: 8 }}>{error}</div>}
          {!cambios && !error && <p><Loader2 className="w-4 h-4 animate-spin" /> Leyendo los cambios…</p>}
          {cambios && (
            <>
              <p className="imgp-hint" data-testid="resumen-cambios">
                {resumenCambios(cambios)}. Se aprueba exactamente lo que ves; lo marcado <strong>geo</strong> cambia
                qué geometría del mapa se envía al servidor.
              </p>
              <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: 10 }}>
                {cambios.tools.map((t) => (
                  <li key={t.tool} data-testid="tool-cambiada" data-tool={t.tool}
                      style={{ borderTop: '1px solid var(--border)', paddingTop: 6 }}>
                    <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                      <code style={{ fontSize: 12 }}>{t.tool}</code>
                      <span className={`chip ${t.tipo === 'nueva' ? '' : 'warn'}`}>{t.tipo}</span>
                      {t.geo && <span className="chip danger"><MapPin className="w-3 h-3" /> geo</span>}
                    </div>
                    {(t.tipo === 'nueva' || t.sin_copia) && (
                      <p className="imgp-hint" style={{ margin: '4px 0' }}>
                        {t.sin_copia && 'Aprobada antes de que se guardara una copia: no hay con qué comparar. '}
                        {t.descripcion}
                      </p>
                    )}
                    {t.cambios.length > 0 && (
                      <ul style={{ margin: '4px 0 0', paddingLeft: 16, fontSize: 12 }}>
                        {t.cambios.map((c, i) => (
                          <li key={i} data-testid="cambio" data-geo={c.geo ? 'si' : 'no'}
                              style={c.geo ? { color: 'var(--danger)' } : undefined}>
                            <strong>{c.parte}</strong> {c.ruta && <code>{c.ruta}</code>}:{' '}
                            <del>{valorDiff(c.antes, c.tipo, 'antes')}</del> → <ins>{valorDiff(c.ahora, c.tipo, 'ahora')}</ins>
                          </li>
                        ))}
                      </ul>
                    )}
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
        <div className="modal-foot">
          <button className="gc-btn gc-btn-ghost" onClick={onCerrar}>Cancelar</button>
          <button className="gc-btn" onClick={() => void aprobarTodas()} disabled={!n || aprobando}
                  aria-label={`Aprobar todas las de ${server}`}>
            {aprobando ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Check className="w-3.5 h-3.5" />}
            Aprobar todas
          </button>
        </div>
      </div>
    </div>
  )
}

/** El aviso de un servidor con herramientas apagadas por el pinning (solo administración); abre el modal. */
export function AvisoCambios({ s, admin, onRevisar }: { s: McpServerStatus; admin: boolean; onRevisar: (id: string) => void }) {
  const pendientes = s.tools.filter((t) => !t.habilitada && t.pendiente).length
  if (!admin || !pendientes) return null
  return (
    <button className="gc-btn" onClick={() => onRevisar(s.id)} data-testid="revisar-cambios"
            aria-label={`Revisar cambios de ${s.id}`} style={{ alignSelf: 'flex-start' }}>
      <AlertTriangle className="w-3.5 h-3.5" />
      {pendientes} {pendientes === 1 ? 'herramienta cambió' : 'herramientas cambiaron'} · revisar y aprobar
    </button>
  )
}
