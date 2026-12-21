"""Ponto de entrada: `python -m termometria_cron [ciclo|backfill|sensores|validar|init-db]`.

Sem argumento = `ciclo`: uma rodada e sai (o agendamento é externo: EventBridge Scheduler → ECS Fargate).
Códigos de saída: 0 ok/parcial/pulado, 1 erro inesperado, 2 falha no MyTrain (login, versão, indisponível).
"""
from __future__ import annotations

import argparse
import logging
import sys
from collections import defaultdict
from datetime import date

from .ciclo import SAIDA_ERRO, SAIDA_MYTRAIN, SAIDA_OK, executar
from .config import get_settings
from .db import Database, sigla
from .leituras import extrair_leituras
from .locais import extrair_sensores
from .mytrain import MyTrainClient, MyTrainError


def _configurar_log() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        stream=sys.stdout)
    # R10: o httpx loga cada requisição em INFO; só avisos e erros dele (nunca o corpo do login).
    for nome in ("httpx", "httpcore"):
        logging.getLogger(nome).setLevel(logging.WARNING)


def _validar(args) -> int:
    """Imprime a série de 'Temperatura Trilho' para conferir com Consultas → Diário Local no MyTrain (seção 5)."""
    s = get_settings()
    dias = [date.fromisoformat(d) for d in args.dias.split(",")]
    pedidos = {x.strip().upper() for x in args.sensores.split(",")}
    with MyTrainClient(s) as c:
        sensores, _ = extrair_sensores(c.listar_locais(s.qtde_locais))
        escolhidos = [x for x in sensores if sigla(x.nome) in pedidos or str(x.id_local) in pedidos]
        faltando = pedidos - {sigla(x.nome) for x in escolhidos} - {str(x.id_local) for x in escolhidos}
        if faltando:
            print(f"não encontrados: {sorted(faltando)}; disponíveis: {[sigla(x.nome) for x in sensores]}")
            return SAIDA_ERRO
        meses = sorted({(d.year, d.month) for d in dias})
        for sensor in escolhidos:
            por_dia = defaultdict(list)
            for ano, mes in meses:
                res = extrair_leituras(c.listar_multimetro(sensor.id_local, ano, mes), sensor.id_local,
                                       fuso=s.fuso, temp_min=s.temp_min_c, temp_max=s.temp_max_c)
                for lt in res.leituras:
                    por_dia[lt.lido_em.date()].append(lt)
            for d in dias:
                print(f"\n{sensor.nome} (id_local {sensor.id_local}) — {d:%d/%m/%Y}")
                print("  lido_em  recebido_em          trilho °C  MCU °C")
                for lt in por_dia.get(d, []):
                    rec = lt.recebido_em.strftime("%d/%m %H:%M:%S") if lt.recebido_em else "-"
                    print(f"  {lt.lido_em:%H:%M}    {rec:<20} {lt.temp_trilho_c:>9.1f}  {lt.temp_mcu_c or 0:>6.1f}")
                if not por_dia.get(d):
                    print("  (sem leituras)")
    return SAIDA_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="termometria_cron", description="MyTrain (termometria de trilho) → PostGIS")
    sub = ap.add_subparsers(dest="comando")
    c = sub.add_parser("ciclo", help="uma rodada do cron (padrão)")
    c.add_argument("--forcar-sensores", action="store_true", help="relista os sensores mesmo já tendo listado hoje")
    b = sub.add_parser("backfill", help="carga inicial: de HISTORICO_DESDE (2026-09) até o mês corrente (R6)")
    b.add_argument("--desde", help="AAAA-MM (padrão: HISTORICO_DESDE)")
    sub.add_parser("sensores", help="só atualiza termometria_sensores a partir do MyTrain")
    v = sub.add_parser("validar", help="imprime a série para conferir com o gráfico do MyTrain (não grava)")
    v.add_argument("--sensores", default="FDE,FJC,FBA", help="siglas ou id_local, separados por vírgula")
    v.add_argument("--dias", required=True, help="AAAA-MM-DD separados por vírgula")
    sub.add_parser("init-db", help="aplica sql/001_schema.sql e sai")
    args = ap.parse_args(argv)
    comando = args.comando or "ciclo"

    _configurar_log()
    log = logging.getLogger("termometria_cron")
    settings = get_settings()

    if comando == "init-db":
        db = Database(settings)
        try:
            db.init_schema()
        finally:
            db.close()
        log.info("schema aplicado em %s", settings.db_schema)
        return SAIDA_OK
    if comando == "validar":
        try:
            return _validar(args)
        except MyTrainError as e:
            log.error("MyTrain: %s", e)
            return SAIDA_MYTRAIN
    if comando == "sensores":
        return _so_sensores(settings, log)
    if comando == "backfill":
        return executar(settings, "backfill", desde=args.desde)
    return executar(settings, "ciclo", forcar_sensores=getattr(args, "forcar_sensores", False))


def _so_sensores(settings, log) -> int:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    db = Database(settings)
    try:
        with MyTrainClient(settings) as c:
            sensores, total = extrair_sensores(c.listar_locais(settings.qtde_locais))
        if not sensores:
            log.error("nenhum termômetro entre os %d locais", total)
            return SAIDA_ERRO
        info = db.gravar_sensores(sensores, datetime.now(ZoneInfo(settings.fuso)))
        for x in sensores:
            log.info("  %s  %-16s ctrl %s  %s %s km %s", x.id_local, x.nome, x.controladora, x.gerencia, x.ramal, x.km)
        log.info("sensores: %s", info)
        return SAIDA_OK
    except MyTrainError as e:
        log.error("MyTrain: %s", e)
        return SAIDA_MYTRAIN
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
