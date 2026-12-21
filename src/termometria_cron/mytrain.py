"""Cliente GWT-RPC do MyTrain (seção 4 dos requisitos).

Regras aplicadas aqui:
- R2: login no início; se uma chamada responder //EX ou redirecionar para o login, refaz o login UMA vez e repete.
- R7: uma requisição por vez, pausa >= MIN_PAUSA_S entre chamadas, timeout de 60 s, até 3 tentativas com backoff
  exponencial (só para falhas de rede, 5xx e 429).
- R10: o corpo do login nunca é logado; usuário e senha vivem em SecretStr e só são revelados ao montar o corpo.
- TLS sempre verificado, com o bundle de certs/ (o servidor não manda o intermediário).
"""
from __future__ import annotations

import logging
import ssl
import time

import httpx

from .config import Settings

log = logging.getLogger(__name__)

SRV = "br.com.frontech.mytrain.client"


class MyTrainError(Exception):
    """Falha ao falar com o MyTrain (rede, HTTP, //EX)."""


class MyTrainLoginError(MyTrainError):
    """Login recusado: possível troca de senha (R9c)."""


class MyTrainVersaoError(MyTrainError):
    """IncompatibleRemoteServiceException: a Frontech publicou outra versão e os hashes mudaram (risco 9)."""


def _escapar(valor: str) -> str:
    # Strings no corpo GWT-RPC: '\' vira '\\' e '|' vira '\!'.
    return valor.replace("\\", "\\\\").replace("|", "\\!")


def _corpo(strings: list[str], payload: list[str | int]) -> str:
    partes = ["7", "0", str(len(strings)), *(_escapar(s) for s in strings), *(str(p) for p in payload)]
    return "|".join(partes) + "|"


class MyTrainClient:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None,
                 dormir=time.sleep, relogio=time.monotonic):
        self.s = settings
        self.base = settings.mytrain_url
        self._dormir = dormir
        self._relogio = relogio
        self._ultima = 0.0
        self.chamadas = 0
        kwargs: dict = {}
        if transport is not None:
            kwargs["transport"] = transport
        else:
            kwargs["verify"] = ssl.create_default_context(cafile=settings.mytrain_ca_bundle)
        self.http = httpx.Client(
            timeout=settings.timeout_s,
            follow_redirects=False,
            headers={
                "Content-Type": "text/x-gwt-rpc; charset=utf-8",
                "X-GWT-Module-Base": self.base,
                "X-GWT-Permutation": settings.gwt_permutation,
            },
            **kwargs,
        )
        self.logado = False

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> "MyTrainClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- corpos (seção 4) ----------------------------------------------------------------------------------------

    def _corpo_login(self) -> str:
        return _corpo(
            [self.base, self.s.politica_usuario, f"{SRV}.ui.proprietario.UsuarioSRV", "login",
             f"{SRV}.model.UsuarioENT/214813008", f"{SRV}.model.ProprietarioENT/4046182419",
             "java.lang.Integer/3438268394",
             self.s.mytrain_usuario.get_secret_value(), self.s.mytrain_senha.get_secret_value()],
            [1, 2, 3, 4, 1, 5, 5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 6, 0, 0, 7, self.s.mytrain_id, 0, 0, 0, 8, 0, 0, 0, 0,
             9, 0],
        )

    def _corpo_locais(self, qtde: int) -> str:
        return _corpo(
            [self.base, self.s.politica_local, f"{SRV}.ui.local.LocalSRV", "listarLocal",
             "java.lang.Integer/3438268394", "java.lang.String/2004016611", "I", "1", ""],
            [1, 2, 3, 4, 7, 5, 5, 5, 6, 6, 7, 7, 5, 28, 0, 0, 8, 9, 0, qtde],
        )

    def _corpo_multimetro(self, id_local: int, ano: int, mes: int) -> str:
        return _corpo(
            [self.base, self.s.politica_multimetro, f"{SRV}.ui.evento.MultimetroSRV", "listarMultimetro", "I",
             "java.lang.String/2004016611", "C"],
            [1, 2, 3, 4, 4, 5, 5, 5, 6, id_local, ano, mes, 7],
        )

    # -- transporte ----------------------------------------------------------------------------------------------

    def _post(self, servlet: str, corpo: str, sensivel: bool = False) -> httpx.Response:
        """POST com pausa mínima entre chamadas e retry exponencial (R7)."""
        ultimo_erro: Exception | None = None
        for tentativa in range(1, self.s.tentativas + 1):
            espera = self.s.min_pausa_s - (self._relogio() - self._ultima)
            if espera > 0:
                self._dormir(espera)
            try:
                self.chamadas += 1
                r = self.http.post(self.base + servlet, content=corpo.encode("utf-8"))
                self._ultima = self._relogio()
                if r.status_code == 429 or r.status_code >= 500:
                    raise MyTrainError(f"{servlet}: HTTP {r.status_code}")
                return r
            except (httpx.TransportError, MyTrainError) as e:
                self._ultima = self._relogio()
                # Nunca repassa a mensagem do httpx de uma chamada sensível (pode conter o corpo).
                ultimo_erro = e if not sensivel else MyTrainError(f"{servlet}: {type(e).__name__}")
                if tentativa < self.s.tentativas:
                    atraso = self.s.backoff_base_s * 2 ** (tentativa - 1)
                    log.warning("%s: tentativa %d falhou (%s); nova tentativa em %.0f s", servlet, tentativa,
                                type(e).__name__ if sensivel else e, atraso)
                    self._dormir(atraso)
        raise MyTrainError(f"{servlet}: {self.s.tentativas} tentativas sem sucesso: {ultimo_erro}")

    @staticmethod
    def _checar(servlet: str, r: httpx.Response) -> str:
        if r.is_redirect or r.status_code in (401, 403):
            raise _SessaoExpirada(f"{servlet}: HTTP {r.status_code} (sessão)")
        if r.status_code != 200:
            raise MyTrainError(f"{servlet}: HTTP {r.status_code}")
        texto = r.text
        if texto.startswith("//OK"):
            return texto
        if texto.startswith("//EX"):
            if "IncompatibleRemoteServiceException" in texto:
                raise MyTrainVersaoError(f"{servlet}: versão do MyTrain mudou (IncompatibleRemoteServiceException)")
            raise _SessaoExpirada(f"{servlet}: //EX {texto[:200]}")
        # HTML da tela de login = sessão perdida
        raise _SessaoExpirada(f"{servlet}: resposta inesperada ({texto[:80]!r})")

    # -- API ------------------------------------------------------------------------------------------------------

    def login(self) -> None:
        self.http.cookies.clear()
        r = self._post("servletUsuarioACT", self._corpo_login(), sensivel=True)
        texto = r.text if r.status_code == 200 else ""
        if not texto.startswith("//OK") or '"sucesso"' not in texto or "JSESSIONID" not in self.http.cookies:
            self.logado = False
            if "IncompatibleRemoteServiceException" in texto:
                raise MyTrainVersaoError("login: versão do MyTrain mudou (IncompatibleRemoteServiceException)")
            raise MyTrainLoginError(f"login recusado (HTTP {r.status_code}, resposta {texto[:40]!r})")
        self.logado = True
        log.info("login no MyTrain ok (proprietário %s)", self.s.mytrain_id)

    def _chamar(self, servlet: str, corpo: str) -> str:
        if not self.logado:
            self.login()
        try:
            return self._checar(servlet, self._post(servlet, corpo))
        except _SessaoExpirada as e:
            log.warning("%s; refazendo login uma vez (R2)", e)
            self.login()
            try:
                return self._checar(servlet, self._post(servlet, corpo))
            except _SessaoExpirada as e2:
                raise MyTrainError(str(e2)) from None

    def listar_locais(self, qtde: int) -> str:
        return self._chamar("servletLocalACT", self._corpo_locais(qtde))

    def listar_multimetro(self, id_local: int, ano: int, mes: int) -> str:
        return self._chamar("servletMultimetroACT", self._corpo_multimetro(id_local, ano, mes))


class _SessaoExpirada(MyTrainError):
    pass
