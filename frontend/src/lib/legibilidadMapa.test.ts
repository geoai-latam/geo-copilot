/**
 * Legibilidad con varias capas de polígonos (navegador 2026-11-29: 7 capas del agente, mapa = mancha).
 */
import { describe, expect, it } from 'vitest'

import { EMPTY_FC, type MapLayer } from '@/stores/mapStore'
import { rendererDe } from '@/lib/renderers'
import {
  RELLENO_BASE, RELLENO_TEMATICO, SUELO_RELLENO, SUELO_TEMATICO, TOPE_PILA,
  bandaDe, opacidadDeRelleno, ordenDeDibujo, poligonosVisibles,
} from './legibilidadMapa'

const poligono = { type: 'FeatureCollection' as const, features: [{ type: 'Feature' as const, properties: {},
  geometry: { type: 'Polygon' as const, coordinates: [[[-74, 4.6], [-73.9, 4.6], [-73.9, 4.7], [-74, 4.6]]] } }] }
const punto = { type: 'FeatureCollection' as const, features: [{ type: 'Feature' as const, properties: {},
  geometry: { type: 'Point' as const, coordinates: [-74, 4.6] } }] }

function capa(p: Partial<MapLayer> = {}): MapLayer {
  return { id: 'c', name: 'Capa', kind: 'vector-geojson', data: poligono, visible: true, color: '#10b981',
           featureCount: 1, addedAt: new Date(0), opacity: 1, ...p }
}
const tematica = capa({ symbology: { symbology_type: 'unique_values', class_breaks: [{ label: 'a', color: '#111' }] } })
const pila = (a: number, n: number) => 1 - Math.pow(1 - a, n)

describe('opacidad del relleno por defecto', () => {
  it('una capa sola conserva la de siempre (0.4; temática 0.6)', () => {
    expect(opacidadDeRelleno(capa(), 1)).toBe(RELLENO_BASE)
    expect(opacidadDeRelleno(capa(), 0)).toBe(RELLENO_BASE)
    expect(opacidadDeRelleno(tematica, 1)).toBe(RELLENO_TEMATICO)
  })

  it('baja con las capas de polígonos visibles: la pila no pasa del tope', () => {
    const valores = [1, 2, 3, 5, 7].map((n) => opacidadDeRelleno(capa(), n))
    expect(valores).toEqual([0.4, 0.368, 0.263, 0.167, 0.123])
    for (const n of [2, 3, 5, 7]) expect(pila(opacidadDeRelleno(capa(), n), n)).toBeLessThanOrEqual(TOPE_PILA + 0.001)
    // antes: 7 rellenos al 0.4 tapaban el 97 % de lo que hay debajo
    expect(pila(0.4, 7)).toBeGreaterThan(0.97)
    expect(opacidadDeRelleno(capa(), 50)).toBe(SUELO_RELLENO)
  })

  it('una temática baja menos (sus clases se siguen distinguiendo)', () => {
    expect(opacidadDeRelleno(tematica, 7)).toBe(SUELO_TEMATICO)
    expect(opacidadDeRelleno(tematica, 7)).toBeGreaterThan(opacidadDeRelleno(capa(), 7))
  })

  it('la opacidad que fijó el agente o el usuario se respeta tal cual (0 = solo contorno)', () => {
    expect(opacidadDeRelleno(capa({ symbology: { fill: { color: '#fff', opacity: 0 } } }), 7)).toBe(0)
    expect(opacidadDeRelleno(capa({ symbology: { fill: { color: '#fff', opacity: 0.8 } } }), 7)).toBe(0.8)
  })
})

describe('qué capas apilan relleno', () => {
  it('solo polígonos visibles con relleno: no puntos, ni ocultas, ni solo contorno, ni rasters', () => {
    const capas = [
      capa(), capa(), tematica,
      capa({ visible: false }),
      capa({ data: punto }),
      capa({ symbology: { fill: { color: '#000', opacity: 0 } } }),
      capa({ kind: 'raster-xyz', data: EMPTY_FC }),
      capa({ symbology: { symbology_type: 'heatmap' } }),
      capa({ kind: 'vector-mvt', data: EMPTY_FC, tiles: { url: '/t', sourceLayer: 's', geometryType: 'MultiPolygon' } as never }),
    ]
    expect(poligonosVisibles(capas)).toBe(4)
    expect(poligonosVisibles(capas, () => true)).toBe(5) // la oculta, si se viera, contaría
  })

  it('el renderer vectorial aplica la opacidad legible × el factor de la capa', () => {
    const op = rendererDe('vector-geojson').opacityPaint(capa({ opacity: 0.5 }), 3)
    expect(op).toContainEqual(['fill', 'fill-opacity', 0.263 * 0.5])
    expect(op).toContainEqual(['line', 'line-opacity', 0.5]) // el contorno no se atenúa
    expect(rendererDe('vector-geojson').opacityPaint(capa())).toContainEqual(['fill', 'fill-opacity', 0.4])
  })
})

describe('orden de dibujo', () => {
  const estilos = (id: string) => [
    { id: `${id}-fill`, type: 'fill', source: id }, { id: `${id}-line`, type: 'line', source: id },
    { id: `${id}-sel-fill`, type: 'fill', source: id }, { id: `${id}-sel-line`, type: 'line', source: id },
  ]

  it('bandas: rellenos/rasters < líneas < puntos < selección < etiquetas', () => {
    expect([
      bandaDe({ id: 'a-fill', type: 'fill' }), bandaDe({ id: 'r-raster', type: 'raster' }),
      bandaDe({ id: 'a-line', type: 'line' }), bandaDe({ id: 'p-circle', type: 'circle' }),
      bandaDe({ id: 'a-sel-line', type: 'line' }), bandaDe({ id: 'a-label', type: 'symbol' }),
    ]).toEqual([0, 0, 1, 2, 3, 4])
  })

  it('los contornos de TODAS las capas van encima de todos los rellenos; el store manda dentro de cada banda', () => {
    // el predio (abajo en el store) y la amenaza grande añadida después (encima)
    const mapa = [{ id: 'basemap-layer', type: 'raster', source: 'basemap' }, ...estilos('predio'), ...estilos('amenaza'),
                  { id: 'pts-circle', type: 'circle', source: 'pts' }, { id: 'td-linea', type: 'line', source: 'td' }]
    expect(ordenDeDibujo(mapa, ['pts', 'predio', 'amenaza'])).toEqual([
      'predio-fill', 'amenaza-fill', 'predio-line', 'amenaza-line', 'pts-circle',
      'predio-sel-fill', 'predio-sel-line', 'amenaza-sel-fill', 'amenaza-sel-line', 'td-linea',
    ])
  })

  it('el reorder del usuario sigue mandando entre capas del mismo tipo', () => {
    const mapa = [...estilos('a'), ...estilos('b')]
    const subir = ordenDeDibujo(mapa, ['b', 'a'])
    expect(subir.indexOf('a-fill')).toBeGreaterThan(subir.indexOf('b-fill'))
    expect(subir.indexOf('a-line')).toBeGreaterThan(subir.indexOf('b-line'))
    // un raster que el usuario puso encima de un polígono sigue encima de su relleno
    const conRaster = ordenDeDibujo([...estilos('a'), { id: 'r-raster', type: 'raster', source: 'r' }], ['a', 'r'])
    expect(conRaster.indexOf('r-raster')).toBeGreaterThan(conRaster.indexOf('a-fill'))
  })

  it('un raster subido encima tapa también los contornos y puntos de debajo; las bandas valen a cada lado', () => {
    const mapa = [...estilos('a'), { id: 'pts-circle', type: 'circle', source: 'pts' },
                  { id: 'r-raster', type: 'raster', source: 'r' }, ...estilos('b')]
    const orden = ordenDeDibujo(mapa, ['a', 'pts', 'r', 'b'])
    const r = orden.indexOf('r-raster')
    for (const debajo of ['a-fill', 'a-line', 'pts-circle', 'a-sel-line']) expect(orden.indexOf(debajo)).toBeLessThan(r)
    for (const encima of ['b-fill', 'b-line']) expect(orden.indexOf(encima)).toBeGreaterThan(r)
    expect(orden.indexOf('a-line')).toBeGreaterThan(orden.indexOf('a-fill'))
    // sin raster entre ellas, el contorno de abajo sigue sobre el relleno de arriba
    const sin = ordenDeDibujo([...estilos('a'), ...estilos('b')], ['a', 'b'])
    expect(sin.indexOf('a-line')).toBeGreaterThan(sin.indexOf('b-fill'))
  })

  it('el mapa base y lo que no es del store no se mueven', () => {
    expect(ordenDeDibujo([{ id: 'basemap-layer', type: 'raster', source: 'basemap' }], [])).toEqual([])
  })
})
