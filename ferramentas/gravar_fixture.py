"""Grava respostas reais do MyTrain em tests/fixtures/ (gzip) para os testes de layout (risco 9 dos requisitos).

Rodar após cada atualização do site, junto com `python -m termometria_cron validar`:
    PYTHONPATH=src python ferramentas/gravar_fixture.py --id-local 10685 --mes 2026-12

As respostas não contêm credenciais nem cookie (só o corpo da resposta é gravado).
"""
import argparse
import gzip
import sys
from pathlib import Path

from termometria_cron.config import get_settings
from termometria_cron.mytrain import MyTrainClient

DESTINO = Path(__file__).resolve().parents[1] / "tests" / "fixtures"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id-local", type=int, default=10685)
    ap.add_argument("--mes", default=None, help="AAAA-MM (padrão: só a lista de locais)")
    args = ap.parse_args()
    DESTINO.mkdir(parents=True, exist_ok=True)
    with MyTrainClient(get_settings()) as c:
        arq = DESTINO / "listar_local.txt.gz"
        arq.write_bytes(gzip.compress(c.listar_locais(2000).encode("utf-8")))
        print("gravado", arq)
        if args.mes:
            ano, mes = (int(x) for x in args.mes.split("-"))
            arq = DESTINO / f"listar_multimetro_{args.id_local}_{ano}_{mes:02d}.txt.gz"
            arq.write_bytes(gzip.compress(c.listar_multimetro(args.id_local, ano, mes).encode("utf-8")))
            print("gravado", arq)
    return 0


if __name__ == "__main__":
    sys.exit(main())
