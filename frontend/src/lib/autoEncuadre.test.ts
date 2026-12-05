/**
 * Navegador con Terrnova (2026-11-29): el agente geocodificó una dirección (la PRIMERA capa del turno),
 * trajo cuatro capas más (la última, una amenaza que cubre medio Bogotá) y pidió `zoom_to` sobre el
 * punto. La orden nombra la capa por su dataset (`ds_…`) y el mapa la encuadra; el auto-encuadre a la
 * última capa añadida no la pisa. Sin orden del agente, el comportamiento de siempre.
 */
import { describe, it, expect, beforeEach } from 'vitest'

import type { QueryResponse } from '@/contracts'
import { aplicarArtefactos } from './aplicarArtefactos'
import { autoEncuadra } from './autoEncuadre'
import { useOperaciones } from './operaciones'
import { useMapStore } from '@/stores/mapStore'

const punto = { type: 'FeatureCollection', features: [
  { type: 'Feature', geometry: { type: 'Point', coordinates: [-74.05, 4.65] }, properties: {} }] }
const amenaza = { type: 'FeatureCollection', features: [
  { type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [[[-74.2, 4.5], [-74.0, 4.5], [-74.0, 4.8], [-74.2, 4.5]]] } }] }

const capa = (id: string, name: string, inline: unknown) =>
  ({ kind: 'layer', inline, layer: { id, name, kind: 'vector', storage: { kind: 'workspace-table' } } })
const zoom = (layer_id: string) => ({ kind: 'map_command', command: { op: 'zoom_to', layer_id, args: { bbox: null }, reason: null } })
const respuesta = (...artifacts: unknown[]) => ({ intent: 'spatial_analysis', artifacts } as unknown as QueryResponse)

const ninguna = new Set<string>()
const idDe = (ds: string) => useMapStore.getState().layers.find((l) => l.datasetId === ds)?.id
const ultima = () => { const ls = useMapStore.getState().layers; return ls[ls.length - 1] }

describe('el encuadre que pide el agente gana al automático', () => {
  beforeEach(() => {
    useMapStore.setState({ layers: [], flyToLayerId: null } as never)
    useOperaciones.getState().limpiar()
  })

  it('zoom_to con el ds_… de la primera capa del turno encuadra ESA capa, no la última', () => {
    aplicarArtefactos(respuesta(capa('ds_punto', 'Dirección', punto), capa('ds_amenaza', 'Amenaza', amenaza), zoom('ds_punto')))
    expect(useMapStore.getState().flyToLayerId).toBe(idDe('ds_punto'))
    // la amenaza (la última añadida) no se encuadra sola cuando el mapa la monta
    expect(ultima().datasetId).toBe('ds_amenaza')
    expect(autoEncuadra(ultima(), ninguna)).toBe(false)
  })

  it('sin orden del agente, la última capa añadida se encuadra como siempre', () => {
    aplicarArtefactos(respuesta(capa('ds_punto', 'Dirección', punto), capa('ds_amenaza', 'Amenaza', amenaza)))
    expect(useMapStore.getState().flyToLayerId).toBeNull()
    expect(autoEncuadra(ultima(), ninguna)).toBe(true)
  })

  it('una vez montada, la capa deja de recordarse (lo que venga después vuelve a lo normal)', () => {
    aplicarArtefactos(respuesta(capa('ds_amenaza', 'Amenaza', amenaza), zoom('ds_amenaza')))
    useMapStore.setState({ flyToLayerId: null } as never)
    const montadas = new Set([ultima().id])
    expect(autoEncuadra(ultima(), montadas)).toBe(false)
    expect(autoEncuadra(ultima(), montadas)).toBe(true)
  })

  it('el ds_… de una capa que ya estaba en el mapa resuelve a esa capa', () => {
    const lotes = useMapStore.getState().addLayer(punto as never, 'Lotes', undefined, 'ds_lotes')
    aplicarArtefactos(respuesta({ kind: 'map_command',
                                  command: { op: 'set_opacity', layer_id: 'ds_lotes', args: { opacity: 0.4 }, reason: null } }))
    expect(useMapStore.getState().layers.find((l) => l.id === lotes)?.opacity).toBe(0.4)
  })
})
