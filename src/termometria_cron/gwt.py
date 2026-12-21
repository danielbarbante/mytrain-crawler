"""Desserializador genérico de respostas GWT-RPC (seção 5 dos requisitos).

Formato: `//OK[v1,...,vN,["tabela","de","strings"],flags,versao]`. Respostas grandes chegam quebradas em
`[...].concat([...],[...])`. O vetor é lido de trás para frente:

- numa posição de objeto, 0 = null, negativo = referência (base 1) a um objeto já lido, positivo = índice (base 1)
  na tabela de strings. Se a string for uma assinatura de classe (`pacote.Classe/hash`), começa um objeto novo;
  senão é o valor de um campo declarado como String;
- cada objeto novo (inclusive Integer/Double/Timestamp/ArrayList) ganha o próximo número na tabela de objetos, que
  é o que as referências negativas apontam;
- tipos da JRE têm serializadores próprios (abaixo); classes do MyTrain são lidas como uma lista de N campos, todos
  em posição de objeto, com N vindo do esquema (ESQUEMAS em leituras.py / locais.py).

A Frontech pode mudar a ordem/quantidade de campos a cada versão: classe desconhecida, token fora do lugar ou sobra
no vetor viram GwtLayoutError, e o job para em vez de gravar lixo.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


class GwtError(Exception):
    pass


class GwtLayoutError(GwtError):
    """A resposta não bate com o esquema conhecido (provável mudança de versão do MyTrain)."""


@dataclass
class GwtObjeto:
    classe: str  # nome curto, ex. EveMultimetroENT
    assinatura: str  # assinatura completa com o hash de serialização
    campos: list[Any] = field(default_factory=list)

    def __repr__(self) -> str:
        return f"<{self.classe} {len(self.campos)} campos>"


def desmontar(texto: str) -> tuple[list, list[str], int, int]:
    """Separa (vetor de valores, tabela de strings, flags, versão), juntando os pedaços do `.concat(`."""
    if not texto.startswith("//OK"):
        raise GwtError(f"resposta não é //OK: {texto[:60]!r}")
    corpo = texto[4:]
    dec = json.JSONDecoder()
    try:
        vetor, i = dec.raw_decode(corpo)
        if corpo.startswith(".concat(", i):
            i += len(".concat(")
            while True:
                parte, i = dec.raw_decode(corpo, i)
                vetor.extend(parte)
                if corpo[i] == ",":
                    i += 1
                    continue
                if corpo[i] != ")":
                    raise GwtError(f"concat malformado na posição {i}")
                i += 1
                break
    except (json.JSONDecodeError, IndexError) as e:
        raise GwtError(f"resposta GWT malformada: {e}") from None
    if corpo[i:].strip():
        raise GwtError(f"sobra após o vetor: {corpo[i:i + 40]!r}")
    if len(vetor) < 3 or not isinstance(vetor[-3], list):
        raise GwtError("resposta sem tabela de strings")
    return vetor[:-3], vetor[-3], int(vetor[-2]), int(vetor[-1])


_ASSINATURA = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+/\d+")


def eh_assinatura(texto: str) -> bool:
    """`pacote.Classe/123456` (com o hash numérico). Qualquer outra coisa é valor de String."""
    return _ASSINATURA.fullmatch(texto) is not None


def _nome_curto(assinatura: str) -> str:
    return assinatura.split("/", 1)[0].rsplit(".", 1)[-1]


_INTEIROS = {"Integer", "Short", "Byte"}
_REAIS = {"Double", "Float"}
_LISTAS = {"ArrayList", "LinkedList", "Vector", "HashSet", "LinkedHashSet", "TreeSet"}


class Leitor:
    def __init__(self, texto: str, esquemas: dict[str, int]):
        valores, self.strings, self.flags, self.versao = desmontar(texto)
        if self.versao != 7:
            raise GwtLayoutError(f"versão de protocolo GWT inesperada: {self.versao}")
        self._pilha = valores[::-1]  # lido de trás para frente
        self._pos = 0
        self.objetos: list[Any] = []
        self.esquemas = esquemas

    # -- primitivos --------------------------------------------------------------------------------------------

    def _token(self):
        if self._pos >= len(self._pilha):
            raise GwtLayoutError("fim inesperado do vetor")
        v = self._pilha[self._pos]
        self._pos += 1
        return v

    def _int(self) -> int:
        v = self._token()
        if not isinstance(v, int) or isinstance(v, bool):
            raise GwtLayoutError(f"esperava inteiro na posição {self._pos}, veio {v!r}")
        return v

    def _num(self) -> float:
        v = self._token()
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            raise GwtLayoutError(f"esperava número na posição {self._pos}, veio {v!r}")
        return float(v)

    def _string(self, indice: int) -> str:
        if not 1 <= indice <= len(self.strings):
            raise GwtLayoutError(f"índice de string fora da tabela: {indice} (posição {self._pos})")
        return self.strings[indice - 1]

    # -- objetos -----------------------------------------------------------------------------------------------

    def _registrar(self, obj) -> int:
        self.objetos.append(obj)
        return len(self.objetos) - 1

    def ler(self) -> Any:
        """Lê o próximo valor em posição de objeto (ou de String declarada)."""
        v = self._int()
        if v == 0:
            return None
        if v < 0:
            if -v > len(self.objetos):
                raise GwtLayoutError(f"referência {v} a objeto ainda não lido (posição {self._pos})")
            return self.objetos[-v - 1]
        texto = self._string(v)
        if not eh_assinatura(texto):
            return texto  # valor de campo String
        nome = _nome_curto(texto)
        if nome in _INTEIROS:
            slot = self._registrar(None)
            self.objetos[slot] = self._int()
            return self.objetos[slot]
        if nome in _REAIS:
            slot = self._registrar(None)
            self.objetos[slot] = self._num()
            return self.objetos[slot]
        if nome == "Boolean":
            slot = self._registrar(None)
            self.objetos[slot] = bool(self._int())
            return self.objetos[slot]
        if nome == "String":
            slot = self._registrar(None)
            self.objetos[slot] = self._string(self._int())
            return self.objetos[slot]
        if nome == "Timestamp":
            # Serializador do MyTrain: ano-1900, mês (0-11), dia, hora, minuto, segundo.
            slot = self._registrar(None)
            ano, mes, dia, hora, minuto, segundo = (self._int() for _ in range(6))
            try:
                self.objetos[slot] = datetime(ano + 1900, mes + 1, dia, hora, minuto, segundo)
            except ValueError as e:
                raise GwtLayoutError(f"Timestamp inválido {ano, mes, dia, hora, minuto, segundo}: {e}") from None
            return self.objetos[slot]
        if nome in _LISTAS:
            lista: list = []
            self._registrar(lista)
            n = self._int()
            if n < 0:
                raise GwtLayoutError(f"tamanho de lista negativo: {n}")
            for _ in range(n):
                lista.append(self.ler())
            return lista
        if nome not in self.esquemas:
            raise GwtLayoutError(f"classe sem esquema conhecido: {texto}")
        obj = GwtObjeto(nome, texto)
        self._registrar(obj)
        obj.campos = [self.ler() for _ in range(self.esquemas[nome])]
        return obj

    def ler_tudo(self) -> Any:
        """Lê o valor raiz e exige que o vetor tenha sido consumido por inteiro."""
        raiz = self.ler()
        if self._pos != len(self._pilha):
            raise GwtLayoutError(f"sobraram {len(self._pilha) - self._pos} valores após a raiz (esquema mudou?)")
        return raiz


def decodificar(texto: str, esquemas: dict[str, int]) -> Any:
    return Leitor(texto, esquemas).ler_tudo()
