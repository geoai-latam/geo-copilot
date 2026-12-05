/**
 * Cerrar el panel de aprobación cuando la solicitud ya no espera respuesta.
 *
 * Medido en el navegador (2026-11-29): una solicitud SQL expiró a los 300 s, el turno siguió, y el
 * modal quedó abierto y sin poder cerrarse — aprobar daba 404 y decía «revisa tu conexión», que no
 * era verdad. Ahora el panel se cierra con el aviso `approval_closed` del servidor, o cuando el POST
 * responde que la solicitud ya no existe (404/410) o ya se respondió (409), y dice lo que pasó.
 */
import { useChatStore, useUIStore } from '@/stores'
import { seguirTurnoRemoto } from '@/lib/runQuery'
import type { ApprovalStatus } from '@/types'

export const AVISO_EXPIRADA = 'La solicitud expiró: el agente siguió sin esa consulta.'
const AVISO_YA_RESPONDIDA =
  'Esa solicitud ya se había respondido o expiró antes de aplicarse: el agente siguió sin ella.'

/** Un aviso honesto si el error dice que la solicitud ya no está; null si es otro fallo (red, 500…). */
export function avisoSolicitudCerrada(error: unknown): string | null {
  const { status, message } = (error ?? {}) as { status?: number; message?: unknown }
  if (status === 404) return AVISO_EXPIRADA
  if (status === 410) return typeof message === 'string' && message ? message : AVISO_EXPIRADA
  if (status === 409) return AVISO_YA_RESPONDIDA
  return null
}

export function avisarEnChat(content: string): void {
  useChatStore.getState().addMessage({
    id: `msg-${Date.now()}`,
    role: 'assistant',
    content,
    timestamp: new Date(),
    status: 'sent',
  })
}

/**
 * Resuelta (o cerrada) la aprobación, la espera vuelve a ser del servidor. Auditoría 2026-09-08 §5
 * (2): si quedan más en cola, el chip sigue diciendo que espera al usuario, porque es verdad.
 */
export function soltarAprobacion(a: ApprovalStatus): void {
  // V5 F3 (Chrome): leer la cola ACTUAL. Si llegaba otra solicitud mientras viajaba el POST de la
  // primera, se cerraba el panel con la SEGUNDA pendiente, invisible, y el turno quedaba colgado.
  if (useUIStore.getState().pendingApprovals.length !== 0) return
  useUIStore.getState().setShowApprovalPanel(false)
  const chat = useChatStore.getState()
  // la consulta HTTP de esta pestaña (o un turno que ya se sigue) continúa
  if (chat.isLoading) {
    chat.setChatStatus('searching')
    return
  }
  // F7 (auditoría): el servidor ya dijo que esta aprobación no retoma nada (rechazo de una
  // huérfana, turno perdido), o su resultado ya llegó por el WebSocket: nada queda «Consultando…».
  const turnoId = a.turno_id ?? null
  if (chat.aprobacionesSinTurno.includes(a.approval_id) || (turnoId && chat.turnosTerminados.includes(turnoId))) {
    chat.setChatStatus('ready')
    return
  }
  // Sin consulta en vuelo aquí (se recargó la pestaña, o el servidor se reinició): el turno sigue en
  // el servidor y su resultado llega por el WebSocket, ligado a su turno.
  seguirTurnoRemoto(turnoId)
}

/** Quita la solicitud de la cola (si sigue ahí) y suelta la espera. true si estaba. */
export function cerrarAprobacionLocal(approvalId: string): boolean {
  const ui = useUIStore.getState()
  const a = ui.pendingApprovals.find((p) => p.approval_id === approvalId)
  if (!a) return false
  ui.removePendingApproval(approvalId)
  soltarAprobacion(a)
  return true
}

/** El aviso `approval_closed` del WebSocket: la solicitud expiró, se respondió por otra vía o el
 * turno se detuvo. El panel se cierra; si expiró sin que nadie la respondiera, se dice. */
export function cerrarAprobacionDelServidor(data: unknown): void {
  const { approval_id: id, status } = (data ?? {}) as { approval_id?: string; status?: string }
  if (!id) return
  const ui = useUIStore.getState()
  const a = ui.pendingApprovals.find((p) => p.approval_id === id)
  if (!a) return  // ya la había cerrado esta pestaña (aprobó, rechazó o canceló aquí)
  ui.removePendingApproval(id)
  if (status === 'expired') avisarEnChat(AVISO_EXPIRADA)
  const chat = useChatStore.getState()
  if (status === 'cancelled' && !chat.isLoading) {
    // «Detener»: el turno ya no sigue — nada que esperar
    if (useUIStore.getState().pendingApprovals.length === 0) ui.setShowApprovalPanel(false)
    chat.setChatStatus('ready')
    return
  }
  soltarAprobacion(a)
}
