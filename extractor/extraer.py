"""Extractor de precios de supermercados (Guayaquil).

Lee productos.csv (un producto por fila, con el enlace de ese producto en
cada supermercado), visita cada enlace, obtiene el precio y guarda
../datos/precios.json, que es lo que lee la app.

- Si un precio no se puede leer hoy, se conserva el último precio conocido
  con su fecha, para que la app no se quede vacía.
- precios_manuales.csv permite poner un precio a mano (gana sobre el extraído
  si su fecha es igual o más reciente).
- Hace una pausa entre peticiones para no sobrecargar las webs.

Uso:  python extraer.py
"""
import csv
import json
import re
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

AQUI = Path(__file__).resolve().parent
SALIDA = AQUI.parent / "datos" / "precios.json"
HISTORIAL = AQUI.parent / "datos" / "historial.json"
DIAS_HISTORIAL = 120
ECUADOR = timezone(timedelta(hours=-5))
PAUSA = 1.5

TIENDAS = {
    "supermaxi": "Supermaxi",
    "aki": "Akí",
    "tia": "Tía",
    "mi_comisariato": "Mi Comisariato",
    "coral": "Coral",
}

sesion = requests.Session()
sesion.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept-Language": "es-EC,es;q=0.9",
})
# Supermaxi y Akí muestran precios según el local elegido. Usamos locales de Guayaquil:
# Supermaxi Albán Borja (322) y Akí Centenario (361). Sin esto, la web usa un local de Quito.
sesion.cookies.set("smx_local", "322", domain="www.supermaxi.com")
sesion.cookies.set("aki_local", "361", domain="www.aki.com.ec")


# ---------------------------------------------------------------- utilidades
def a_precio(valor):
    """'$1,25' / '1.25' / 1.25 -> 1.25 (o None si no parece un precio)."""
    if valor is None:
        return None
    if isinstance(valor, (int, float)):
        n = float(valor)
    else:
        m = re.search(r"\d[\d.,]*", str(valor))
        if not m:
            return None
        t = m.group(0)
        if "," in t and "." not in t:      # 1,25 -> 1.25
            t = t.replace(",", ".")
        else:                               # 1,234.50 -> 1234.50
            t = t.replace(",", "")
        try:
            n = float(t)
        except ValueError:
            return None
    return round(n, 2) if 0.05 <= n <= 500 else None


def descargar(url):
    time.sleep(PAUSA)
    r = sesion.get(url, timeout=60)
    r.raise_for_status()
    r.encoding = r.encoding or "utf-8"
    return r.text


# ------------------------------------------------- formas de encontrar precio
def precio_jsonld(soup):
    """Datos estructurados schema.org (muchas tiendas los publican).
    Primero se busca el Producto principal de la página (no los "productos relacionados")."""
    bloques = []
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            datos = json.loads(s.string or "")
        except (ValueError, TypeError):
            continue
        bloques.extend(datos if isinstance(datos, list) else [datos])
        for b in list(bloques):
            if isinstance(b, dict) and "@graph" in b:
                bloques.extend(b["@graph"])

    def de_ofertas(x):
        ofertas = x.get("offers") if isinstance(x, dict) else None
        for o in (ofertas if isinstance(ofertas, list) else [ofertas] if ofertas else []):
            if isinstance(o, dict):
                p = a_precio(o.get("price") or o.get("lowPrice"))
                if p:
                    return p
        return None

    # 1) el Producto de primer nivel
    for b in bloques:
        if isinstance(b, dict) and "Product" in str(b.get("@type", "")):
            p = de_ofertas(b)
            if p:
                return p
    # 2) búsqueda a lo ancho: lo más cercano a la raíz va primero
    cola = list(bloques)
    while cola:
        x = cola.pop(0)
        if isinstance(x, dict):
            p = de_ofertas(x)
            if p:
                return p
            cola.extend(v for v in x.values() if isinstance(v, (dict, list)))
        elif isinstance(x, list):
            cola.extend(x)
    return None


def precio_meta(soup):
    for sel in ('meta[property="product:price:amount"]', 'meta[property="og:price:amount"]',
                'meta[itemprop="price"]', '[itemprop="price"]'):
        tag = soup.select_one(sel)
        if tag:
            p = a_precio(tag.get("content") or tag.get_text())
            if p:
                return p
    return None


def precio_magento(soup):
    """Tía y Coral (Magento): <span data-price-type="finalPrice" data-price-amount="1.82">."""
    caja = soup.select_one(".product-info-main") or soup
    tag = caja.find(attrs={"data-price-type": "finalPrice"})
    return a_precio(tag.get("data-price-amount")) if tag else None


def precio_next_data(soup):
    """Supermaxi / Akí (Next.js): busca el precio dentro de __NEXT_DATA__."""
    s = soup.find("script", id="__NEXT_DATA__")
    if not s or not s.string:
        return None
    try:
        datos = json.loads(s.string)
    except ValueError:
        return None
    claves = ("offerPrice", "precioOferta", "finalPrice", "price", "precio", "pvp")
    pila = [datos]
    while pila:
        x = pila.pop()
        if isinstance(x, dict):
            for k in claves:
                if k in x:
                    p = a_precio(x[k])
                    if p:
                        return p
            pila.extend(v for v in x.values() if isinstance(v, (dict, list)))
        elif isinstance(x, list):
            pila.extend(x)
    return None


def precio_texto(soup):
    """Último recurso: texto 'Precio oferta $x' o el primer '$x.xx' de la ficha."""
    texto = soup.get_text(" ", strip=True)
    for patron in (r"Precio oferta\s*(?:-?\d+\s*%\s*)?\$\s*([\d.,]+)",
                   r"Precio normal\s*:?\s*\$\s*([\d.,]+)",
                   r"\$\s*(\d{1,3}[.,]\d{2})"):
        m = re.search(patron, texto)
        if m:
            p = a_precio(m.group(1))
            if p:
                return p
    return None


def precio_frecuento(url):
    """Mi Comisariato vende en línea por frecuento.com; la ficha se arma con
    JavaScript, así que se consulta su API con el número del producto
    (https://www.frecuento.com/nombre-del-producto/928826/ -> 928826)."""
    m = re.search(r"/(\d+)/?$", url.split("?")[0])
    if not m:
        return None
    time.sleep(PAUSA)
    r = sesion.get(f"https://app.frecuento.com/products/{m.group(1)}/", timeout=60)
    r.raise_for_status()
    d = r.json()
    return a_precio(d.get("amount_total") or d.get("amount_incl_tax")), (d.get("name") or "").strip() or None


def nombre_producto(soup):
    """Nombre del producto tal como lo publica la tienda (para mostrar la marca)."""
    for sel in ("h1", 'meta[property="og:title"]', "title"):
        tag = soup.select_one(sel)
        if tag:
            t = (tag.get("content") or tag.get_text(" ", strip=True) or "").strip()
            t = re.split(r"\s+[|\-–]\s+", t)[0].strip()
            if t:
                return t[:90]
    return None


def obtener_precio(tienda, url):
    """Devuelve (precio, nombre del producto en esa tienda)."""
    if tienda == "mi_comisariato" and "frecuento.com" in url:
        try:
            p, nombre = precio_frecuento(url)
            if p:
                return p, nombre
        except (requests.RequestException, ValueError, TypeError):
            pass  # probar con la página normal
    soup = BeautifulSoup(descargar(url), "html.parser")
    for forma in (precio_magento, precio_jsonld, precio_meta, precio_next_data, precio_texto):
        p = forma(soup)
        if p:
            return p, nombre_producto(soup)
    return None, None


# ------------------------------------------------------------------ principal
def leer_csv(nombre):
    ruta = AQUI / nombre
    if not ruta.exists():
        return []
    with open(ruta, encoding="utf-8-sig", newline="") as f:
        return [{k.strip(): (v or "").strip() for k, v in fila.items()} for fila in csv.DictReader(f)]


def main():
    hoy = datetime.now(ECUADOR).strftime("%Y-%m-%d")
    anterior = {}
    if SALIDA.exists():
        try:
            previo = json.loads(SALIDA.read_text("utf-8"))
            if not previo.get("demo"):  # los datos de prueba nunca se conservan
                anterior = {p["id"]: p for p in previo.get("productos", [])}
        except (ValueError, KeyError):
            anterior = {}

    manuales = {}
    for fila in leer_csv("precios_manuales.csv"):
        p = a_precio(fila.get("precio"))
        if fila.get("id") and fila.get("tienda") in TIENDAS and p:
            manuales[(fila["id"], fila["tienda"])] = (p, fila.get("fecha") or hoy)

    productos, ok, fallos = [], 0, []
    for fila in leer_csv("productos.csv"):
        if not fila.get("id"):
            continue
        viejos = anterior.get(fila["id"], {}).get("precios", {})
        precios = {}
        for clave in TIENDAS:
            url = fila.get(f"url_{clave}", "")
            dato = None
            if url:
                try:
                    p, nombre = obtener_precio(clave, url)
                except requests.RequestException as e:
                    p, nombre = None, None
                    print(f"  ! {fila['id']} / {clave}: {e}")
                if p:
                    dato = {"precio": p, "fecha": hoy, "url": url, "producto": nombre}
                    ok += 1
                else:
                    fallos.append(f"{fila['id']} / {clave}")
            man = manuales.get((fila["id"], clave))
            if man and (not dato or man[1] >= dato["fecha"]):
                dato = {"precio": man[0], "fecha": man[1], "url": url or None, "manual": True}
            if not dato and clave in viejos:          # conservar el último precio conocido
                dato = dict(viejos[clave], vigente=False)
            if dato:
                precios[clave] = dato
        try:
            cantidad = float(fila.get("cantidad") or 1)
        except ValueError:
            cantidad = 1
        productos.append({
            "id": fila["id"], "nombre": fila["nombre"], "categoria": fila.get("categoria") or "Otros",
            "cantidad": cantidad, "unidad": fila.get("unidad") or "u", "precios": precios,
        })

    SALIDA.parent.mkdir(parents=True, exist_ok=True)
    SALIDA.write_text(json.dumps({
        "actualizado": hoy,
        "ciudad": "Guayaquil",
        "tiendas": TIENDAS,
        "productos": productos,
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    guardar_historial(hoy, productos)
    print(f"Precios leídos hoy: {ok}. Sin leer: {len(fallos)}.")
    for f_ in fallos:
        print(f"  - {f_}")
    return 0


def guardar_historial(hoy, productos):
    """Guarda los precios leídos hoy en historial.json: {fecha: {producto: {tienda: precio}}}.
    Solo se guardan precios vigentes (leídos hoy o puestos a mano) y los últimos DIAS_HISTORIAL días."""
    hist = {}
    if HISTORIAL.exists():
        try:
            hist = json.loads(HISTORIAL.read_text("utf-8"))
        except ValueError:
            hist = {}
    dia = {}
    for p in productos:
        vig = {k: v["precio"] for k, v in p["precios"].items() if v.get("vigente", True) and v.get("fecha") == hoy}
        if vig:
            dia[p["id"]] = vig
    if dia:
        hist[hoy] = dia
    fechas = sorted(hist)[-DIAS_HISTORIAL:]
    HISTORIAL.write_text(json.dumps({f: hist[f] for f in fechas}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
