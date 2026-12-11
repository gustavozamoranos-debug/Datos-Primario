"""Recalcula los percentiles de primario_linea_base.json desde el histórico PI por minuto.

Uso (fuera de Render, con pandas y pyarrow):
    python scripts/linea_base_primario.py ruta/pi_1min.parquet [dias]

pi_1min.parquet: tabla ancha (una columna por tag, índice de tiempo por minuto), la misma que generó el
análisis histórico del proyecto «Predictive sloth». Solo reemplaza «percentiles», «generado» y «periodo»;
las referencias (firmas de atollo, modelos) se mantienen.
"""
import json
import sys
from pathlib import Path

import pandas as pd

TAGS = ["S110CR001:II", "S110CR01:PIT017", "S110CR01:ZIT011", "S120FE001:SIT040", "S110CR01:TIT015A",
        "S110CR01:TIT015B", "S110CR01:LIT029", "S110CR01:VIT014A", "S110CR01:VIT014B", "S110CR01:TIT028A",
        "S110CR01:TIT028B", "S110CR01:TIT019", "S110CR01:TIT020", "S110CR01:PIT019", "S110CR01:PIT020",
        "S110CR01:FIT019", "S110CR01:FIT020"]
OPERANDO = 20.0   # % de corriente: chancador girando


def main(ruta: str, dias: int = 365):
    w = pd.read_parquet(ruta)
    w.index = w.index.tz_convert("UTC")
    run = w["S110CR001:II"] > OPERANDO
    desde = w.index[-1] - pd.Timedelta(days=dias)
    sel = run & (w.index >= desde)
    pct = {}
    for t in TAGS:
        s = w.loc[sel, t].dropna()
        q = s.quantile([.01, .05, .25, .5, .75, .95, .99]).round(2).tolist()
        pct[t] = dict(zip(["p01", "p05", "p25", "p50", "p75", "p95", "p99"], q), n_min=int(len(s)))
    dif = (w["S110CR01:TIT015B"] - w["S110CR01:TIT028A"])[sel].dropna()
    q = dif.quantile([.01, .05, .25, .5, .75, .95, .99]).round(2).tolist()
    pct["TIT015B-TIT028A"] = dict(zip(["p01", "p05", "p25", "p50", "p75", "p95", "p99"], q), n_min=int(len(dif)))
    destino = Path(__file__).resolve().parent.parent / "primario_linea_base.json"
    data = json.loads(destino.read_text(encoding="utf-8"))
    data.update(percentiles=pct, generado=pd.Timestamp.now().date().isoformat(),
                periodo=dict(desde=desde.date().isoformat(), hasta=w.index[-1].date().isoformat()))
    destino.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Línea base actualizada: {len(pct)} señales, {data['periodo']}")


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 365)
