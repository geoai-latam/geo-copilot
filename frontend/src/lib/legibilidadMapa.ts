/**
 * Legibilidad del mapa con VARIAS capas de polígonos (navegador, 2026-11-29: un turno del agente
 * añadió 7 capas —límite municipal, páramos, áreas protegidas, títulos mineros, amenaza, buffer de
 * 1 km…— y el mapa quedó como una mancha: cada relleno al 40 % apilado 7 veces tapa el 97 %).
 *
 * Funciones PURAS (sin maplibre-gl: corren en vitest). Dan estilo por TIPO DE GEOMETRÍA y por ROL de
 * cada capa de estilo, nunca por el nombre de la capa:
 *
 * - `opacidadDeRelleno`: la opacidad del relleno de una capa de polígonos SIN opacidad decidida
 *   (ni por el agente ni por el usuario) baja con el número de capas de polígonos visibles, de modo
 *   que la pila entera no pase de `TOPE_PILA`. Una opacidad explícita en la simbología se respeta
 *   tal cual (0 = solo contorno). Una capa temática (clases) parte de más y tiene un suelo más alto
 *   para que sus clases se sigan distinguiendo.
 * - `ordenDeDibujo`: el orden de las capas de estilo de abajo arriba. Respeta el orden del store
 *   (el reorder del usuario) DENTRO de cada banda, y las bandas van: rellenos y rasters → líneas y
 *   contornos → puntos → resaltado de la selección → etiquetas → dibujo en curso (`td-*`). Así el
 *   contorno de un predio pequeño queda encima del relleno de una amenaza grande añadida después.
 */
import type { MapLayer } from '@/stores/mapStore'
import { layerGeometryKind } from '@/lib/maplibreGeoJson'

/** Relleno por defecto de una capa de polígonos sola (el de siempre del mapa). */
export const RELLENO_BASE = 0.4
/** Relleno por defecto de una capa temática (unique/graduada) sola: el que daba el agente de simbología. */
export const RELLENO_TEMATICO = 0.6
/** Opacidad máxima de la pila de rellenos por defecto donde se solapan TODAS las capas visibles. */
export const TOPE_PILA = 0.6
/** Por debajo de esto un relleno no se distingue: se queda aquí (el contorno sigue marcado). */
export const SUELO_RELLENO = 0.1
export const SUELO_TEMATICO = 0.25

type Capa = Pick<MapLayer, 'kind' | 'visible' | 'symbology' | 'data' | 'tiles'>

const VECTORIAL = new Set(['vector-geojson', 'vector-mvt'])
const AGREGADA = new Set(['cluster', 'heatmap'])

/** La opacidad de relleno que fijó alguien (agente o usuario), o null si va la de por defecto. */
export function rellenoExplicito(capa: Capa): number | null {
  const v = capa.symbology?.fill?.opacity
  return typeof v === 'number' && Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : null
}

/** ¿Tiene clases (unique values / graduados)? Es un hecho de su simbología. */
export function esTematica(capa: Capa): boolean {
  return (capa.symbology?.class_breaks?.length ?? 0) > 0
}

/** ¿Dibuja un relleno de polígonos que se apila con los demás? */
export function apilaRelleno(capa: Capa): boolean {
  if (!VECTORIAL.has(capa.kind) || AGREGADA.has(capa.symbology?.symbology_type ?? '')) return false
  const geom = layerGeometryKind(capa)
  if (geom !== 'polygon' && geom !== 'mixed') return false
  return rellenoExplicito(capa) !== 0 // solo contorno: no tapa nada
}

/** Cuántas capas de polígonos con relleno se ven a la vez (`visible` decide qué se ve). */
export function poligonosVisibles<T extends Capa>(capas: T[], visible: (c: T) => boolean = (c) => c.visible): number {
  return capas.filter((c) => visible(c) && apilaRelleno(c)).length
}

/** La opacidad de relleno de la capa, con `n` capas de polígonos visibles (sin el factor de la capa). */
export function opacidadDeRelleno(capa: Capa, n: number): number {
  const explicita = rellenoExplicito(capa)
  if (explicita !== null) return explicita
  const [base, suelo] = esTematica(capa) ? [RELLENO_TEMATICO, SUELO_TEMATICO] : [RELLENO_BASE, SUELO_RELLENO]
  if (n <= 1) return base
  // n rellenos de opacidad a apilados cubren 1 − (1 − a)^n: se elige a para que eso sea TOPE_PILA
  const porCapa = 1 - Math.pow(1 - TOPE_PILA, 1 / n)
  return Math.round(Math.max(suelo, Math.min(base, porCapa)) * 1000) / 1000
}

/** Una capa de estilo de MapLibre, lo justo para ordenarla. */
export interface CapaDeEstilo {
  id: string
  type: string
  source?: string
}

/** Banda de dibujo (0 = abajo) de una capa de estilo según su tipo y su rol. */
export function bandaDe(estilo: CapaDeEstilo): number {
  if (estilo.id.includes('-sel-')) return 3 // resaltado de la selección
  switch (estilo.type) {
    case 'line':
      return 1
    case 'circle':
      return 2
    case 'symbol':
      return 4
    default:
      return 0 // fill, raster, heatmap
  }
}

/**
 * Un raster que el usuario puso entre capas vectoriales parte el orden en tramos: las bandas
 * (contornos sobre rellenos, puntos encima) solo reordenan DENTRO de cada tramo de capas
 * vectoriales seguidas, y el raster queda donde lo puso el usuario (un NDVI subido encima de los
 * lotes los tapa también en el mapa, no solo en el panel).
 */
function tramosEntreRasters(estilos: CapaDeEstilo[], idsDelStore: string[]): Map<string, number> {
  const rasters = new Set(estilos.filter((e) => e.type === 'raster').map((e) => e.source))
  const tramo = new Map<string, number>()
  let t = 0
  for (const id of idsDelStore) {
    if (rasters.has(id)) {
      tramo.set(id, ++t)
      t++
    } else tramo.set(id, t)
  }
  return tramo
}

/**
 * Los ids de las capas de estilo en el orden en que hay que subirlas al tope (`moveLayer` sin
 * beforeId), de abajo arriba. Solo las de capas del store y el dibujo en curso; el resto (mapa
 * base, ayudas del mapa) no se toca y queda debajo, como antes.
 */
export function ordenDeDibujo(estilos: CapaDeEstilo[], idsDelStore: string[]): string[] {
  const posicion = new Map(idsDelStore.map((id, i) => [id, i]))
  const tramo = tramosEntreRasters(estilos, idsDelStore)
  const propias = estilos
    .map((e, i) => ({ e, i, capa: posicion.get(e.source ?? '') }))
    .filter((x): x is { e: CapaDeEstilo; i: number; capa: number } => x.capa !== undefined)
  propias.sort((a, b) => (tramo.get(a.e.source ?? '') ?? 0) - (tramo.get(b.e.source ?? '') ?? 0)
    || bandaDe(a.e) - bandaDe(b.e) || a.capa - b.capa || a.i - b.i)
  const dibujo = estilos.filter((e) => e.id.startsWith('td-')).map((e) => e.id)
  return [...propias.map((x) => x.e.id), ...dibujo]
}
