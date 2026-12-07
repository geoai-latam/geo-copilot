/**
 * PR 9 — «N herramientas cambiaron»: se ve el diff (lo geo resaltado) y «Aprobar todas» manda
 * exactamente las huellas vistas; un 409 (cambió entre ver y aprobar) recarga y lo dice.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { CambiosToolsModal } from './CambiosToolsModal'
import { resumenCambios, valorDiff } from './connections.helpers'
import type { CambiosServidor } from '@/services/api'

const CAMBIOS: CambiosServidor = {
  server: 'terrnova_ambiente', nuevas: 1, cambiadas: 1, con_cambios_geo: 1,
  tools: [
    { tool: 'ant_resguardos_en_poligono', herramienta: 'terrnova_ambiente__ant_resguardos_en_poligono', tipo: 'cambiada',
      huella: 'v2:aaa', riesgo: 'read', descripcion: 'Resguardos', geo: true, sin_copia: false,
      cambios: [
        { parte: 'esquema', ruta: 'properties.poligono.x-terrnova-max-vertices', tipo: 'quitado', antes: 500, ahora: null, geo: true },
        { parte: 'descripcion', ruta: '', tipo: 'cambiado', antes: 'hasta 500 vértices', ahora: 'sin tope', geo: false },
      ] },
    { tool: 'nueva_tool', herramienta: 'terrnova_ambiente__nueva_tool', tipo: 'nueva', huella: 'v2:bbb', riesgo: 'read',
      descripcion: 'La herramienta nueva', geo: false, sin_copia: false, cambios: [] },
  ],
}

function servidor(respuestaAprobar: { status: number; body: unknown }) {
  const llamadas: { url: string; body?: unknown }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    llamadas.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    const r = url.endsWith('/approve') ? respuestaAprobar : { status: 200, body: CAMBIOS }
    return new Response(JSON.stringify(r.body), { status: r.status, headers: { 'Content-Type': 'application/json' } })
  }))
  return llamadas
}

afterEach(() => vi.unstubAllGlobals())

describe('CambiosToolsModal', () => {
  it('muestra el diff con lo geo resaltado y aprueba todas con las huellas vistas', async () => {
    const llamadas = servidor({ status: 200, body: { aprobadas: ['ant_resguardos_en_poligono', 'nueva_tool'], siguen_deshabilitadas: [] } })
    const aprobadas = vi.fn()
    render(<CambiosToolsModal server="terrnova_ambiente" onCerrar={() => {}} onAprobadas={aprobadas} />)
    expect(await screen.findByText('2 herramientas cambiaron en terrnova_ambiente')).toBeTruthy()
    expect(screen.getByTestId('resumen-cambios').textContent).toContain('1 cambiada · 1 nueva · 1 con cambios geo')
    const cambios = screen.getAllByTestId('cambio')
    expect(cambios[0].dataset.geo).toBe('si')
    expect(cambios[0].textContent).toContain('500 → (quitado)')
    expect(cambios[1].dataset.geo).toBe('no')
    expect(screen.getByText('La herramienta nueva')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Aprobar todas las de terrnova_ambiente' }))
    await waitFor(() => expect(aprobadas).toHaveBeenCalledOnce())
    const post = llamadas.find((l) => l.url.endsWith('/connections/terrnova_ambiente/approve'))
    expect(post?.body).toEqual({ huellas: { ant_resguardos_en_poligono: 'v2:aaa', nueva_tool: 'v2:bbb' } })
  })

  it('si el servidor cambió entre ver y aprobar (409) lo dice y recarga los cambios', async () => {
    const llamadas = servidor({ status: 409, body: { detail: { mensaje: 'cambiaron', tools: ['nueva_tool'] } } })
    const aprobadas = vi.fn()
    render(<CambiosToolsModal server="terrnova_ambiente" onCerrar={() => {}} onAprobadas={aprobadas} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Aprobar todas las de terrnova_ambiente' }))
    expect((await screen.findByRole('alert')).textContent).toContain('El servidor cambió mientras revisabas')
    expect(aprobadas).not.toHaveBeenCalled()
    await waitFor(() => expect(llamadas.filter((l) => l.url.endsWith('/changes')).length).toBe(2))
  })

  it('formatea los valores y el resumen', () => {
    expect(valorDiff(undefined, 'añadido', 'antes')).toBe('(no estaba)')
    expect(valorDiff({ a: 1 }, 'cambiado', 'ahora')).toBe('{"a":1}')
    expect(valorDiff('x'.repeat(300), 'cambiado', 'antes').endsWith(' …')).toBe(true)
    expect(resumenCambios({ ...CAMBIOS, nuevas: 0, con_cambios_geo: 0, cambiadas: 17 })).toBe('17 cambiadas')
  })
})
