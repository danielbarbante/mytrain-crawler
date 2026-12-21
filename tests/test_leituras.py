from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from conftest import fixture
from termometria_cron.gwt import GwtLayoutError, GwtObjeto
from termometria_cron.leituras import arredondar_minuto, extrair_leituras, registro_para_leitura

SP = ZoneInfo("America/Sao_Paulo")
AGORA = datetime(2026, 12, 14, 12, 30, tzinfo=SP)


@pytest.fixture(scope="module")
def fde():
    return extrair_leituras(fixture("listar_multimetro_10685_2026_12.txt.gz"), 10685, agora=AGORA)


def test_resposta_real_fde_bate_com_o_exemplo_dos_requisitos(fde):
    # Seção 5: FDE 01/12 00h → trilho 20,2 °C, MCU 39,0, recebido 30/11 23:58:50
    primeira = fde.leituras[0]
    assert primeira.lido_em == datetime(2026, 12, 1, 0, 0, tzinfo=SP)
    assert primeira.recebido_em == datetime(2026, 11, 30, 23, 58, 50, tzinfo=SP)
    assert primeira.temp_trilho_c == 20.2
    assert primeira.temp_mcu_c == 39.0
    assert primeira.lido_em.utcoffset() == timedelta(hours=-3)


def test_resposta_real_fde_contagens(fde):
    assert fde.registros == 1153
    assert len(fde.leituras) == 325  # 365 com truncamento: 40 pares :59/:00 eram a mesma leitura
    assert fde.duplicadas == 1153 - 325
    assert not fde.descartadas
    chaves = [lt.lido_em for lt in fde.leituras]
    assert len(chaves) == len(set(chaves)) and chaves == sorted(chaves)
    assert all(lt.lido_em.second == 0 for lt in fde.leituras)
    assert all(-10 <= lt.temp_trilho_c <= 80 for lt in fde.leituras)


def test_bruto_guarda_todos_os_canais(fde):
    bruto = fde.leituras[0].bruto
    assert bruto["c23"] == 20.2 and bruto["c17"] == 39.0
    assert bruto["c5"] == "2026-12-01T00:00:00"
    assert len([v for v in bruto.values() if isinstance(v, float)]) >= 20


def _registro(lido: datetime, recebido: datetime | None, trilho, mcu=40.0) -> GwtObjeto:
    campos = [None] * 46
    campos[2] = -1.0
    campos[5], campos[6] = lido, recebido
    for i in (7, 9, 10, 11, 12, 13, 14):
        campos[i] = 0.0
    campos[17], campos[23] = mcu, trilho
    return GwtObjeto("EveMultimetroENT", "x.EveMultimetroENT/1", campos)


def test_layout_mudou_quando_campo_de_tempo_nao_e_timestamp():
    obj = _registro(datetime(2026, 12, 1), None, 20.0)
    obj.campos[5] = 3.3
    with pytest.raises(GwtLayoutError):
        registro_para_leitura(obj, 1, SP)


def test_layout_mudou_quando_trilho_deixa_de_ser_o_10o_double():
    obj = _registro(datetime(2026, 12, 1), None, 20.0)
    obj.campos[7] = None  # some um Double antes: o trilho vira o 9º
    with pytest.raises(GwtLayoutError, match="10º Double"):
        registro_para_leitura(obj, 1, SP)


def test_dedupe_fica_com_maior_recebido_e_r11(monkeypatch):
    base = datetime(2026, 12, 1, 12, 0, 18)
    registros = [
        _registro(base, datetime(2026, 12, 1, 12, 1), 30.0),
        _registro(base + timedelta(seconds=1), datetime(2026, 12, 1, 12, 3), 31.0),  # maior recebido
        _registro(base + timedelta(seconds=2), datetime(2026, 12, 1, 12, 2), 32.0),
        _registro(datetime(2026, 12, 1, 13, 0), datetime(2026, 12, 1, 13, 1), 120.2),  # fora da faixa
        _registro(datetime(2026, 12, 1, 14, 0), datetime(2026, 12, 1, 14, 1), -10.0),  # limite: fica
        _registro(datetime(2026, 12, 20, 0, 0), None, 25.0),  # futuro
    ]
    monkeypatch.setattr("termometria_cron.leituras.decodificar", lambda texto, esquemas: registros)
    res = extrair_leituras("//OK[]", 7, agora=datetime(2026, 12, 2, tzinfo=SP))
    assert res.duplicadas == 2
    assert [(lt.lido_em.hour, lt.lido_em.minute, lt.temp_trilho_c) for lt in res.leituras] == [(12, 0, 31.0),
                                                                                               (14, 0, -10.0)]
    assert sorted(d["motivo"] for d in res.descartadas) == ["lido_em no futuro", "temperatura fora de -10..80 °C"]


def test_arredonda_ao_minuto_mais_proximo():
    assert arredondar_minuto(datetime(2026, 12, 14, 12, 59, 56)) == datetime(2026, 12, 14, 13, 0)
    assert arredondar_minuto(datetime(2026, 12, 14, 12, 0, 29)) == datetime(2026, 12, 14, 12, 0)
    assert arredondar_minuto(datetime(2026, 12, 31, 23, 59, 30)) == datetime(2027, 1, 1, 0, 0)


def test_copia_das_59_junta_com_a_hora_cheia(monkeypatch):
    registros = [
        _registro(datetime(2026, 12, 14, 12, 59, 57), datetime(2026, 12, 14, 12, 56, 20), 52.2),
        _registro(datetime(2026, 12, 14, 13, 0, 0), datetime(2026, 12, 14, 12, 56, 34), 52.2),
    ]
    monkeypatch.setattr("termometria_cron.leituras.decodificar", lambda texto, esquemas: registros)
    res = extrair_leituras("//OK[]", 7, agora=datetime(2026, 12, 15, tzinfo=SP))
    assert len(res.leituras) == 1 and res.duplicadas == 1
    assert res.leituras[0].lido_em == datetime(2026, 12, 14, 13, 0, tzinfo=SP)
    assert res.leituras[0].recebido_em.second == 34
