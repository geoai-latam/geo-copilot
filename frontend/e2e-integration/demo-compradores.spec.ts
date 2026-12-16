import { test, expect, type Page } from '@playwright/test'

/**
 * DEMOS PARA COMPRADORES, GRABADAS EN VIDEO (2026-12-15) — contra el stack REAL (LLM, Terrnova, imagery).
 *
 * Cada demo es un test con su propio video (test-results/…/video.webm). Escribe como una persona, espera la
 * respuesta y deja unos segundos para ver el mapa. Usar gpt-5.4 en la app (mini falla en consultas compuestas).
 *
 *   E2E_REAL_URL=http://localhost:5175 npx playwright test --config playwright.v5local.config.ts \
 *     --project=chromium demo-compradores
 *   DEMO=banco|aseguradora|exportador   solo una demo
 *
 * Guiones y lectura de cada resultado: reports/Material conversaciones con compradores.md (sección 6, local).
 */

const TAM = { width: 1600, height: 900 }
test.use({ viewport: TAM, video: { mode: 'on', size: TAM } })
test.setTimeout(900_000)

const DEMOS: Record<string, string[]> = {
  banco: [
    'Trabajo en un banco y nos piden crédito para una finca de palma en el punto -73.8, 7.3 (Puerto Wilches). '
      + 'Revisa el predio de ese punto: ¿hubo deforestación después del 31 de diciembre de 2020 en los términos de '
      + 'la EUDR? ¿Cruza con resguardos, parques nacionales o reservas de Ley 2ª?',
  ],
  aseguradora: [
    'Soy de una aseguradora agrícola. Hubo inundaciones en el bajo Sinú; el evento fue el 5 de febrero de 2026. '
      + '¿Cuántas hectáreas se inundaron en el municipio de Lorica (Córdoba), con su límite oficial del DANE, y qué '
      + 'tan confiable es esa cifra?',
  ],
  exportador: [
    'Exporto cacao a Europa. Un proveedor tiene una finca en Saravena (Arauca), en el punto -71.869, 6.873. Para '
      + 'el expediente EUDR revisa el predio con su lindero catastral: ¿hubo deforestación después del 31-12-2020 '
      + 'y hay alertas recientes del IDEAM?',
    'Sobre esas 7 detecciones del IDEAM, haz la serie mensual de NDVI de Sentinel-2 desde enero de 2024: ¿cuándo '
      + 'cayó la vegetación y es una caída estacional o una intervención?',
  ],
}

async function turno(page: Page, texto: string): Promise<string> {
  const msgs = page.locator('.msg.msg-assist')
  const previas = await msgs.count()
  const input = page.getByPlaceholder(/Pregunta en lenguaje natural/i)
  await expect(input).toBeEnabled({ timeout: 60_000 })
  await input.click()
  await input.pressSequentially(texto, { delay: 12 })
  await page.waitForTimeout(800)
  await input.press('Enter')
  const aprobar = page.getByRole('button', { name: /Aprobar y ejecutar/ })
  const limite = Date.now() + 600_000
  while (Date.now() < limite) {
    if (await aprobar.isVisible().catch(() => false)) {
      await page.waitForTimeout(1_500)   // que se vea qué se aprueba
      await aprobar.click()
      continue
    }
    if ((await msgs.count()) > previas && (await msgs.last().locator('.thinking').count()) === 0) {
      return (await msgs.last().textContent()) ?? ''
    }
    await page.waitForTimeout(1_000)
  }
  throw new Error(`sin respuesta a «${texto.slice(0, 40)}…»`)
}

/** Recorre la respuesta despacio para que se lea en el video. */
async function leer(page: Page): Promise<void> {
  const ultimo = page.locator('.msg.msg-assist').last()
  await ultimo.scrollIntoViewIfNeeded()
  const caja = await ultimo.boundingBox()
  if (caja) {
    await page.mouse.move(caja.x + caja.width / 2, caja.y + 40)
    for (let i = 0; i < Math.ceil(caja.height / 250); i++) {
      await page.mouse.wheel(0, 250)
      await page.waitForTimeout(1_800)
    }
  }
  await page.waitForTimeout(4_000)
}

for (const [nombre, pasos] of Object.entries(DEMOS)) {
  test(`demo ${nombre}`, async ({ page }) => {
    test.skip(!!process.env.DEMO && process.env.DEMO !== nombre, 'otra demo')
    await page.goto('/')
    await page.waitForFunction(() => (window as any).__mapTestState?.engine === 'maplibre', undefined,
      { timeout: 60_000 })
    await page.waitForTimeout(2_000)
    for (const texto of pasos) {
      const r = await turno(page, texto)
      console.log(`\n=== ${nombre} ===\n${r}\n`)
      await leer(page)
    }
  })
}
