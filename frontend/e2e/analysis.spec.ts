import { test, expect } from '@playwright/test'
import { mockInit, mockQuery, queryResult, waitForMap, sendQuery } from './helpers'

/**
 * FUNCIONALIDAD: resultados ANALÍTICOS. Una consulta de agregación produce un
 * gráfico (panel de Resultados) y expone el SQL (pestaña SQL). El camino cubre el
 * canal de visualización chart + el bloque de SQL.
 */
test.describe('Análisis: gráfico + SQL', () => {
  test('una agregación muestra un gráfico en Resumen y el SQL en su pestaña', async ({ page }) => {
    await mockInit(page)
    await mockQuery(page, queryResult({
      message: 'Conteo de lotes por uso.',
      sql: 'SELECT uso, COUNT(*) AS conteo FROM catastro.lotes GROUP BY uso',
      visualizations: [{
        type: 'chart',
        config: { chart_type: 'bar', x_key: 'uso', y_key: 'conteo' },
        data: [
          { uso: 'residencial', conteo: 120 },
          { uso: 'comercial', conteo: 45 },
          { uso: 'industrial', conteo: 18 },
        ],
      }],
    }))

    await page.goto('/')
    await waitForMap(page)
    await sendQuery(page, 'cuenta lotes por uso')
    await expect(page.getByText('Conteo de lotes por uso.')).toBeVisible({ timeout: 15_000 })

    // El panel de resultados se abre solo con el gráfico (recharts, SVG).
    await expect(page.getByTestId('artefacto-chart').locator('svg.recharts-surface').first()).toBeVisible({ timeout: 10_000 })

    // Pestaña SQL → el SQL generado se muestra.
    await page.getByRole('button', { name: /^SQL/ }).click()
    await expect(page.getByText(/GROUP BY uso/)).toBeVisible()
  })

  // Cada tipo de gráfico pinta SUS marcas (no solo un <svg> vacío): sostiene
  // cualquier actualización de recharts. 120/183 = 66 % en el rótulo de la torta.
  const DATOS = [
    { uso: 'residencial', conteo: 120 },
    { uso: 'comercial', conteo: 45 },
    { uso: 'industrial', conteo: 18 },
  ]
  const CASOS = [
    { tipo: 'bar', marca: '.recharts-bar-rectangle', n: 3 },
    { tipo: 'pie', marca: '.recharts-pie-sector', n: 3, rotulo: 'residencial: 66%' },
    { tipo: 'line', marca: '.recharts-line-dot', n: 3 },
    { tipo: 'scatter', marca: '.recharts-scatter-symbol', n: 3 },
  ]
  for (const caso of CASOS) {
    test(`el gráfico «${caso.tipo}» pinta sus ${caso.n} marcas`, async ({ page }) => {
      const scatter = caso.tipo === 'scatter'
      await mockInit(page)
      await mockQuery(page, queryResult({
        message: `Gráfico ${caso.tipo}.`,
        visualizations: [{
          type: 'chart',
          config: scatter
            ? { chart_type: 'scatter', x_key: 'area', y_key: 'poblacion' }
            : { chart_type: caso.tipo, x_key: 'uso', y_key: 'conteo' },
          data: scatter
            ? [{ area: 1, poblacion: 10 }, { area: 2, poblacion: 25 }, { area: 3, poblacion: 31 }]
            : DATOS,
        }],
      }))
      await page.goto('/')
      await waitForMap(page)
      await sendQuery(page, `gráfico ${caso.tipo}`)
      const grafico = page.getByTestId('artefacto-chart')
      await expect(grafico.locator(caso.marca)).toHaveCount(caso.n, { timeout: 15_000 })
      if (caso.rotulo) await expect(grafico.getByText(caso.rotulo)).toBeVisible()
    })
  }
})
