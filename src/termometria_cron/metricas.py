"""Métricas no CloudWatch Embedded Metric Format (EMF).

Cada chamada imprime UMA linha JSON no stdout. No Fargate o driver awslogs manda a linha para o log group, e o
CloudWatch extrai as métricas dela sozinho: a task não precisa de cloudwatch:PutMetricData. Localmente a linha só
aparece no terminal.

Namespace Quasar/TermometriaCron, dimensão Ambiente (e Resultado na métrica Execucoes). As regras de alerta do
Grafana (R9) leem estas métricas: ver README.
"""
from __future__ import annotations

import json
import sys
import time

NAMESPACE = "Quasar/TermometriaCron"

UNIDADES = {
    "Execucoes": "Count",
    "DuracaoSegundos": "Seconds",
    "LeiturasNovas": "Count",
    "Descartadas": "Count",
    "SensoresComErro": "Count",
    "Chamadas": "Count",
    "LoginFalhou": "Count",
    "VersaoIncompativel": "Count",
    "SensoresSemLeitura3h": "Count",
    "AtrasoMaxMinutos": "None",
    "FalhasSeguidas": "Count",
}


def _emitir(dimensoes: dict[str, str], valores: dict[str, float], saida=None) -> None:
    saida = saida or sys.stdout
    registro = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [{
                "Namespace": NAMESPACE,
                "Dimensions": [list(dimensoes)],
                "Metrics": [{"Name": k, "Unit": UNIDADES.get(k, "None")} for k in valores],
            }],
        },
        **dimensoes,
        **valores,
    }
    saida.write(json.dumps(registro, ensure_ascii=False) + "\n")
    saida.flush()


def publicar(ambiente: str, resultado: str, valores: dict[str, float], saida=None) -> None:
    """Uma linha com Execucoes por Resultado (ok|parcial|erro|pulado) e outra com os demais valores."""
    _emitir({"Ambiente": ambiente, "Resultado": resultado}, {"Execucoes": 1}, saida)
    if valores:
        _emitir({"Ambiente": ambiente}, {k: float(v) for k, v in valores.items() if v is not None}, saida)
