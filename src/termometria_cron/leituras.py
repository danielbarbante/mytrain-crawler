"""EveMultimetroENT → leituras de temperatura (seções 4.3 e 5; regra R11).

Esquema e posições levantados na versão V:2.0-105 do MyTrain (14/12/2026) e conferidos com o exemplo do
documento de requisitos (FDE, 01/12/2026 00h: trilho 20,2 °C, MCU 39,0, recebido 30/11 23:58:50):

    campo 5  = 1º Timestamp  → lido_em      (hora de referência, cheia)
    campo 6  = 2º Timestamp  → recebido_em
    campo 17 = 9º Double     → temp_mcu_c   (canal "M°C/10")
    campo 23 = 10º Double    → temp_trilho_c (canal "T°C")

Se a Frontech mudar o layout, o decodificador falha (GwtLayoutError) ou a checagem de tipos abaixo falha; nesse caso
refaça a validação da seção 5 (`python -m termometria_cron validar`) antes de ajustar estes números.
"""
from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .gwt import GwtLayoutError, GwtObjeto, decodificar

log = logging.getLogger(__name__)

ESQUEMAS = {
    "EveMultimetroENT": 46,
    "ControladoraENT": 11,
    "EventoNativoENT": 17,
    "ProprietarioENT": 5,
}

CAMPO_LIDO_EM = 5
CAMPO_RECEBIDO_EM = 6
CAMPO_TEMP_MCU = 17
CAMPO_TEMP_TRILHO = 23
ORDEM_DOUBLE_MCU = 9  # conferência: posição entre os Doubles do registro (seção 5)
ORDEM_DOUBLE_TRILHO = 10


@dataclass
class Leitura:
    id_local: int
    lido_em: datetime  # com fuso
    recebido_em: datetime | None
    temp_trilho_c: float | None
    temp_mcu_c: float | None
    bruto: dict


@dataclass
class Resultado:
    leituras: list[Leitura] = field(default_factory=list)
    registros: int = 0
    duplicadas: int = 0
    descartadas: list[dict] = field(default_factory=list)


def _bruto(obj: GwtObjeto) -> dict:
    """Todos os campos escalares do registro (auditoria): {"c<indice>": valor}."""
    saida = {}
    for i, v in enumerate(obj.campos):
        if isinstance(v, datetime):
            saida[f"c{i}"] = v.isoformat()
        elif isinstance(v, (int, float, str)) and not isinstance(v, bool):
            saida[f"c{i}"] = v
    return saida


def _ordem_double(obj: GwtObjeto, campo: int) -> int:
    return sum(1 for v in obj.campos[: campo + 1] if isinstance(v, float))


def registro_para_leitura(obj: GwtObjeto, id_local: int, fuso: ZoneInfo) -> Leitura:
    if obj.classe != "EveMultimetroENT":
        raise GwtLayoutError(f"esperava EveMultimetroENT, veio {obj.classe}")
    lido, recebido = obj.campos[CAMPO_LIDO_EM], obj.campos[CAMPO_RECEBIDO_EM]
    trilho, mcu = obj.campos[CAMPO_TEMP_TRILHO], obj.campos[CAMPO_TEMP_MCU]
    if not isinstance(lido, datetime):
        raise GwtLayoutError(f"campo {CAMPO_LIDO_EM} não é Timestamp ({lido!r}): layout do EveMultimetroENT mudou")
    for nome, v in (("recebido_em", recebido),):
        if v is not None and not isinstance(v, datetime):
            raise GwtLayoutError(f"{nome} não é Timestamp ({v!r}): layout do EveMultimetroENT mudou")
    for nome, v, campo, ordem in (("temp_trilho_c", trilho, CAMPO_TEMP_TRILHO, ORDEM_DOUBLE_TRILHO),
                                  ("temp_mcu_c", mcu, CAMPO_TEMP_MCU, ORDEM_DOUBLE_MCU)):
        if v is not None and not isinstance(v, float):
            raise GwtLayoutError(f"{nome} não é Double ({v!r}): layout do EveMultimetroENT mudou")
        if v is not None and _ordem_double(obj, campo) != ordem:
            raise GwtLayoutError(f"{nome} deixou de ser o {ordem}º Double do registro: layout mudou")
    return Leitura(
        id_local=id_local,
        lido_em=lido.replace(tzinfo=fuso),
        recebido_em=recebido.replace(tzinfo=fuso) if recebido else None,
        temp_trilho_c=trilho,
        temp_mcu_c=mcu,
        bruto=_bruto(obj),
    )


def arredondar_minuto(t: datetime) -> datetime:
    """12:59:56 → 13:00; 12:00:29 → 12:00; 12:00:30 → 12:01."""
    base = t.replace(second=0, microsecond=0)
    return base + timedelta(minutes=1) if t.second >= 30 else base


def extrair_leituras(texto: str, id_local: int, *, fuso: str = "America/Sao_Paulo", temp_min: float = -10.0,
                     temp_max: float = 80.0, agora: datetime | None = None,
                     tolerancia_futuro: timedelta = timedelta(minutes=10)) -> Resultado:
    """Decodifica a resposta de listarMultimetro, filtra (R11) e deduplica.

    Dedupe: chave (sensor, 1º timestamp ARREDONDADO ao minuto mais próximo); fica o registro de maior 2º timestamp.
    O documento de requisitos pedia truncar, mas o MyTrain manda a mesma leitura como 12:59:5x e 13:00:00 (mesma
    temperatura, recebidas com segundos de diferença): truncando, viravam duas linhas (12:59 e 13:00).
    """
    tz = ZoneInfo(fuso)
    raiz = decodificar(texto, ESQUEMAS)
    if not isinstance(raiz, list):
        raise GwtLayoutError(f"listarMultimetro deveria devolver uma lista, veio {type(raiz).__name__}")
    agora = agora or datetime.now(tz)
    res = Resultado(registros=len(raiz))
    minimo = datetime.min.replace(tzinfo=tz)

    # 1) dedupe: (sensor, 1º timestamp arredondado ao minuto), fica o de maior 2º timestamp
    por_minuto: dict[datetime, Leitura] = {}
    for obj in raiz:
        if not isinstance(obj, GwtObjeto):
            raise GwtLayoutError(f"item da lista não é objeto: {obj!r}")
        lt = registro_para_leitura(obj, id_local, tz)
        lt.lido_em = arredondar_minuto(lt.lido_em)
        atual = por_minuto.get(lt.lido_em)
        if atual is None:
            por_minuto[lt.lido_em] = lt
            continue
        res.duplicadas += 1
        if (lt.recebido_em or minimo) > (atual.recebido_em or minimo):
            por_minuto[lt.lido_em] = lt

    # 2) R11: descarta (e registra) temperatura fora da faixa e timestamps no futuro
    for lt in sorted(por_minuto.values(), key=lambda x: x.lido_em):
        motivo = None
        if lt.temp_trilho_c is None:
            motivo = "sem temperatura do trilho"
        elif not temp_min <= lt.temp_trilho_c <= temp_max:
            motivo = f"temperatura fora de {temp_min:g}..{temp_max:g} °C"
        elif lt.lido_em > agora + tolerancia_futuro:
            motivo = "lido_em no futuro"
        elif lt.recebido_em and lt.recebido_em > agora + tolerancia_futuro:
            motivo = "recebido_em no futuro"
        if motivo:
            res.descartadas.append({"lido_em": lt.lido_em.isoformat(), "temp_trilho_c": lt.temp_trilho_c,
                                    "motivo": motivo})
        else:
            res.leituras.append(lt)

    if res.descartadas:
        motivos = Counter(d["motivo"] for d in res.descartadas)
        log.warning("sensor %s: %d leituras descartadas (R11) %s; primeira %s, última %s", id_local,
                    len(res.descartadas), dict(motivos), res.descartadas[0], res.descartadas[-1])
    return res
