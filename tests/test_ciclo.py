from datetime import date, datetime
from zoneinfo import ZoneInfo

from conftest import fixture
from termometria_cron.ciclo import SAIDA_MYTRAIN, SAIDA_OK, executar, meses_desde, meses_do_ciclo
from termometria_cron.mytrain import MyTrainError, MyTrainLoginError

SP = ZoneInfo("America/Sao_Paulo")


def test_meses_do_ciclo_r4():
    assert meses_do_ciclo(date(2026, 12, 14)) == [(2026, 12)]
    assert meses_do_ciclo(date(2026, 12, 1)) == [(2026, 11), (2026, 12)]
    assert meses_do_ciclo(date(2026, 12, 2)) == [(2026, 11), (2026, 12)]
    assert meses_do_ciclo(date(2026, 12, 3)) == [(2026, 12)]
    assert meses_do_ciclo(date(2027, 1, 1)) == [(2026, 12), (2027, 1)]


def test_meses_desde_r6():
    assert meses_desde("2026-09", date(2026, 12, 14)) == [(2026, 9), (2026, 10), (2026, 11), (2026, 12)]
    assert meses_desde("2026-11", date(2027, 1, 5)) == [(2026, 11), (2026, 12), (2027, 1)]


class DbFalso:
    def __init__(self, settings, lock=True, ja_listou_hoje=True):
        self._lock = lock
        self._listou = ja_listou_hoje
        self.execucoes = {}
        self.gravadas = {}
        self.sensores_gravados = None

    def try_lock(self):
        return self._lock

    def lock(self, espera_max_s):
        return self._lock

    def abrir_execucao(self, comando, iniciado_em, status="rodando"):
        i = len(self.execucoes) + 1
        self.execucoes[i] = {"comando": comando, "status": status}
        return i

    def fechar_execucao(self, id_, **kw):
        self.execucoes[id_].update(kw)

    def sensores_atualizados_desde(self, desde):
        return self._listou

    def gravar_sensores(self, sensores, visto_em):
        self.sensores_gravados = sensores
        return {"listados": len(sensores)}

    def sensores_ativos(self):
        return [{"id_local": 10685, "nome": "Termômetro FDE"}, {"id_local": 10806, "nome": "TERMOMETRO FJC"}]

    def gravar_leituras(self, id_local, leituras):
        self.gravadas[id_local] = len(leituras)
        return len(leituras)

    def frescor(self):
        return [{"id_local": 10685, "nome": "Termômetro FDE", "ultima": datetime(2026, 12, 14, 12, tzinfo=SP)}]

    def falhas_seguidas(self):
        return 0

    def close(self):
        pass


class ClienteFalso:
    def __init__(self, settings, falha_em=None, login_falha=False):
        self.chamadas = 0
        self.falha_em = falha_em
        self.login_falha = login_falha
        self.meses = []

    def login(self):
        self.chamadas += 1
        if self.login_falha:
            raise MyTrainLoginError("login recusado")

    def listar_locais(self, qtde):
        self.chamadas += 1
        return fixture("listar_local.txt.gz")

    def listar_multimetro(self, id_local, ano, mes):
        self.chamadas += 1
        self.meses.append((id_local, ano, mes))
        if id_local == self.falha_em:
            raise MyTrainError("timeout")
        return fixture("listar_multimetro_10685_2026_12.txt.gz")

    def close(self):
        pass


def rodar(settings, db, cli, **kw):
    return executar(settings, db_factory=lambda s: db, client_factory=lambda s: cli,
                    agora=kw.pop("agora", datetime(2026, 12, 14, 12, 30, tzinfo=SP)), **kw)


def test_ciclo_ok(settings, capsys):
    db, cli = DbFalso(settings), ClienteFalso(settings)
    assert rodar(settings, db, cli) == SAIDA_OK
    ex = db.execucoes[1]
    assert ex["status"] == "ok" and ex["leituras_novas"] == 650 and ex["sensores"] == 2
    assert db.sensores_gravados is None  # já tinha listado hoje (R3)
    assert '"Resultado": "ok"' in capsys.readouterr().out


def test_primeira_rodada_do_dia_lista_sensores(settings):
    db, cli = DbFalso(settings, ja_listou_hoje=False), ClienteFalso(settings)
    rodar(settings, db, cli)
    assert len(db.sensores_gravados) == 10


def test_falha_de_um_sensor_nao_para_os_demais_r5(settings):
    db, cli = DbFalso(settings), ClienteFalso(settings, falha_em=10685)
    assert rodar(settings, db, cli) == SAIDA_OK
    ex = db.execucoes[1]
    assert ex["status"] == "parcial"
    assert db.gravadas == {10806: 325}
    assert "erro" in ex["detalhes"]["por_sensor"]["10685"]


def test_lock_ocupado_pula_r1(settings, capsys):
    db, cli = DbFalso(settings, lock=False), ClienteFalso(settings)
    assert rodar(settings, db, cli) == SAIDA_OK
    assert db.execucoes[1]["status"] == "pulado"
    assert cli.chamadas == 0
    assert '"Resultado": "pulado"' in capsys.readouterr().out


def test_login_falho_gera_erro_e_metrica_criterio_5(settings, capsys):
    db, cli = DbFalso(settings), ClienteFalso(settings, login_falha=True)
    assert rodar(settings, db, cli) == SAIDA_MYTRAIN
    assert db.execucoes[1]["status"] == "erro"
    assert db.execucoes[1]["erro"].startswith("login")
    saida = capsys.readouterr().out
    assert '"LoginFalhou": 1.0' in saida and '"Resultado": "erro"' in saida


def test_dia_1_busca_tambem_o_mes_anterior(settings):
    db, cli = DbFalso(settings), ClienteFalso(settings)
    rodar(settings, db, cli, agora=datetime(2026, 12, 1, 0, 30, tzinfo=SP))
    assert {(a, m) for _, a, m in cli.meses} == {(2026, 11), (2026, 12)}
