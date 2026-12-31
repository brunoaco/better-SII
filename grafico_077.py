"""
grafico_077.py - Grafica un codigo del F29 a traves del tiempo, desde la base que crea f29_a_sqlite.py.

Uso (solo Python, sin instalar nada):
    python grafico_077.py "C:\\temp\\f29.db"                       -> crea grafico_077.html
    python grafico_077.py "C:\\temp\\f29.db" --codigo 504 --salida "C:\\temp\\504.html"
"""
import argparse
import json
import re
import sqlite3
from pathlib import Path

# RUT sin puntos -> nombre a mostrar. Si falta uno, se muestra el RUT.
EMPRESAS = {
    "76404822-9": "Forestal Ñielol",
    "76548133-3": "Asesorías Ñielol",
    "76325082-2": "Dicomplas Ñielol",
    "76393268-0": "Forestal Río Donguil",
}

# Un solo archivo por RUT y mes: borradores al final; primero el folio mas alto
# (la declaracion mas nueva) y, si falta el folio, el que dice "rectific" en el nombre.
CONSULTA = """
with c as (
  select a.rut, a.periodo, a.nombre, a.estado, v.valor,
    count(*) over (partition by a.rut, a.periodo) as versiones,
    row_number() over (partition by a.rut, a.periodo order by
      lower(a.nombre) like '%borrador%',
      a.folio is null, cast(a.folio as integer) desc,
      lower(a.nombre) like '%rectific%' desc,
      a.nombre desc) as orden
  from archivo a
  left join f29_valor v on v.archivo_id = a.id and v.codigo = ?
  where a.metodo is not null and a.rut is not null and a.periodo is not null
)
select rut, periodo, valor, nombre, estado, versiones from c where orden = 1 order by rut, periodo
"""

HTML = r"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>F29 código __COD__</title>
<style>
:root{color-scheme:light dark;--sup:#fff;--tinta:#191919;--tinta2:#666;--grilla:#e7e7e7;--serie:#257de0}
@media(prefers-color-scheme:dark){:root{--sup:#191919;--tinta:#efefef;--tinta2:#9c9c9c;--grilla:#303030;--serie:#338ced}}
body{margin:0;background:var(--sup);color:var(--tinta);font:15px/1.5 system-ui,sans-serif}
main{max-width:1000px;margin:auto;padding:28px 16px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:32px 0 0}p{margin:0;color:var(--tinta2)}
svg{display:block;width:100%;margin-top:8px;touch-action:pan-y}svg text{fill:var(--tinta2);font-size:12px}
.linea{fill:none;stroke:var(--serie);stroke-width:2;stroke-linejoin:round}.solo{fill:var(--serie)}
.punto{fill:var(--serie);stroke:var(--sup);stroke-width:2}
#tip{position:fixed;pointer-events:none;background:var(--sup);border:1px solid var(--grilla);border-radius:6px;padding:6px 10px;font-size:13px;max-width:290px;box-shadow:0 2px 8px #0003;overflow-wrap:anywhere}
#tip b{font-size:15px}details{margin-top:32px}summary{cursor:pointer}.tabla{overflow:auto;max-height:70vh}
table{border-collapse:collapse;width:100%;font-size:13px;margin-top:8px}th,td{text-align:left;padding:5px 10px 5px 0;border-bottom:1px solid var(--grilla)}
th{position:sticky;top:0;background:var(--sup)}.n{text-align:right;font-variant-numeric:tabular-nums}
</style></head><body><main>
<h1>__TITULO__</h1>
<p>Pesos por mes. Cada empresa tiene su propia escala. Donde la línea se corta, no hay F29 leído para ese mes.</p>
<div id="g"></div><p id="nota" style="margin-top:20px"></p>
<details><summary>Ver los datos en tabla</summary><div class="tabla"><table><thead><tr><th>Empresa</th><th>Período</th><th class="n">Valor</th><th>Archivo usado</th><th class="n">Versiones</th></tr></thead><tbody></tbody></table></div></details>
<div id="tip" hidden></div></main>
<script>
const D=__DATOS__, OMITIDOS=__OMITIDOS__;
const f=n=>String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g,'.');
const MES=['ene','feb','mar','abr','may','jun','jul','ago','sep','oct','nov','dic'];
const ix=p=>+p.slice(0,4)*12+ +p.slice(5)-1, et=i=>MES[i%12]+' '+Math.floor(i/12);
const corto=n=>n>=1e6?String(+(n/1e6).toFixed(2)).replace('.',',')+' M':n>=1e3?String(+(n/1e3).toFixed(1)).replace('.',',')+' mil':String(n);
const tip=document.getElementById('tip'),g=document.getElementById('g');
const todos=D.flatMap(e=>e.datos.map(d=>ix(d.p))),X0=Math.min(...todos),X1=Math.max(...todos,X0+1);
function paso(m){const b=10**Math.floor(Math.log10(m/3));return [1,2,2.5,5,10].map(k=>k*b).find(s=>m/s<=4)}
function dibujar(){
  g.innerHTML='';const W=Math.max(300,g.clientWidth),H=210,L=62,R=14,T=12,B=26;
  for(const e of D){
    const s=document.createElement('section'),max=Math.max(...e.datos.map(d=>d.v)),u=e.datos.at(-1);
    const h=document.createElement('h2'),r=document.createElement('p');h.textContent=e.nombre;s.append(h,r);g.append(s);
    if(!max){r.textContent=`En 0 en los ${e.datos.length} meses leídos (${et(ix(e.datos[0].p))} a ${et(ix(u.p))}).`;continue}
    r.textContent=`Último: ${f(u.v)} (${et(ix(u.p))}). Máximo: ${f(max)}.`;
    const st=paso(max),top=Math.ceil(max/st)*st,x=i=>L+(i-X0)/(X1-X0)*(W-L-R),y=v=>T+(1-v/top)*(H-T-B);
    let q='';for(let v=0;v<=top+st/2;v+=st)q+=`<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--grilla)"/><text x="${L-8}" y="${y(v)+4}" text-anchor="end">${corto(v)}</text>`;
    const cada=W<600?3:1;for(let a=Math.ceil(X0/12);a*12<=X1;a+=cada)q+=`<text x="${x(a*12)}" y="${H-6}" text-anchor="${a*12===X0?'start':'middle'}">${a}</text>`;
    const tramos=[];e.datos.forEach((d,k)=>{if(!k||ix(d.p)!==ix(e.datos[k-1].p)+1)tramos.push([]);tramos.at(-1).push(d)});
    for(const t of tramos)q+=t.length>1?`<path class="linea" d="M${t.map(d=>x(ix(d.p))+','+y(d.v)).join('L')}"/>`:`<circle class="solo" cx="${x(ix(t[0].p))}" cy="${y(t[0].v)}" r="4"/>`;
    s.insertAdjacentHTML('beforeend',`<svg viewBox="0 0 ${W} ${H}" height="${H}" role="img">${q}<g visibility="hidden"><line y1="${T}" y2="${H-B}" stroke="var(--tinta2)"/><circle class="punto" r="5"/></g></svg>`);
    const v=s.querySelector('svg'),m=v.querySelector('g');v.setAttribute('aria-label',e.nombre+': '+r.textContent);
    v.onpointermove=ev=>{const b=v.getBoundingClientRect(),px=(ev.clientX-b.left)*W/b.width;
      const d=e.datos.reduce((a,c)=>Math.abs(x(ix(c.p))-px)<Math.abs(x(ix(a.p))-px)?c:a),cx=x(ix(d.p));
      m.setAttribute('visibility','visible');const l=m.firstChild,c=m.lastChild;l.setAttribute('x1',cx);l.setAttribute('x2',cx);c.setAttribute('cx',cx);c.setAttribute('cy',y(d.v));
      tip.replaceChildren();const n=document.createElement('b');n.textContent=f(d.v);tip.append(n,document.createElement('br'),et(ix(d.p)),document.createElement('br'),d.a);tip.hidden=false;
      tip.style.left=Math.max(4,Math.min(ev.clientX+14,innerWidth-tip.offsetWidth-8))+'px';tip.style.top=Math.max(4,ev.clientY-tip.offsetHeight-12)+'px'};
    v.onpointerleave=()=>{m.setAttribute('visibility','hidden');tip.hidden=true};
  }}
dibujar();let an=innerWidth;addEventListener('resize',()=>{if(innerWidth!==an){an=innerWidth;dibujar()}});
const tb=document.querySelector('tbody');for(const e of D)for(const d of e.datos){const r=tb.insertRow();[e.nombre,d.p,f(d.v),d.a,d.n].forEach((t,k)=>{const c=r.insertCell();c.textContent=t;if(k==2||k==4)c.className='n'})}
document.getElementById('nota').textContent='Si un F29 no trae el código, se grafica como 0. Con varias versiones del mismo mes se usa una sola; la tabla dice cuál.'+(OMITIDOS.length?' Sin gráfico por tener menos de 3 meses: '+OMITIDOS.join(', ')+'.':'');
</script></body></html>"""


def main():
    ap = argparse.ArgumentParser(description="Grafica un codigo del F29 a traves del tiempo")
    ap.add_argument("db", type=Path)
    ap.add_argument("--codigo", default="077")
    ap.add_argument("--salida", type=Path)
    a = ap.parse_args()
    if not a.db.is_file():
        ap.error(f"no existe la base {a.db}")
    if not re.fullmatch(r"\d{2,4}", a.codigo):
        ap.error("el codigo debe tener entre 2 y 4 digitos, por ejemplo 077")
    salida = a.salida or Path(f"grafico_{a.codigo}.html")

    con = sqlite3.connect(a.db)
    series = {}
    for rut, periodo, valor, nombre, estado, versiones in con.execute(CONSULTA, (a.codigo,)):
        series.setdefault(rut, []).append({"p": periodo, "v": valor or 0, "a": nombre, "n": versiones})
    con.close()

    datos = [{"nombre": EMPRESAS.get(r, r), "datos": d} for r, d in series.items() if len(d) >= 3]
    datos.sort(key=lambda e: -max(d["v"] for d in e["datos"]))
    omitidos = [EMPRESAS.get(r, r) for r, d in series.items() if len(d) < 3]
    if not datos:
        raise SystemExit("No hay ninguna empresa con 3 meses o mas en la base.")

    titulo = "Remanente de crédito fiscal (código 077)" if a.codigo == "077" else f"F29, código {a.codigo}"
    js = lambda x: json.dumps(x, ensure_ascii=False).replace("<", "\\u003c")
    html = (HTML.replace("__TITULO__", titulo).replace("__COD__", a.codigo)
            .replace("__OMITIDOS__", js(omitidos)).replace("__DATOS__", js(datos)))
    salida.write_text(html, encoding="utf-8")
    print(f"Listo: {salida.resolve()} ({len(datos)} empresas)")


if __name__ == "__main__":
    main()
