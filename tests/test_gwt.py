from datetime import datetime

import pytest

from conftest import resposta_gwt
from termometria_cron.gwt import GwtError, GwtLayoutError, GwtObjeto, decodificar, desmontar, eh_assinatura

STRINGS = [
    "java.util.ArrayList/4159755760",  # 1
    "pkg.model.Coisa/123",  # 2
    "java.lang.Double/858496421",  # 3
    "texto livre",  # 4
    "java.sql.Timestamp/1769758459",  # 5
    "java.lang.Integer/3438268394",  # 6
    "em 06/03/2026 controladora 20403",  # 7 (tem "/" mas não é assinatura)
]


def test_desmontar_junta_concat():
    texto = '//OK[1,2].concat([3,4],[5,["a"],0,7])'
    valores, strings, flags, versao = desmontar(texto)
    assert valores == [1, 2, 3, 4, 5]
    assert strings == ["a"] and flags == 0 and versao == 7


def test_desmontar_recusa_ex():
    with pytest.raises(GwtError):
        desmontar('//EX[2,1,["java.lang.RuntimeException/515124647","x"],0,7]')


def test_assinatura_exige_hash_numerico():
    assert eh_assinatura("java.sql.Timestamp/1769758459")
    assert not eh_assinatura("em 06/03/2026 controladora 20403")
    assert not eh_assinatura("Termômetro FDE")


def test_objetos_referencias_e_tipos_da_jre():
    # ArrayList[2]: Coisa{Double 1.5, "texto livre", Timestamp, Integer 0},
    #              Coisa{ref ao Integer 0, null, string com "/", ref à 1ª Coisa}
    leitura = [
        1, 2,
        2, 3, 1.5, 4, 5, 126, 11, 1, 13, 30, 5, 6, 0,
        2, -5, 0, 7, -2,
    ]
    lista = decodificar(resposta_gwt(leitura, STRINGS), {"Coisa": 4})
    a, b = lista
    assert isinstance(a, GwtObjeto) and a.classe == "Coisa"
    assert a.campos == [1.5, "texto livre", datetime(2026, 12, 1, 13, 30, 5), 0]
    # tabela de objetos: 1 lista, 2 Coisa a, 3 Double, 4 Timestamp, 5 Integer 0, 6 Coisa b
    assert b.campos[0] == 0  # -5 → o Integer 0 já lido
    assert b.campos[1] is None
    assert b.campos[2] == "em 06/03/2026 controladora 20403"
    assert b.campos[3] is a


def test_referencia_a_inteiro_reaproveitado():
    leitura = [1, 3, 6, 0, 6, 7, -2]  # lista de 3: Integer 0 (objeto 2), Integer 7, ref ao objeto 2
    assert decodificar(resposta_gwt(leitura, STRINGS), {}) == [0, 7, 0]


def test_sobra_no_vetor_e_erro_de_layout():
    leitura = [1, 1, 6, 5, 99]
    with pytest.raises(GwtLayoutError, match="sobraram"):
        decodificar(resposta_gwt(leitura, STRINGS), {})


def test_classe_sem_esquema_e_erro_de_layout():
    with pytest.raises(GwtLayoutError, match="sem esquema"):
        decodificar(resposta_gwt([1, 1, 2, 0], STRINGS), {})


def test_referencia_para_frente_e_erro():
    with pytest.raises(GwtLayoutError, match="ainda não lido"):
        decodificar(resposta_gwt([1, 1, -9], STRINGS), {})
