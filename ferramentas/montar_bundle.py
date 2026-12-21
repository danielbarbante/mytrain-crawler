"""Monta certs/mytrain-bundle.pem: CAs do certifi + o intermediário que o MyTrain não envia.

O servidor do MyTrain entrega só o certificado folha (Let's Encrypt YE2 → Root YE → ISRG Root X2), e clientes fora do navegador acusam
"unable to verify the first certificate". Em vez de desligar a verificação, baixamos o intermediário
pela URL "CA Issuers" (AIA) do próprio certificado e o acrescentamos ao bundle.

Uso (rodar de novo quando o certificado do site for renovado):
    python ferramentas/montar_bundle.py [--host www.mytrain.com.br] [--saida certs/mytrain-bundle.pem]
"""
import argparse
import ssl
import sys
import urllib.request
from pathlib import Path

import certifi
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID


def _aia_emissor(cert: x509.Certificate) -> str | None:
    try:
        aia = cert.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
    except x509.ExtensionNotFound:
        return None
    urls = [d.access_location.value for d in aia if d.access_method == AuthorityInformationAccessOID.CA_ISSUERS]
    return urls[0] if urls else None


def _baixar(url: str) -> x509.Certificate:
    with urllib.request.urlopen(url, timeout=30) as r:
        dados = r.read()
    try:
        return x509.load_der_x509_certificate(dados)
    except ValueError:
        return x509.load_pem_x509_certificate(dados)


def intermediarios(host: str, confiaveis: set[str], max_niveis: int = 4) -> list[tuple[x509.Certificate, str]]:
    """Segue a cadeia "CA Issuers" a partir da folha até um emissor que já está no certifi.

    Cada elo baixado tem a assinatura conferida contra o próximo; o último elo precisa ser emitido por uma raiz
    do certifi (por nome). Nenhuma raiz nova é acrescentada: só intermediários.
    """
    # Só lê o certificado folha (sem confiar nele): ele serve apenas para achar a URL do emissor.
    atual = x509.load_pem_x509_certificate(ssl.get_server_certificate((host, 443)).encode())
    cadeia: list[tuple[x509.Certificate, str]] = []
    for _ in range(max_niveis):
        if atual.issuer.rfc4514_string() in confiaveis:
            return cadeia
        url = _aia_emissor(atual)
        if not url:
            break
        emissor = _baixar(url)
        atual.verify_directly_issued_by(emissor)
        cadeia.append((emissor, url))
        atual = emissor
    raise SystemExit("não cheguei a uma raiz do certifi seguindo CA Issuers")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="www.mytrain.com.br")
    ap.add_argument("--saida", default=str(Path(__file__).resolve().parents[1] / "certs" / "mytrain-bundle.pem"))
    args = ap.parse_args()

    base = Path(certifi.where()).read_bytes()
    confiaveis = {c.subject.rfc4514_string() for c in x509.load_pem_x509_certificates(base)}
    cadeia = intermediarios(args.host, confiaveis)
    extra = b"".join(
        f"\n# Intermediario do MyTrain: {c.subject.rfc4514_string()} emitido por {c.issuer.rfc4514_string()} "
        f"(de {u}, valido ate {c.not_valid_after_utc:%Y-%m-%d})\n".encode() + c.public_bytes(Encoding.PEM)
        for c, u in cadeia
    )
    descricao = " + ".join(c.subject.rfc4514_string() for c, _ in cadeia)
    saida = Path(args.saida)
    saida.parent.mkdir(parents=True, exist_ok=True)
    saida.write_bytes(base.rstrip() + b"\n" + extra)

    # Confere: com o bundle novo a verificação tem que passar.
    ctx = ssl.create_default_context(cafile=str(saida))
    with ctx.wrap_socket(__import__("socket").create_connection((args.host, 443), timeout=30),
                         server_hostname=args.host):
        pass
    print(f"bundle gravado em {saida} com {descricao}; verificação TLS ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
