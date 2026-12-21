"""LocalENT → termômetros (seção 4.2).

Esquema levantado na versão V:2.0-105 (14/12/2026). Campos usados do LocalENT:

    1  ControladoraENT (campo 9 = número da controladora, ex. "20197"; null em alguns locais)
    2  comentário/nome ("Termômetro FDE")
    4  TipoEquipamentoENT (campo 2 = nome: "Sinal", "DDV", "DTQ" ...)
    7  id do local (Integer, ex. 10685)
    9  código do local ("MRS;GEE;FA;FDE;0;0;212;")

A localização geográfica NÃO vem daqui: ela já está em mrs.pontos_termometros.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

from .gwt import GwtLayoutError, GwtObjeto, decodificar

ESQUEMAS = {
    "LocalENT": 15,
    "ControladoraENT": 11,
    "DetectorENT": 69,
    "TipoEquipamentoENT": 5,
    "EstruturaLocalENT": 6,
    "OnixSatEquipamentoENT": 12,
    "ProprietarioENT": 5,
    "TConfigENT": 8,
    "UnidadeENT": 9,
}

CAMPO_CONTROLADORA = 1
CAMPO_COMENTARIO = 2
CAMPO_TIPO = 4
CAMPO_ID = 7
CAMPO_CODIGO = 9
CONTROLADORA_NUMERO = 9
TIPO_NOME = 2


@dataclass
class Sensor:
    id_local: int
    nome: str
    codigo_local: str
    controladora: str | None
    gerencia: str | None
    ramal: str | None
    km: Decimal | None
    tipo: str | None


def _sem_acento(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()


def km_do_codigo(km: str) -> Decimal | None:
    """"292+456" → 292.456; "212" → 212.000."""
    km = (km or "").strip()
    m = re.fullmatch(r"(\d+)(?:\+(\d{1,3}))?", km)
    if not m:
        return None
    metros = int(m.group(2) or 0)
    return (Decimal(m.group(1)) + Decimal(metros) / 1000).quantize(Decimal("0.001"))


def partes_codigo(codigo: str) -> tuple[str | None, str | None, Decimal | None]:
    """"MRS;GEE;<gerência>;<ramal>;0;0;<km>;" → (gerência, ramal, km)."""
    p = codigo.split(";")
    if len(p) >= 7 and p[0] == "MRS" and p[1] == "GEE":
        return p[2] or None, p[3] or None, km_do_codigo(p[6])
    return None, None, None


def eh_termometro(tipo: str | None, nome: str | None) -> bool:
    return (tipo or "").strip().lower() == "sinal" and "termometro" in _sem_acento(nome or "")


def _campo(obj, i):
    return obj.campos[i] if isinstance(obj, GwtObjeto) else None


def extrair_sensores(texto: str) -> tuple[list[Sensor], int]:
    """Devolve (termômetros, total de locais listados)."""
    raiz = decodificar(texto, ESQUEMAS)
    if not isinstance(raiz, list):
        raise GwtLayoutError(f"listarLocal deveria devolver uma lista, veio {type(raiz).__name__}")
    sensores = []
    for obj in raiz:
        if not isinstance(obj, GwtObjeto) or obj.classe != "LocalENT":
            raise GwtLayoutError(f"item inesperado em listarLocal: {obj!r}")
        id_local, codigo = obj.campos[CAMPO_ID], obj.campos[CAMPO_CODIGO]
        if not isinstance(id_local, int) or not isinstance(codigo, str):
            raise GwtLayoutError(f"LocalENT sem id/código nas posições esperadas ({id_local!r}, {codigo!r})")
        nome = obj.campos[CAMPO_COMENTARIO] or ""
        tipo_obj = obj.campos[CAMPO_TIPO]
        tipo = _campo(tipo_obj, TIPO_NOME)
        if not eh_termometro(tipo, nome):
            continue
        gerencia, ramal, km = partes_codigo(codigo)
        ctrl = _campo(obj.campos[CAMPO_CONTROLADORA], CONTROLADORA_NUMERO)
        sensores.append(Sensor(id_local=id_local, nome=nome.strip(), codigo_local=codigo, controladora=ctrl,
                               gerencia=gerencia, ramal=ramal, km=km, tipo=tipo))
    return sensores, len(raiz)
