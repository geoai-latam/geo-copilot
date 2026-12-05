/**
 * Cuándo el mapa se encuadra SOLO en la capa recién añadida.
 *
 * Por defecto, el mapa vuela a la última capa nueva. Pero si la misma respuesta trae una orden
 * `zoom_to` del agente, el encuadre lo decidió él: las capas de esa respuesta no lo pisan.
 * Navegador con Terrnova (2026-11-29): geocodificó una dirección, trajo cuatro capas más y pidió
 * encuadrar el punto; el auto-encuadre a la última (una amenaza que cubre medio Bogotá) llega
 * después si el estilo del mapa aún carga (`sync` diferido a `idle`) y el inmueble se perdía.
 */
import { esDibujo } from '@/lib/dibujo'
import { useMapStore, type MapLayer } from '@/stores/mapStore'

/** Capas añadidas por una respuesta cuyo encuadre decide una orden `zoom_to` de esa respuesta. */
const decididas = new Set<string>()

/** Las capas `ids` llegaron con una orden `zoom_to` del agente: que no se encuadren solas. */
export function encuadraElAgente(ids: string[]): void {
  for (const id of ids) decididas.add(id)
}

/**
 * ¿Encuadrar `nueva` (la última capa que el mapa acaba de montar)? `montadas`: las capas ya
 * dibujadas; las decididas que ya se montaron dejan de recordarse.
 */
export function autoEncuadra(nueva: MapLayer | null, montadas: { has: (id: string) => boolean }): boolean {
  const decidida = !!nueva && decididas.has(nueva.id)
  for (const id of Array.from(decididas)) if (montadas.has(id)) decididas.delete(id)
  // Un dibujo NO: el usuario lo acaba de trazar donde está mirando (V5 FH.3: el mapa saltaba a
  // zoom 18 sobre el polígono recién dibujado). Ni la que ya tiene un flyTo pendiente.
  return !!nueva && !decidida && !esDibujo(nueva) && useMapStore.getState().flyToLayerId !== nueva.id
}
