"""Uma rodada do job (seção 8): ciclo a cada 30 min, ou backfill manual (R6)."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import metricas
from .config import Settings
from .db import Database
from .gwt import GwtError, GwtLayoutError
from .leituras import Leitura, extrair_leituras
from .locais import extrair_sensores
from .mytrain import MyTrainClient, MyTrainError, MyTrainLoginError, MyTrainVersaoError

log = logging.getLogger(__name__)

SAIDA_OK = 0
SAIDA_ERRO = 1
SAIDA_MYTRAIN = 2  # login recusado, versão do site mudou, MyTrain fora


def mes_anterior(ano: int, mes: int) -> tuple[int, int]:
    return (ano - 1, 12) if mes == 1 else (ano, mes - 1)


def meses_do_ciclo(hoje: date) -> list[tuple[int, int]]:
    """R4: mês corrente; nos dias 1 e 2 também o anterior (dados que chegam atrasados)."""
    atual = (hoje.year, hoje.month)
    return [mes_anterior(*atual), atual] if hoje.day <= 2 else [atual]


def meses_desde(inicio: str, hoje: date) -> list[tuple[int, int]]:
    """R6: de AAAA-MM até o mês corrente, inclusive."""
    ano, mes = (int(x) for x in inicio.split("-")[:2])
    saida = []
    while (ano, mes) <= (hoje.year, hoje.month):
        saida.append((ano, mes))
        ano, mes = (ano + 1, 1) if mes == 12 else (ano, mes + 1)
    return saida


@dataclass
class Rodada:
    comando: str
    status: str = "ok"
    sensores: int = 0
    leituras_novas: int = 0
    descartadas: int = 0
    sensores_com_erro: int = 0
    erro: str | None = None
    login_falhou: bool = False
    versao_incompativel: bool = False
    detalhes: dict = field(default_factory=dict)


def executar(settings: Settings, comando: str = "ciclo", *, desde: str | None = None,
             forcar_sensores: bool = False, agora: datetime | None = None,
             db_factory=Database, client_factory=MyTrainClient) -> int:
    t0 = time.monotonic()
    tz = ZoneInfo(settings.fuso)
    agora = agora or datetime.now(tz)
    rodada = Rodada(comando)
    db = None
    client = None
    exec_id = None
    try:
        db = db_factory(settings)
        obteve = db.try_lock() if comando == "ciclo" else db.lock(espera_max_s=900)
        if not obteve:
            # R1: a anterior ainda está rodando: esta é pulada e registrada.
            rodada.status = "pulado"
            exec_id = db.abrir_execucao(comando, agora, "pulado")
            db.fechar_execucao(exec_id, status="pulado", sensores=None, leituras_novas=None, descartadas=None,
                               chamadas=0, erro="rodada anterior ainda em andamento", detalhes=None)
            log.warning("rodada anterior ainda em andamento; pulando (R1)")
            return _encerrar(settings, rodada, db, t0, 0, SAIDA_OK)

        exec_id = db.abrir_execucao(comando, agora)
        client = client_factory(settings)
        client.login()

        # R3: lista de sensores uma vez por dia (primeira rodada após 00h) e sempre no backfill.
        inicio_dia = agora.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
        if forcar_sensores or comando == "backfill" or not db.sensores_atualizados_desde(inicio_dia):
            sensores, total = extrair_sensores(client.listar_locais(settings.qtde_locais))
            if not sensores:
                raise GwtLayoutError(f"nenhum termômetro entre os {total} locais (filtro ou layout mudou?)")
            info = db.gravar_sensores(sensores, agora)
            rodada.detalhes["sensores"] = info
            log.info("sensores atualizados: %d termômetros entre %d locais", len(sensores), total)

        ativos = db.sensores_ativos()
        rodada.sensores = len(ativos)
        if not ativos:
            raise RuntimeError("nenhum sensor ativo em termometria_sensores")

        hoje = agora.astimezone(tz).date()
        meses = meses_desde(desde or settings.historico_desde, hoje) if comando == "backfill" else meses_do_ciclo(hoje)
        rodada.detalhes["meses"] = [f"{a}-{m:02d}" for a, m in meses]
        por_sensor = rodada.detalhes.setdefault("por_sensor", {})

        for s in ativos:
            det = {"nome": s["nome"], "registros": 0, "duplicadas": 0, "descartadas": 0, "novas": 0}
            por_sensor[str(s["id_local"])] = det
            try:
                leituras: list[Leitura] = []
                for ano, mes in meses:
                    res = extrair_leituras(
                        client.listar_multimetro(s["id_local"], ano, mes), s["id_local"], fuso=settings.fuso,
                        temp_min=settings.temp_min_c, temp_max=settings.temp_max_c, agora=agora,
                        tolerancia_futuro=timedelta(minutes=settings.tolerancia_futuro_min),
                    )
                    leituras.extend(res.leituras)
                    det["registros"] += res.registros
                    det["duplicadas"] += res.duplicadas
                    det["descartadas"] += len(res.descartadas)
                    if res.descartadas:
                        det.setdefault("descartes", []).extend(res.descartadas[:20])
                # R5: uma transação por sensor; a falha de um não interrompe os demais.
                det["novas"] = db.gravar_leituras(s["id_local"], leituras)
                det["leituras"] = len(leituras)
                rodada.leituras_novas += det["novas"]
                rodada.descartadas += det["descartadas"]
            except (MyTrainVersaoError, GwtLayoutError) as e:
                # Vale para todos os sensores: não adianta continuar.
                det["erro"] = str(e)
                rodada.versao_incompativel = True
                rodada.sensores_com_erro += 1
                raise
            except MyTrainLoginError as e:
                det["erro"] = str(e)
                rodada.sensores_com_erro += 1
                raise
            except (MyTrainError, GwtError, Exception) as e:  # noqa: B014 — erro de um sensor só
                det["erro"] = f"{type(e).__name__}: {e}"
                rodada.sensores_com_erro += 1
                log.exception("sensor %s (%s) falhou", s["id_local"], s["nome"])

        if rodada.sensores_com_erro == 0:
            rodada.status = "ok"
        elif rodada.sensores_com_erro < len(ativos):
            rodada.status = "parcial"
            rodada.erro = f"{rodada.sensores_com_erro} de {len(ativos)} sensores falharam"
        else:
            rodada.status = "erro"
            rodada.erro = "todos os sensores falharam"
    except MyTrainLoginError as e:
        rodada.status, rodada.erro, rodada.login_falhou = "erro", f"login: {e}", True
        log.error("login no MyTrain falhou (senha trocada?): %s", e)
    except (MyTrainVersaoError, GwtLayoutError) as e:
        rodada.status, rodada.erro, rodada.versao_incompativel = "erro", f"versão/layout do MyTrain: {e}", True
        log.error("o MyTrain mudou de versão ou de layout; atualizar hashes/esquemas e refazer a validação: %s", e)
    except MyTrainError as e:
        rodada.status, rodada.erro = "erro", f"mytrain: {e}"
        log.error("MyTrain: %s", e)
    except Exception as e:
        rodada.status, rodada.erro = "erro", f"{type(e).__name__}: {e}"
        log.exception("falha na rodada")
    finally:
        if client is not None:
            client.close()

    chamadas = client.chamadas if client is not None else 0
    if db is not None and exec_id is not None:
        try:
            db.fechar_execucao(exec_id, status=rodada.status, sensores=rodada.sensores,
                               leituras_novas=rodada.leituras_novas, descartadas=rodada.descartadas,
                               chamadas=chamadas, erro=rodada.erro, detalhes=rodada.detalhes)
        except Exception:
            log.exception("não consegui registrar a execução")
    if rodada.status in ("ok", "parcial"):
        saida = SAIDA_OK
    elif rodada.login_falhou or rodada.versao_incompativel or (rodada.erro or "").startswith("mytrain"):
        saida = SAIDA_MYTRAIN
    else:
        saida = SAIDA_ERRO
    return _encerrar(settings, rodada, db, t0, chamadas, saida)


def _encerrar(settings: Settings, rodada: Rodada, db, t0: float, chamadas: int, saida: int) -> int:
    valores: dict[str, float | None] = {
        "DuracaoSegundos": round(time.monotonic() - t0, 1),
        "Chamadas": chamadas,
        "LeiturasNovas": rodada.leituras_novas,
        "Descartadas": rodada.descartadas,
        "SensoresComErro": rodada.sensores_com_erro,
        "LoginFalhou": int(rodada.login_falhou),
        "VersaoIncompativel": int(rodada.versao_incompativel),
    }
    resumo = {"comando": rodada.comando, "status": rodada.status, "sensores": rodada.sensores,
              "leituras_novas": rodada.leituras_novas, "descartadas": rodada.descartadas, "chamadas": chamadas,
              "erro": rodada.erro}
    if db is not None and rodada.status != "pulado":
        try:
            limite = datetime.now(ZoneInfo(settings.fuso)) - timedelta(hours=settings.horas_sem_leitura_alerta)
            frescor = db.frescor()
            atrasados = [f["nome"] for f in frescor if f["ultima"] is None or f["ultima"] < limite]
            ultimas = [f["ultima"] for f in frescor if f["ultima"] is not None]
            valores["SensoresSemLeitura3h"] = len(atrasados)
            if ultimas:
                agora = datetime.now(ZoneInfo(settings.fuso))
                valores["AtrasoMaxMinutos"] = round((agora - min(ultimas)).total_seconds() / 60, 1)
            valores["FalhasSeguidas"] = db.falhas_seguidas()
            resumo["sem_leitura_3h"] = atrasados
            if atrasados:
                log.warning("sensores ativos sem leitura nova há mais de %.0f h (R9b): %s",
                            settings.horas_sem_leitura_alerta, atrasados)
        except Exception:
            log.exception("não consegui calcular o frescor das leituras")
    if db is not None:
        try:
            db.close()
        except Exception:
            pass
    metricas.publicar(settings.ambiente, rodada.status, valores)
    log.info("resumo %s", json.dumps(resumo, ensure_ascii=False, default=str))
    return saida
