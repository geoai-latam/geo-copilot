# imagery-mcp

Servicio **MCP independiente** de análisis de imagery satelital (C3-v1 del
roadmap GEO_COPILOT). Spec completo: `docs/SPEC_C3_IMAGERY_MCP_2026-07-19.md`.

- **Fuente**: STAC → COG. Colección por petición (T5.5): **Sentinel-2 L2A** (10 m, por
  defecto) o **Landsat 8/9 C2 L2** (30 m, archivo desde 2013; solo Planetary Computer: en
  Earth Search es de pago por el solicitante). Proveedor default **Planetary Computer**
  (Azure, ~20× más rápido desde la red del despliegue); `earth-search` como alternativa
  (`IMAGERY_PROVIDER`). La firma SAS de PC va por cuenta/contenedor de almacenamiento.
- **Índices** (T5.5): NDVI (vegetación), NDWI (agua), NDBI (construido), NDMI (humedad), NBR (quemas) y
  MNDWI (agua, mejor con sedimento), todos
  `(a − b) / (a + b)` con el MISMO cálculo, factor de reflectancia y máscara de nubes (SCL en
  Sentinel-2; bits 1–4 de `qa_pixel` en Landsat). Si las bandas tienen resolución distinta
  (SWIR 20 m en Sentinel-2) la segunda se reamostrea a la grilla de la primera.
- **Lectura ventaneada**: para "NDVI de estos lotes" solo se transfiere la
  ventana del AOI (KBs–MBs), con retry a nivel de banda (los truncados HTTP
  no los reintenta GDAL).
- **Transporte**: MCP streamable HTTP (stateless) en `/mcp` + `/health` abierto.
- **Auth**: Bearer API keys con scopes (`imagery:read`, `imagery:compute`) y
  rate limit por clave. **No arranca sin claves.**

## Tools

| Tool | Scope | Qué devuelve |
|---|---|---|
| `imagery_search_scenes` | read | escenas con fecha/% nubes/contención del AOI (`collection`) |
| `imagery_ndvi` | compute | índice (`index`: ndvi/ndwi/ndbi/ndmi; `collection`) — stats + bloque `tiles` + escena + qué mide |
| `imagery_change` | compute | Δ NDVI entre 2 fechas + hechos (% píxeles ±0.1) + `tiles` |
| `imagery_zonal_stats` | compute | índice por feature (`<índice>_mean`…; `index`, `collection`) |
| `imagery_composite` | compute | imagen en color RGB (`combo`: true_color / false_color / agriculture / swir) + `tiles` |
| `imagery_band_math` | compute | índice por fórmula: recetas `evi`/`savi`/`bsi` o `expression` propia (AST de lista blanca, nunca `eval`) + capa `/tiles-res/` |
| `imagery_find_pairs` | read | pares de escenas antes/después de un hito (misma tesela/órbita, época del año, radiometría); `imagery_change` acepta `scene_a`/`scene_b` |
| `imagery_time_series` | compute | serie de un índice por AOI (≤24 fechas, ≤3 años): media/p10/p50/p90 y % válido por fecha, mensual y fenología (pico, amplitud, Theil–Sen); `collection="hls"` = Landsat 8/9 + Sentinel-2 armonizados (NASA HLS v2, 30 m, Fmask) |
| `imagery_cloudfree_composite` | compute | mediana sin nubes de ≤12 escenas (color real o índice), cobertura frente a la mejor escena sola + capa `/tiles-res/` |
| `imagery_burn_severity` | compute | severidad de quema por dNBR: ha por clase USGS, RBR, offset fenológico; con solo `event_date` elige el par + capa `/tiles-res/` |
| `imagery_preview` | read | PNG del AOI (≤1024 px, p2–p98) como `ImageContent` del MCP para que un modelo con visión lo mire; gris = nube/sin dato |
| `imagery_embeddings_similar` | compute | AlphaEarth (Google DeepMind, CC BY 4.0, 2017–2025): lugares parecidos a un ejemplo, ha por umbral de similitud |
| `imagery_embeddings_change` | compute | AlphaEarth: cambio entre dos años (1 − coseno del mismo píxel), ha por umbral, sin nubes ni estación |
| `imagery_embeddings_classify` | compute | AlphaEarth: clasificación con pocos puntos (k vecinos), ha por clase y exactitud dejar-uno-fuera |
| `imagery_flood_sar` | compute | inundación por radar S1 (misma órbita, todos los cortes de la pasada, Otsu o umbral pedido, laderas >5° y terreno >15 m sobre su cauce (HAND) fuera; ~40 s): ha nueva / permanente / retirada + capa |
| `imagery_forest_check` | compute | bosque y pérdida desde una fecha de corte (EUDR 2020-12-31) con JRC GFC2020 + Hansen v1.13 + JRC TMF en la misma rejilla: ha por fuente, pérdida por año, acuerdo JRC–Hansen + mapa. Hechos, no veredicto |
| `imagery_canopy_height` | compute | altura del dosel con el CHMv2 de Meta/WRI (~1 m, CC BY 4.0): media y percentiles, ha por clase de altura y sobre un umbral (5 m FAO), % sin dato + mapa |
| `imagery_urban_growth` | compute | superficie construida 1975–2030 con GHS-BUILT-S R2023A del JRC (~90 m; 2025 y 2030 proyectados): serie por época, cambio entre dos años (ha, %, tasa anual) + mapa de crecimiento |
| `imagery_mining_signals` | compute | INDICIOS de minería: cambio fuerte de embeddings AlphaEarth que en WorldCover 2021 es suelo desnudo o agua, separado en FUERA de cauce (tajo) y DENTRO de un cauce histórico JRC GSW (río o minería aluvial); parches con coordenadas para cruzar con ANM/ANLA; opcional parecido a una mina de ejemplo |
| `imagery_sar` | compute | RADAR Sentinel-1 de una zona (hasta 0,5°): la escena más reciente del periodo (por defecto los últimos 30 días), su retrodispersión VV/VH en dB y el % de superficie «lisa» (VV… |
| `imagery_terrain` | compute | El RELIEVE de una zona (hasta 3°×3°) con el modelo digital de elevación Copernicus GLO-30 (30 m, todo el planeta): pinta `product` — 'elevacion' (m), 'pendiente' (°),… |
| `imagery_watershed` | compute | La CUENCA HIDROGRÁFICA y su RED DE DRENAJE sobre el DEM Copernicus GLO-30 (relleno de depresiones + dirección de flujo D8), según lo que señale `outlet_geojson`: un PUNTO (la… |
| `imagery_land_cover` | compute | COBERTURA DEL SUELO de una zona (hasta 2°×2°) con ESA WorldCover 2021 (10 m, todo el planeta): el área (km²) y el % por clase — árboles, arbustal, pastizal, cultivos,… |
| `imagery_population` | compute | POBLACIÓN ESTIMADA de una zona con WorldPop (100 m, 2015–2030; después de 2020 son proyecciones): personas cuyo píxel cae en el área |
| `imagery_catalog_scenes` | read | escenas Sentinel-2 de una tesela MGRS (`tile`) en una ventana de fechas, desde el catálogo GeoParquet |
| `imagery_catalog_grid` | read | Disponibilidad de imágenes Sentinel-2 en un área (hasta el tamaño de un país) y una ventana de fechas (hasta un año), por tesela MGRS de 110 km: cuántas escenas hay, la más… |
| `imagery_catalog_world` | read | Disponibilidad de Sentinel-2 en TODO EL MUNDO por tesela MGRS (~29.000 teselas), por meses completos (los que toca la ventana; hasta un año): escenas, nubes mínima, mediana de… |
| `imagery_scene_view` | compute | VER una escena Sentinel-2 ENTERA (~110 km) por su `scene_id` (de imagery_catalog_scenes o imagery_search_scenes), sin medir nada |
| `imagery_pixel` | compute | El valor de CADA banda de una escena en un punto (GeoJSON Point): reflectancia de B01…B12, AOT, vapor de agua, la clase SCL y la probabilidad de nubes/nieve, más los índices… |
| `imagery_band_histogram` | compute | Histograma y percentiles 2/98 de hasta 6 bandas de una escena entera (reflectancia; la 'scl' da el % de cada clase: nubes, sombra, agua, vegetación…) |

## Indicios de minería: muestra etiquetada (2026-12-08)

El parche mayor fuera de cauce de cada municipio (`imagery_mining_signals` 2018→2024 sobre el límite
oficial), cruzado con la ANM (títulos y solicitudes, vía Terrnova) y mirado con `imagery_preview`:

| municipio | parche | ANM | lectura |
|---|---|---|---|
| La Jagua de Ibirico (×2) | 117 y 98 ha | títulos 283-95 y 078-88, carbón, explotación | mina |
| La Jagua de Ibirico (3.º) | 49 ha | sin título ni solicitud | tajo con pozo inundado: mina sin título vigente |
| Albania | 113 ha en total | título 00-1976 (Cerrejón) | mina |
| Montelíbano | 3,2 ha | L853005, níquel (Cerro Matoso) | mina (el tajo es anterior a 2018: cambio pequeño) |
| Zaragoza | 3,0 ha | HHXB-04, oro, explotación | mina |
| Buriticá | 7,8 ha | P7495011, oro, explotación | mina |
| Villanueva (Casanare) | 2,7 ha | IGB-09001, arenas y gravas | mina de material de arrastre |
| Segovia | 2,2 ha | solicitud ARE-512271 (reserva especial, oro) | minería en trámite |
| Condoto | 3,3 ha | solicitud de legalización LJQ-14131 (oro, platino) | minería en trámite |
| Funza | 4,1 ha | nada | **falso positivo**: bodegas nuevas |
| Chía | 2,6 ha | nada | **falso positivo**: urbanización |

10 de 12 son minería (7 con título); los falsos positivos son obras en zonas urbanas o de expansión,
y la descripción de la tool lo dice. El parche en cauce (río o minería aluvial) se reporta aparte.

## Teselas (contrato de la capa visual)

Las tools que producen una capa visual (`ndvi`, `change`, `composite`) devuelven un
bloque `tiles` con una `url_template` **relativa al host del servicio** (p.ej.
`/tiles/{scene}/{z}/{x}/{y}.png?rescale=lo,hi`). El consumidor la sirve así:

- **Resultados calculados** (fórmula y, en adelante, compuestos, embeddings, quemas…): se guardan como
  GeoTIFF con TTL de 6 h (`IMAGERY_LIENZO_DIR`) y se sirven en `/tiles-res/{id}/{z}/{x}/{y}.png?rescale=lo,hi&colormap=`.
- **Endpoints** (GET, PNG, cacheable): `/tiles/{scene}/{z}/{x}/{y}.png` (índice; `&index=` y
  `&collection=` si no es NDVI de Sentinel-2),
  `/tiles-diff/{a}/{b}/{z}/{x}/{y}.png` (cambio), `/tiles-rgb/{scene}/{combo}/{z}/{x}/{y}.png` (RGB).
- **Auth**: el MISMO Bearer que las tools (scope `imagery:compute`) — no es un endpoint abierto.
- **Transporte**: HTTP plano (no MCP). El cliente prepende el host del servicio y la cabecera `Authorization`.
- Además: `/health` (abierto, liveness) y `/metrics` (Bearer, contadores del pool).

## Configuración (env)

```bash
IMAGERY_PROVIDER=planetary-computer     # | earth-search
IMAGERY_HOST=0.0.0.0
IMAGERY_PORT=9100
IMAGERY_TILE_CACHE_DIR=/tmp/ndvi-tiles  # caché de teselas en disco (LRU acotada)
IMAGERY_MCP_KEYS='[{"name":"geo-copilot-app","key":"<secreto>","scopes":["imagery:read","imagery:compute"],"rate_limit_per_min":60}]'
```

Claves adicionales (p.ej. Claude Desktop, agentes QGIS) = entradas extra en el
JSON con sus scopes — mismo servidor, credenciales separadas.

## Correr

```bash
# local (dev)
pip install -r requirements.txt
IMAGERY_MCP_KEYS='[...]' python -m imagery_mcp.server

# docker (compose lo levanta como servicio `imagery-mcp`)
docker compose -f docker/docker-compose.yml up -d imagery-mcp
```

## Tests

Unit (offline) + auth + middleware viven en `tests/test_imagery_mcp.py` del
repo raíz; la integración real (busca escena de Bogotá y computa NDVI) corre
con `pytest -m integration tests/test_imagery_mcp.py`.
