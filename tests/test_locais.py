from decimal import Decimal

from conftest import fixture
from termometria_cron.db import sigla
from termometria_cron.locais import eh_termometro, extrair_sensores, km_do_codigo, partes_codigo

# Seção 3 dos requisitos (levantamento de 04/12/2026)
ESPERADO = {
    10685: ("FDE", "20197", "FA", "FDE", "212.000"),
    10806: ("FJC", "20200", "FA", "FJC", "292.456"),
    10814: ("FLO", "20199", "FA", "FJC", "330.460"),
    10705: ("FIR", "20201", "FA", "FOJ", "114.894"),
    10701: ("FJT", "20198", "FA", "FOJ", "95.428"),
    10884: ("FMQ", "20210", "MG", "FBC", "338.267"),
    10708: ("FBR", "20171", "MG", "FBR", "578.999"),
    10724: ("FBA", "20213", "RJ", "FBA", "24.834"),
    10697: ("FQT", "20217", "RJ", "FBA", "63.834"),
    10690: ("FPL", "20192", "RJ", "FPL", "130.934"),
}


def test_lista_real_traz_os_10_termometros_da_secao_3():
    sensores, total = extrair_sensores(fixture("listar_local.txt.gz"))
    assert total == 75
    obtido = {s.id_local: (sigla(s.nome), s.controladora, s.gerencia, s.ramal, str(s.km)) for s in sensores}
    assert obtido == ESPERADO
    assert all(s.tipo == "Sinal" for s in sensores)


def test_km_do_codigo():
    assert km_do_codigo("292+456") == Decimal("292.456")
    assert km_do_codigo("212") == Decimal("212.000")
    assert km_do_codigo("24+834") == Decimal("24.834")
    assert km_do_codigo("abc") is None


def test_partes_codigo():
    assert partes_codigo("MRS;GEE;FA;FDE;0;0;212;") == ("FA", "FDE", Decimal("212.000"))
    assert partes_codigo("MRS;ME;05+521;1;JURUBATUBA;DTQ;X;") == (None, None, None)


def test_filtro_de_termometro_ignora_caixa_e_acento():
    assert eh_termometro("Sinal", "TERMÔMETRO FPL")
    assert eh_termometro("Sinal", "Termometro FJC")
    assert not eh_termometro("DDV", "Termômetro X")
    assert not eh_termometro("Sinal", "Entre Queluz e Vila Queimada")
