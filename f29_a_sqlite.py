"""
f29_a_sqlite.py - Lee los F29 (PDF) de UNA carpeta y guarda cada codigo en SQLite.

Uso:
    pip install pdfplumber
    pip install pytesseract opencv-python     (solo para escaneados; requiere Tesseract instalado)
    python f29_a_sqlite.py "C:\\temp\\f29" --db "C:\\temp\\f29.db"

Los PDF solo se leen. Se puede correr varias veces: los archivos sin cambios se saltan.
"""
import argparse
import hashlib
import re
import sqlite3
from pathlib import Path

import pdfplumber

ESQUEMA = """
create table if not exists archivo (
    id       integer primary key,
    nombre   text not null unique,
    md5      text not null,
    rut      text,
    periodo  text,              -- yyyy-mm
    folio    text,
    metodo   text,              -- texto | decodificado | ocr
    estado   text not null,     -- ok | revisar | no_es_f29 | pdf_invalido | requiere_ocr
    detalle  text
);
create table if not exists f29_valor (
    archivo_id  integer not null references archivo(id) on delete cascade,
    rut         text,
    periodo     text,
    codigo      text not null,  -- texto, para no perder el cero de '077'
    valor       numeric,        -- null si no es un numero (ej. una fecha)
    valor_texto text not null,  -- tal como aparece en el PDF
    primary key (archivo_id, codigo)
);
create index if not exists ix_f29 on f29_valor (rut, periodo, codigo);
"""

CODIGOS_TASA = {"115"}          # valores con decimales, no con separador de miles
RE_CODIGO = re.compile(r"\d{2,4}")
RE_VALOR = re.compile(r"-?\d[\d.,/]*")
RE_RUT = re.compile(r"(\d{1,2})\.(\d{3})\.(\d{3})-([\dkK])")


class NoEsF29(Exception):
    pass


class RequiereOCR(Exception):
    pass


# ---------------------------------------------------------------- utilidades

def a_numero(codigo, texto):
    if codigo in CODIGOS_TASA:
        try:
            return float(texto.replace(",", "."))
        except ValueError:
            return None
    if re.fullmatch(r"-?(\d+|\d{1,3}(\.\d{3})+)", texto):
        return int(texto.replace(".", ""))
    return None


def limpiar_rut(texto):
    m = RE_RUT.search(texto)
    return f"{m[1]}{m[2]}{m[3]}-{m[4].upper()}" if m else None


def agrupar_lineas(chars):
    """Agrupa caracteres en lineas y palabras. Palabra = dict(g=glifos, x0, x1)."""
    lineas = []
    for c in sorted(chars, key=lambda c: (c["top"] + c["bottom"]) / 2):
        y = (c["top"] + c["bottom"]) / 2
        if lineas and y - lineas[-1][0] < 2.5:
            lineas[-1][1].append(c)
        else:
            lineas.append((y, [c]))
    salida = []
    for y, cs in lineas:
        palabras = []
        for c in sorted(cs, key=lambda c: c["x0"]):
            if palabras and c["x0"] - palabras[-1]["x1"] <= max(1.5, 0.25 * c["size"]):
                palabras[-1]["g"].append(c["text"])
                palabras[-1]["x1"] = c["x1"]
            else:
                palabras.append({"g": [c["text"]], "x0": c["x0"], "x1": c["x1"]})
        salida.append((y, palabras))
    return salida


def centro(p):
    return (p["x0"] + p["x1"]) / 2


def fila_encabezado(lineas):
    """Fila 'Codigo Glosa Valor Codigo Glosa Valor': 6 palabras, las 3 ultimas
    iguales a las 3 primeras. Se reconoce aunque la fuente venga codificada."""
    for i, (_, w) in enumerate(lineas):
        if len(w) == 6 and all(w[k]["g"] == w[k + 3]["g"] for k in range(3)):
            return i
    return None


def columna_totales(lineas):
    """Las 5 filas 91, 92, 93, 795 y 94: misma columna, largos 2-2-2-3-2 y mismo
    primer glifo en las de largo 2. Devuelve [(indice_linea, palabra), ...]."""
    largos = [2, 2, 2, 3, 2]
    for i in range(len(lineas) - 4):
        for p in lineas[i][1]:
            col = []
            for k in range(5):
                q = next((q for q in lineas[i + k][1]
                          if abs(centro(q) - centro(p)) < 3 and len(q["g"]) == largos[k]), None)
                if q is None:
                    break
                col.append((i + k, q))
            if len(col) == 5 and len({col[k][1]["g"][0] for k in (0, 1, 2, 4)}) == 1:
                return col
    return None


# ------------------------------------------- PDF con la fuente codificada

def aprender_mapa(lineas):
    """Estos PDF se ven bien, pero su texto interno son glifos sin significado.
    Los codigos fijos del formulario permiten deducir que digito es cada glifo."""
    mapa = {}

    def aprender(glifos, texto):
        for g, t in zip(glifos, texto):
            if mapa.setdefault(g, t) != t:
                raise ValueError("mapa de digitos contradictorio")

    fijas = [("01", "02", "05"), ("06", "610", "08"), ("09", "55", "314")]
    n = 0
    for _, w in lineas:
        if n < 3 and len(w) >= 6 and [len(w[j]["g"]) for j in (0, 2, 4)] == [len(t) for t in fijas[n]]:
            for j, t in zip((0, 2, 4), fijas[n]):
                aprender(w[j]["g"], t)
            n += 1
    if n < 3:
        raise NoEsF29("no se encontraron los codigos fijos del formulario")
    col = columna_totales(lineas)
    if col:
        for (_, p), t in zip(col, ("91", "92", "93", "795", "94")):
            aprender(p["g"], t)
    if set(mapa.values()) != set("0123456789"):
        raise ValueError("no se pudieron deducir los 10 digitos")
    return mapa


def cabecera_codificada(lineas, mapa):
    """RUT, periodo y folio salen del extremo derecho de las primeras lineas.
    De paso aprende los glifos del punto y del guion usando el RUT."""
    rut = periodo = folio = None
    for _, w in lineas[:8]:
        g = w[-1]["g"]
        t = "".join(mapa.get(x, "?") for x in g)
        m = re.search(r"\d{1,2}\?\d{3}\?\d{3}\?[\d?]$", t)
        if m and rut is None:
            mapa.setdefault(g[-6], ".")
            mapa.setdefault(g[-2], "-")
            s = "".join(mapa.get(x, "K") for x in g[m.start():])
            rut = limpiar_rut(s)
        elif re.search(r"20\d{2}(0[1-9]|1[0-2])$", t) and len(re.search(r"\d+$", t)[0]) == 6:
            periodo = f"{t[-6:-2]}-{t[-2:]}"
        elif folio is None and re.search(r"\d{9,}$", t):
            folio = re.search(r"\d{9,}$", t)[0]
    return rut, periodo, folio


# --------------------------------------------------- lectura de la tabla

def leer_tabla(lineas, txt):
    """txt(palabra) -> texto legible. Devuelve ({codigo: valor_texto}, [avisos])."""
    valores, avisos = {}, []
    col = columna_totales(lineas)
    if col is None:
        raise NoEsF29("no se encontro el bloque 91-94")

    enc = fila_encabezado(lineas)
    if enc is not None:                      # sin encabezado = formulario sin movimiento
        h = lineas[enc][1]
        fin = col[0][0]
        for i in range(enc + 1, fin):        # formato nuevo: fila 931/932/60/922/915
            if {"922", "915"} <= {txt(p) for p in lineas[i][1]}:
                fin = i
                break
        for mitad, (hc, hv) in enumerate(((h[0], h[2]), (h[3], h[5]))):
            limite = h[3]["x0"] - 2 if mitad == 0 else float("inf")
            codigos, montos = [], []
            for y, w in lineas[enc + 1:fin]:
                for p in w:
                    t = txt(p)
                    if abs(centro(p) - centro(hc)) < 15 and RE_CODIGO.fullmatch(t):
                        codigos.append(t)
                    elif p["x1"] > centro(hv) and p["x0"] < limite and p["x0"] > hc["x1"] \
                            and RE_VALOR.fullmatch(t):
                        montos.append(t)
            # Se emparejan por orden y no por altura: cuando la glosa ocupa dos
            # lineas, el valor queda en una linea distinta a la del codigo.
            if len(codigos) != len(montos):
                avisos.append(f"columna {mitad + 1}: {len(codigos)} codigos y {len(montos)} valores")
                continue
            valores.update(zip(codigos, montos))

    for (i, p), cod in zip(col, ("91", "92", "93", "795", "94")):
        for q in lineas[i][1]:
            if q["x0"] > p["x1"] and RE_VALOR.fullmatch(txt(q)):
                valores[cod] = txt(q)
                break
    return valores, avisos


def leer_pdf(ruta):
    with pdfplumber.open(ruta) as pdf:
        chars = pdf.pages[0].chars
    if len(chars) < 100:
        raise RequiereOCR()

    if any(c["text"].startswith("(cid:") for c in chars):
        # Aqui NO se descartan espacios: un "espacio" puede ser un digito.
        lineas = agrupar_lineas(chars)
        mapa = aprender_mapa(lineas)
        rut, periodo, folio = cabecera_codificada(lineas, mapa)
        valores, avisos = leer_tabla(lineas, lambda p: "".join(mapa.get(g, "?") for g in p["g"]))
        return rut, periodo, folio, "decodificado", valores, avisos

    lineas = agrupar_lineas([c for c in chars if not c["text"].isspace()])
    txt = lambda p: "".join(p["g"])
    todo = "\n".join("".join(txt(p) for p in w) for _, w in lineas)
    if "FORMULARIO29" not in todo or "CERTIFICADO" in todo:
        raise NoEsF29("comprobante, certificado u otro documento")
    rut, periodo, folio = cabecera_texto(todo)
    valores, avisos = leer_tabla(lineas, txt)
    return rut, periodo, folio, "texto", valores, avisos


def cabecera_texto(todo):
    m = re.search(r"RUT\[?03\]?(\d{1,2}\.\d{3}\.\d{3}-[\dkK])", todo) or RE_RUT.search(todo)
    rut = limpiar_rut(m[0]) if m else None
    periodo = None
    m = re.search(r"PERIODO\[?15\]?(20\d{2})(0[1-9]|1[0-2])", todo)
    if m:
        periodo = f"{m[1]}-{m[2]}"
    else:
        m = re.search(r"PERIODO\[?15\]?(\d{2})/(\d{4})", todo)
        if m:
            periodo = f"{m[2]}-{m[1]}"
    m = re.search(r"FOLIO\[?07\]?(\d+)", todo)
    return rut, periodo, m[1] if m else None


# -------------------------------------------------------------------- OCR

def leer_ocr(ruta):
    import cv2
    import numpy as np
    import pypdfium2
    import pytesseract

    doc = pypdfium2.PdfDocument(str(ruta))
    img = np.array(doc[0].render(scale=400 / 72).to_pil().convert("L"))
    doc.close()

    # Borra las lineas de la tabla: si quedan, el OCR pierde numeros.
    tinta = (img < 150).astype("uint8") * 255
    hor = cv2.morphologyEx(tinta, cv2.MORPH_OPEN, np.ones((1, 120), "uint8"))
    ver = cv2.morphologyEx(tinta, cv2.MORPH_OPEN, np.ones((60, 1), "uint8"))
    img[cv2.dilate(hor | ver, np.ones((3, 3), "uint8")) > 0] = 255
    img = cv2.threshold(img, 170, 255, cv2.THRESH_BINARY)[1]
    alto, ancho = img.shape

    def ocr(y0, y1, x0, x1):
        r = img[int(alto * y0):int(alto * y1), int(ancho * x0):int(ancho * x1)]
        r = cv2.resize(r, None, fx=1.3, fy=1.3, interpolation=cv2.INTER_CUBIC)
        return pytesseract.image_to_string(r, config="--psm 6")

    cab = re.sub(r"[^\S\n]", "", ocr(0.05, 0.22, 0.70, 1.0)).upper()
    rut = limpiar_rut(cab)
    m = re.search(r"(20\d{2})(0[1-9]|1[0-2])\s*$", cab, re.M)
    periodo = f"{m[1]}-{m[2]}" if m else None
    m = re.search(r"\d{10}\s*$", cab, re.M)
    folio = m[0].strip() if m else None

    valores = {}
    for x0, x1 in ((0, 0.497), (0.497, 1)):
        for linea in ocr(0.20, 0.62, x0, x1).splitlines():
            m = re.match(r"\W*(\d{3,4})\W+.*[A-Za-z].*?\s(\d[\d.,]*)\W*$", linea)
            if m:
                valores.setdefault(m[1], m[2].rstrip(".,"))
    return rut, periodo, folio, "ocr", valores, ["leido por OCR"]


# ------------------------------------------------------------- validacion

def control_iva(valores):
    """Remanente (077) = total creditos (537) - total debitos (538), minimo 0."""
    n = lambda c: a_numero(c, valores.get(c, "0")) or 0
    esperado = max(0, n("537") - n("538"))
    if n("077") != esperado:
        return f"077={n('077')}, pero 537-538={esperado}"
    return None


# -------------------------------------------------------------- principal

def procesar(con, ruta):
    datos = ruta.read_bytes()
    md5 = hashlib.md5(datos).hexdigest()
    previo = con.execute("select id, md5, estado from archivo where nombre = ?", (ruta.name,)).fetchone()
    if previo and previo[1] == md5 and previo[2] in ("ok", "no_es_f29", "pdf_invalido"):
        return "sin cambios"

    rut = periodo = folio = metodo = detalle = None
    valores = {}
    if not datos.startswith(b"%PDF"):
        estado, detalle = "pdf_invalido", "el contenido no es un PDF"
    else:
        try:
            try:
                r = leer_pdf(ruta)
            except RequiereOCR:
                r = leer_ocr(ruta)
            rut, periodo, folio, metodo, valores, avisos = r
            error = control_iva(valores)
            if error:
                avisos.append(error)
            if not rut or not periodo:
                avisos.append("falta rut o periodo")
            estado, detalle = ("revisar" if avisos else "ok"), "; ".join(avisos) or None
        except NoEsF29 as e:
            estado, detalle = "no_es_f29", str(e)
        except ImportError as e:
            estado, detalle = "requiere_ocr", f"falta instalar: {e.name}"
        except Exception as e:                       # un PDF malo no detiene al resto
            estado, detalle = "revisar", f"{type(e).__name__}: {e}"

    with con:                                        # todo el archivo, o nada
        if previo:
            con.execute("delete from archivo where id = ?", (previo[0],))
        aid = con.execute(
            "insert into archivo (nombre, md5, rut, periodo, folio, metodo, estado, detalle) "
            "values (?,?,?,?,?,?,?,?)",
            (ruta.name, md5, rut, periodo, folio, metodo, estado, detalle)).lastrowid
        con.executemany(
            "insert into f29_valor (archivo_id, rut, periodo, codigo, valor, valor_texto) values (?,?,?,?,?,?)",
            [(aid, rut, periodo, c, a_numero(c, v), v) for c, v in valores.items()])
    return estado


def main():
    ap = argparse.ArgumentParser(description="Guarda los codigos de los F29 de una carpeta en SQLite")
    ap.add_argument("carpeta", type=Path)
    ap.add_argument("--db", type=Path, default=Path("f29.db"))
    a = ap.parse_args()
    if not a.carpeta.is_dir():
        ap.error(f"no existe la carpeta {a.carpeta}")

    con = sqlite3.connect(a.db)
    con.execute("pragma foreign_keys = on")
    con.executescript(ESQUEMA)
    pdfs = sorted(p for p in a.carpeta.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
    resumen = {}
    for i, p in enumerate(pdfs, 1):
        estado = procesar(con, p)
        resumen[estado] = resumen.get(estado, 0) + 1
        print(f"[{i}/{len(pdfs)}] {estado:12} {p.name}")
    con.close()
    print("\nResumen:", resumen)


if __name__ == "__main__":
    main()
