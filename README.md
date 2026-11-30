# Comparador de precios: demo

Versión de demostración del comparador de precios de supermercados.

Los precios de las cadenas (Carrefour, Coto, Día, Jumbo y ChangoMás) son **reales**, tomados de sus páginas web el 27/11/2026. "Mi precio" es un valor de ejemplo. El historial de precios se arma con cada actualización, por eso en la demo hay un solo día.

Es una página estática (un solo `index.html`), sin dependencias ni compilación.

## Publicar en Vercel

1. En vercel.com → **Add New… → Project** → importar este repositorio.
2. Framework Preset: **Other**. No hace falta configurar nada más.
3. **Deploy**.

## Qué se puede probar

- **Comparativo**: tabla con el precio propio contra cada cadena, filtros, buscador y detalle por artículo con gráfico de evolución.
- **Competencia**: índice de precios por cadena y categoría, canasta comparada, promociones activas y cambios de precio (última lectura y últimos 7 días), con aviso cuando una cadena cruza tu precio.
- **Precios con y sin impuestos** (se descuenta el IVA de cada producto: 10,5% frescos, 21% el resto), precio por kilo o litro y promos con tarjeta o banco por separado.
- **Revisar equivalencias**: confirmar qué producto de cada cadena corresponde a cada artículo.
- **Estado y actualización**: estado de lectura de cada cadena (en la demo, la actualización es simulada).

## Actualización automática

`actualizar/actualizar.py` lee los precios de las páginas de cada cadena y regenera `datos.json`.
GitHub Actions lo corre solo todos los días a las **9:00 y 18:00** (hora de Argentina) y guarda
el resultado en el repositorio; Vercel publica el cambio automáticamente. Con cada lectura se suma
un punto al gráfico de evolución de precios.

Para correrlo a mano: pestaña **Actions → Actualizar precios → Run workflow**.
