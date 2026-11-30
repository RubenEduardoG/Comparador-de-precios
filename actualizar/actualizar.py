"""Actualiza los precios de la demo leyendo las páginas de las cadenas.

Lo corre GitHub Actions dos veces por día (ver .github/workflows/actualizar.yml).
También se puede correr a mano:  python actualizar/actualizar.py

- Lee config.json (artículos, qué producto es en cada cadena).
- Consulta Carrefour, Día, Jumbo, ChangoMás (VTEX) y Coto.
- Agrega la lectura a historial.json y regenera datos.json, que es lo que muestra la página.
Si una cadena falla, se conservan sus últimos precios (con su fecha).
"""
from __future__ import annotations

import json
import re
import statistics
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

DIR = Path(__file__).resolve().parent
RAIZ = DIR.parent
AR = timezone(timedelta(hours=-3))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0 Safari/537.36")
MAX_LECTURAS = 120  # ~2 meses con 2 lecturas por día


def log(*a):
    print(*a, flush=True)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", norm(s)).strip("-")


def get(url: str, json_=True, intentos=3):
    ultimo = None
    for i in range(intentos):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, text/html, */*",
                                                       "Accept-Language": "es-AR,es;q=0.9"})
            with urllib.request.urlopen(req, timeout=30) as r:
                cuerpo = r.read().decode("utf-8", "replace")
            time.sleep(0.6)
            return json.loads(cuerpo) if json_ else cuerpo
        except Exception as e:  # noqa: BLE001
            ultimo = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"{url[:120]}: {ultimo}")


re_tarjeta = re.compile(r"tarjeta|banco|visa|master|cencopay|mercado ?pago|modo|cuenta dni|naranja|amex", re.I)


# ----------------------------------------------------------------------- VTEX
def vtex_convertir(p: dict, kg: bool) -> dict | None:
    items = p.get("items") or []
    if not items:
        return None
    it = items[0]
    vend = next((s for s in it.get("sellers") or [] if s.get("sellerDefault")), (it.get("sellers") or [{}])[0])
    o = vend.get("commertialOffer") or {}
    precio = o.get("Price") or 0
    if precio <= 0:
        return None
    lista = o.get("ListPrice") or precio
    if lista > precio * 3 or lista < precio:  # Jumbo a veces informa un precio de lista inválido
        lista = precio
    todas = [t.get("Name", "") for t in (o.get("PromotionTeasers") or []) if isinstance(t, dict)]
    tarjeta = [x for x in todas if x and re_tarjeta.search(x)]  # descuentos que exigen tarjeta o banco
    promos = [x for x in todas if x and x not in tarjeta]
    return {"nombre": p.get("productName", ""), "precio": round(float(precio), 2), "lista": round(float(lista), 2),
            "promo": " | ".join(promos)[:40] or None, "promo_tarjeta": " | ".join(tarjeta)[:40] or None,
            "url": p.get("link"), "ean": it.get("ean")}


def leer_vtex(conf: dict, clave: str, articulos: list) -> dict:
    base = conf["url"]
    res = {}
    for a in articulos:
        c = a["cadenas"].get(clave)
        if not c:
            continue
        try:
            datos = []
            if a.get("ean") and not c["kg"]:
                datos = get(f"{base}/api/catalog_system/pub/products/search?fq=alternateIds_Ean:{a['ean']}")
            elif c.get("slug"):
                datos = get(f"{base}/api/catalog_system/pub/products/search/{urllib.parse.quote(c['slug'])}/p")
            p = vtex_convertir(datos[0], c["kg"]) if datos else None
            if p is None and c["kg"] and a.get("patron"):
                busq = get(f"{base}/api/catalog_system/pub/products/search?ft={urllib.parse.quote(a['busqueda'])}&_from=0&_to=19")
                rx = re.compile(a["patron"])
                cand = [x for x in busq if rx.search(norm(x.get("productName", "")))]
                exacto = [x for x in cand if norm(x.get("productName", "")) == norm(c["nombre"])]
                for x in exacto + cand:
                    p = vtex_convertir(x, True)
                    if p:
                        break
            if p:
                res[a["articulo"]] = p
        except Exception as e:  # noqa: BLE001
            log(f"  [{clave}] {a['articulo']}: {e}")
    return res


# ----------------------------------------------------------------------- Coto
def coto_clave(base: str) -> str:
    html = get(base + "/", json_=False)
    m = re.search(r"main\.[a-f0-9]+\.js", html)
    if not m:
        raise RuntimeError("no encontré el script principal de Coto")
    js = get(f"{base}/{m.group(0)}", json_=False)
    k = re.search(r"key_[A-Za-z0-9]{12,24}", js)
    if not k:
        raise RuntimeError("no encontré la clave del buscador de Coto")
    return k.group(0)


def coto_precio(d: dict, sucursal: str):
    lista = d.get("price") or []
    p = next((x for x in lista if str(x.get("store")) == sucursal), lista[0] if lista else {})
    if d.get("product_weighable"):
        return p.get("formatPrice") or p.get("listPrice")
    return p.get("listPrice") or p.get("formatPrice")


def leer_coto(conf: dict, clave: str, articulos: list) -> dict:
    base, suc = conf["url"], str(conf.get("sucursal", "200"))
    key = coto_clave(base)
    api = "https://api.coto.com.ar/api/v1/ms-digital-sitio-bff-web/api/v1/products/search/"
    filtro = urllib.parse.quote(json.dumps({"name": "store_availability", "value": suc}, separators=(",", ":")))
    res = {}
    for a in articulos:
        c = a["cadenas"].get(clave)
        if not c:
            continue
        try:
            j = get(f"{api}{urllib.parse.quote(a['busqueda'])}?key={key}&num_results_per_page=24&pre_filter_expression={filtro}")
            rs = (j.get("response") or {}).get("results") or []
            elegido = None
            if a.get("ean") and not c["kg"]:
                elegido = next((r for r in rs if str(r["data"].get("product_main_ean")) == a["ean"]), None)
            else:
                elegido = next((r for r in rs if norm(r.get("value")) == norm(c["nombre"])), None)
                if not elegido and a.get("patron"):
                    rx = re.compile(a["patron"])
                    elegido = next((r for r in rs if rx.search(norm(r.get("value"))) and coto_precio(r["data"], suc)), None)
            if not elegido:
                continue
            d = elegido["data"]
            precio = coto_precio(d, suc)
            if not precio:
                continue
            desc = []
            for x in d.get("discounts") or []:
                if not isinstance(x, dict) or not x.get("discountText"):
                    continue
                desc.append((f"{x['takingText']}: " if x.get("takingText") else "") + x["discountText"])
            res[a["articulo"]] = {"nombre": elegido.get("value", ""), "precio": round(float(precio), 2),
                                  "lista": round(float(precio), 2), "promo": " | ".join(desc)[:40] or None,
                                  "promo_tarjeta": None,
                                  "url": f"{base}/productos/{slugify(a['busqueda'])}"}
        except Exception as e:  # noqa: BLE001
            log(f"  [{clave}] {a['articulo']}: {e}")
    return res


LECTORES = {"vtex": leer_vtex, "coto": leer_coto}


# ------------------------------------------------------------- datos.json
_RE_CANT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(KG|G|L|ML|CC)\b")


def contenido(desc: str):
    """(cantidad, unidad) del artículo según su descripción: 'X KG' -> (1, kg); '500 G' -> (0.5, kg)."""
    d = desc.upper()
    if re.search(r"\bX\s*KG\b", d):
        return 1.0, "kg"
    m = _RE_CANT.search(d)
    if not m:
        return None, None
    n = float(m.group(1).replace(",", "."))
    u = m.group(2)
    return {"KG": (n, "kg"), "G": (n / 1000, "kg"), "L": (n, "l"), "ML": (n / 1000, "l"), "CC": (n / 1000, "l")}[u]


def cambios_entre(hist: dict, cfg: dict, desde: str | None, nombres: dict) -> list:
    """Cambios de precio por cadena entre su lectura anterior (o la primera desde 'desde') y la última."""
    arts = {a["articulo"]: a for a in cfg["articulos"]}
    pend = {tuple(x) for x in cfg["pendientes"]}
    res = []
    for cad in nombres:
        lect = [f for f in sorted(hist) if cad in hist[f]]
        if len(lect) < 2:
            continue
        ultima = lect[-1]
        base = lect[-2] if desde is None else next((f for f in lect if f >= desde), lect[0])
        if base == ultima:
            continue
        for art, p in hist[ultima][cad].items():
            q = hist[base][cad].get(art)
            if not q or art not in arts or (art, cad) in pend or abs(p["precio"] - q["precio"]) < 0.01:
                continue
            mi = arts[art]["mi_precio"]
            cruce = None
            if q["precio"] >= mi > p["precio"]:
                cruce = "Quedó más barato que tu precio"
            elif q["precio"] <= mi < p["precio"]:
                cruce = "Quedó más caro que tu precio"
            res.append({"cadena": cad, "articulo": art, "descripcion": arts[art]["descripcion"],
                        "categoria": arts[art]["categoria"], "producto": p["nombre"], "antes": q["precio"],
                        "ahora": p["precio"], "pct": round((p["precio"] / q["precio"] - 1) * 100, 1),
                        "desde": base, "hasta": ultima, "mi_precio": mi, "cruce": cruce, "url": p.get("url")})
    res.sort(key=lambda c: (c["cruce"] is None, -abs(c["pct"])))
    return res

def armar_datos(cfg: dict, hist: dict, estado_cad: dict, ahora: str) -> dict:
    nombres = {k: v["nombre"] for k, v in cfg["cadenas"].items()}
    pend = {tuple(x) for x in cfg["pendientes"]}
    lecturas = sorted(hist)
    limite = (datetime.fromisoformat(ahora) - timedelta(days=7)).isoformat(timespec="minutes")
    ultimo: dict[tuple, tuple] = {}
    for f in lecturas:
        for cad, arts in hist[f].items():
            for art, p in arts.items():
                ultimo[(cad, art)] = (f, p)
    filas, sug, historial, productos = [], [], {}, {c: [] for c in nombres}
    for a in cfg["articulos"]:
        art, mi = a["articulo"], a["mi_precio"]
        cant, uni = contenido(a["descripcion"])
        precios = {}
        for cad, c in a["cadenas"].items():
            if (cad, art) not in ultimo:
                continue
            f, p = ultimo[(cad, art)]
            pid = f"{cad[:3].upper()}-{art}"
            productos[cad].append({"id_producto": pid, "nombre": p["nombre"], "marca": None, "url": p["url"],
                                   "precio": p["precio"]})
            if (art, cad) in pend:
                sug.append({"articulo": art, "descripcion": a["descripcion"], "categoria": a["categoria"],
                            "subclase": a["subclase"], "mi_precio": mi, "cadena": cad, "id_producto": pid,
                            "producto_cadena": p["nombre"], "marca": None, "url": p["url"], "puntaje": 78,
                            "precio_cadena": p["precio"]})
                continue
            if f < limite:
                continue
            iva = a.get("iva") or 21.0
            precios[cad] = {"precio": p["precio"], "precio_publicado": p["precio"], "precio_lista": p["lista"],
                            "precio_sin_impuestos": round(p["precio"] / (1 + iva / 100), 2),
                            "precio_unitario": round(p["precio"] / cant, 2) if cant else None, "unidad": uni,
                            "promo_tarjeta": p.get("promo_tarjeta"),
                            "ajustado_por_tamano": False, "producto": p["nombre"], "id_producto": pid, "url": p["url"],
                            "promo": p.get("promo"), "fecha": f, "metodo": "ean" if (a.get("ean") and not c["kg"]) else "manual",
                            "disponible": True}
            historial.setdefault(art, [])
        for f in lecturas:
            for cad in precios:
                p = hist[f].get(cad, {}).get(art)
                if p:
                    historial.setdefault(art, []).append({"cadena": cad, "fecha": f, "precio": p["precio"],
                                                          "precio_lista": p["lista"], "promo": p.get("promo"),
                                                          "nombre": p["nombre"]})
        valores = [v["precio"] for v in precios.values()]
        fila = {"articulo": art, "ean": a.get("ean"), "descripcion": a["descripcion"], "categoria": a["categoria"],
                "subclase": a["subclase"], "formato": a["formato"], "mi_precio": mi, "precios": precios,
                "iva": a.get("iva") or 21.0, "contenido": cant, "unidad": uni,
                "cadenas_encontradas": len(valores)}
        if valores:
            mn = min(valores)
            fila.update({"minimo": mn, "cadena_minimo": nombres[min(precios, key=lambda k: precios[k]["precio"])],
                         "maximo": max(valores), "promedio": round(statistics.mean(valores), 2),
                         "mediana": round(statistics.median(valores), 2),
                         "dif_vs_minimo_pct": round((mi / mn - 1) * 100, 1),
                         "dif_vs_promedio_pct": round((mi / statistics.mean(valores) - 1) * 100, 1),
                         "mas_baratos_que_yo": sum(1 for v in valores if v < mi)})
        filas.append(fila)
    cats = sorted({a["categoria"] for a in cfg["articulos"]})
    subs = {c: sorted({a["subclase"] for a in cfg["articulos"] if a["categoria"] == c}) for c in cats}
    con_datos = [c for c in nombres if any(c in f["precios"] for f in filas)]
    total_precios = sum(len(arts) for lect in hist.values() for arts in lect.values())
    ult = datetime.fromisoformat(max(hist)).strftime("%d/%m/%Y %H:%M") if hist else "-"
    return {
        "aviso": (f"Demo con precios reales de {', '.join(nombres.values())}, tomados de sus páginas web y actualizados "
                  f"automáticamente dos veces por día (última lectura: {ult}). “Mi precio” es un valor de ejemplo."),
        "estado": {"totales": {"articulos": len(cfg["articulos"]), "productos": sum(len(v) for v in productos.values()),
                               "precios": total_precios},
                   "equivalencias": {"confirmada": sum(len(f["precios"]) for f in filas), "sugerida": len(sug)},
                   "ultimas_corridas": [{"cadena": k, "nombre": nombres[k], **v} for k, v in estado_cad.items()],
                   "cadenas_configuradas": [{"clave": k, "nombre": v, "activa": True} for k, v in nombres.items()],
                   "tarea": {"corriendo": False}},
        "filtros": {"categorias": cats, "formatos": ["Hiper"], "subclases": subs},
        "comparativo": {"cadenas": {c: nombres[c] for c in con_datos}, "filas": filas},
        "sugerencias": {"total": len(sug), "nombres": nombres, "sugerencias": sug},
        "historial": historial,
        "productos": productos,
        "cambios": cambios_entre(hist, cfg, None, nombres),
        "cambios_7d": cambios_entre(hist, cfg, limite, nombres),
        "lecturas": lecturas[-60:],
    }


def main():
    cfg = json.loads((DIR / "config.json").read_text(encoding="utf-8"))
    hist_f, est_f = DIR / "historial.json", DIR / "estado.json"
    hist = json.loads(hist_f.read_text(encoding="utf-8")) if hist_f.exists() else {}
    estado = json.loads(est_f.read_text(encoding="utf-8")) if est_f.exists() else {}
    ahora = datetime.now(AR).replace(second=0, microsecond=0, tzinfo=None).isoformat(timespec="minutes")
    solo_datos = "--solo-datos" in sys.argv
    if not solo_datos:
        lectura = {}
        for clave, conf in cfg["cadenas"].items():
            log(f"[{clave}] leyendo…")
            esperados = sum(1 for a in cfg["articulos"] if clave in a["cadenas"])
            try:
                res = LECTORES[conf["tipo"]](conf, clave, cfg["articulos"])
                lectura[clave] = res
                estado[clave] = {"fin": ahora, "productos": len(res), "errores": esperados - len(res),
                                 "estado": "ok" if res else "sin_datos"}
                log(f"[{clave}] {len(res)}/{esperados} precios")
            except Exception as e:  # noqa: BLE001
                estado[clave] = {"fin": ahora, "productos": 0, "errores": esperados, "estado": "error"}
                log(f"[{clave}] ERROR: {e}")
        lectura = {k: v for k, v in lectura.items() if v}
        if lectura:
            hist[ahora] = lectura
            for k in sorted(hist)[:-MAX_LECTURAS]:
                del hist[k]
        hist_f.write_text(json.dumps(hist, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        est_f.write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")
        if not lectura:
            log("Ninguna cadena respondió; se mantienen los datos anteriores.")
    if not estado:
        estado = {k: {"fin": max(hist), "productos": len(v), "errores": 0, "estado": "ok"}
                  for k, v in hist[max(hist)].items()}
    datos = armar_datos(cfg, hist, estado, ahora)
    (RAIZ / "datos.json").write_text(json.dumps(datos, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log("datos.json actualizado")


if __name__ == "__main__":
    main()
