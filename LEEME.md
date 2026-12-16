# Canasta Clara

Comparador de precios de supermercados de Guayaquil.

- `index.html` — la app (se instala en el celular desde el navegador).
- `datos/precios.json` — los precios que lee la app (se actualiza solo cada día).
- `extractor/productos.csv` — la lista de productos y el enlace de cada uno en cada supermercado.
- `extractor/precios_manuales.csv` — para poner un precio a mano si un enlace falla.
- `extractor/extraer.py` — el programa que lee los precios.
- `.github/workflows/extraer-precios.yml` — ejecuta el programa todos los días a las 06:00.

Mientras `precios.json` tenga datos de prueba, la app muestra un aviso. Desaparece con la primera actualización real.
