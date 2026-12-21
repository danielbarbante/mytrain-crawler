import logging

import httpx
import pytest

from termometria_cron.mytrain import MyTrainClient, MyTrainError, MyTrainLoginError, MyTrainVersaoError

OK_LOGIN = '//OK[1,["sucesso"],0,7]'
OK_VAZIO = '//OK[0,1,["java.util.ArrayList/4159755760"],0,7]'


class Servidor:
    """MockTransport com uma fila de respostas por servlet."""

    def __init__(self, roteiro: dict[str, list]):
        self.roteiro = {k: list(v) for k, v in roteiro.items()}
        self.pedidos: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.pedidos.append(req)
        servlet = req.url.path.rsplit("/", 1)[-1]
        resp = self.roteiro[servlet].pop(0)
        if isinstance(resp, Exception):
            raise resp
        status, corpo = resp if isinstance(resp, tuple) else (200, resp)
        headers = {"Set-Cookie": "JSESSIONID=abc; Path=/mytrain2"} if servlet == "servletUsuarioACT" else {}
        return httpx.Response(status, text=corpo, headers=headers)


def cliente(settings, servidor):
    return MyTrainClient(settings, transport=httpx.MockTransport(servidor), dormir=lambda s: None)


def test_login_e_cabecalhos(settings):
    srv = Servidor({"servletUsuarioACT": [OK_LOGIN], "servletMultimetroACT": [OK_VAZIO]})
    with cliente(settings, srv) as c:
        assert c.listar_multimetro(10685, 2026, 12) == OK_VAZIO
    login, chamada = srv.pedidos
    assert login.headers["X-GWT-Permutation"] == settings.gwt_permutation
    assert login.headers["Content-Type"].startswith("text/x-gwt-rpc")
    assert "senha-teste" in login.content.decode()
    assert chamada.headers["Cookie"] == "JSESSIONID=abc"
    assert chamada.content.decode().endswith("|10685|2026|12|7|")


def test_login_recusado(settings):
    srv = Servidor({"servletUsuarioACT": ['//OK[1,["-10"],0,7]']})
    with cliente(settings, srv) as c, pytest.raises(MyTrainLoginError):
        c.login()


def test_ex_refaz_login_uma_vez_e_repete(settings):
    srv = Servidor({
        "servletUsuarioACT": [OK_LOGIN, OK_LOGIN],
        "servletMultimetroACT": ['//EX[1,["com.google.gwt.user.client.rpc.SerializationException/x"],0,7]',
                                 OK_VAZIO],
    })
    with cliente(settings, srv) as c:
        assert c.listar_multimetro(1, 2026, 12) == OK_VAZIO
    assert [p.url.path.rsplit("/", 1)[-1] for p in srv.pedidos] == [
        "servletUsuarioACT", "servletMultimetroACT", "servletUsuarioACT", "servletMultimetroACT"]


def test_redirect_para_login_conta_como_sessao_perdida(settings):
    srv = Servidor({"servletUsuarioACT": [OK_LOGIN, OK_LOGIN],
                    "servletLocalACT": [(302, ""), OK_VAZIO]})
    with cliente(settings, srv) as c:
        assert c.listar_locais(2000) == OK_VAZIO


def test_ex_repetido_depois_do_relogin_vira_erro(settings):
    ex = '//EX[1,["java.lang.RuntimeException/1"],0,7]'
    srv = Servidor({"servletUsuarioACT": [OK_LOGIN, OK_LOGIN], "servletMultimetroACT": [ex, ex]})
    with cliente(settings, srv) as c, pytest.raises(MyTrainError):
        c.listar_multimetro(1, 2026, 12)


def test_versao_incompativel(settings):
    ex = '//EX[2,1,["com.google.gwt.user.client.rpc.IncompatibleRemoteServiceException/3936916533","x"],0,7]'
    srv = Servidor({"servletUsuarioACT": [OK_LOGIN], "servletMultimetroACT": [ex]})
    with cliente(settings, srv) as c, pytest.raises(MyTrainVersaoError):
        c.listar_multimetro(1, 2026, 12)


def test_retry_com_backoff_em_5xx_e_rede(settings):
    esperas = []
    srv = Servidor({"servletUsuarioACT": [OK_LOGIN],
                    "servletMultimetroACT": [(503, ""), httpx.ConnectTimeout("x"), OK_VAZIO]})
    settings.backoff_base_s = 2
    c = MyTrainClient(settings, transport=httpx.MockTransport(srv), dormir=esperas.append)
    assert c.listar_multimetro(1, 2026, 12) == OK_VAZIO
    assert [e for e in esperas if e >= 1] == [2, 4]  # backoff exponencial
    c.close()


def test_desiste_apos_3_tentativas(settings):
    srv = Servidor({"servletUsuarioACT": [OK_LOGIN], "servletMultimetroACT": [(500, "")] * 3})
    with cliente(settings, srv) as c, pytest.raises(MyTrainError, match="3 tentativas"):
        c.listar_multimetro(1, 2026, 12)


def test_pausa_minima_entre_chamadas(settings):
    esperas, relogio = [], [100.0]
    settings.min_pausa_s = 1.0
    srv = Servidor({"servletUsuarioACT": [OK_LOGIN], "servletMultimetroACT": [OK_VAZIO]})
    c = MyTrainClient(settings, transport=httpx.MockTransport(srv), dormir=esperas.append,
                      relogio=lambda: relogio[0])
    c.listar_multimetro(1, 2026, 12)
    assert esperas == [1.0]  # a 2ª chamada esperou 1 s depois do login
    c.close()


def test_senha_nunca_vai_para_o_log(settings, caplog):
    caplog.set_level(logging.DEBUG)
    srv = Servidor({"servletUsuarioACT": [httpx.ConnectError("falhou com corpo senha-teste")] * 3})
    with cliente(settings, srv) as c, pytest.raises(MyTrainError) as exc:
        c.login()
    assert "senha-teste" not in caplog.text
    assert "senha-teste" not in str(exc.value)
