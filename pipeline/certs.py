"""Make every HTTP client trust the operating system's certificates.

Work laptops / antivirus often inspect HTTPS: they re-sign every site with a company root that is
installed in the OS certificate store (so browsers are fine) but is NOT in Python's bundled list,
so Python requests fail with "certificate verify failed / doesn't match".

Two clients are used here:
  * requests (symbol list, screener.in, NSE)  -> `truststore` makes it use the OS store directly
  * curl_cffi (yfinance / Yahoo prices)       -> only reads a PEM file, so we write one:
    certifi's public roots + every root exported from the OS store, and point CURL_CA_BUNDLE at it.
Best-effort: any failure leaves the defaults in place (which work on normal networks).
"""
import os
import ssl
import subprocess
import sys
from pathlib import Path


def _os_roots_pem():
    pems = []
    if sys.platform == "win32":
        for store in ("ROOT", "CA"):
            try:
                for der, enc, _trust in ssl.enum_certificates(store):
                    if enc == "x509_asn":
                        pems.append(ssl.DER_cert_to_PEM_cert(der))
            except Exception:
                pass
    elif sys.platform == "darwin":
        for kc in ("/Library/Keychains/System.keychain",
                   "/System/Library/Keychains/SystemRootCertificates.keychain",
                   str(Path.home() / "Library/Keychains/login.keychain-db")):
            try:
                out = subprocess.run(["security", "find-certificate", "-a", "-p", kc],
                                     capture_output=True, text=True, timeout=20).stdout
                if "BEGIN CERTIFICATE" in out:
                    pems.append(out)
            except Exception:
                pass
    else:
        for f in ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
                  "/etc/ssl/cert.pem"):
            try:
                pems.append(Path(f).read_text())
                break
            except Exception:
                pass
    return "\n".join(pems)


def setup(cache_dir: Path):
    try:
        import truststore
        truststore.inject_into_ssl()
    except Exception:
        pass
    if any(os.environ.get(v) for v in ("SSL_CERT_FILE", "CURL_CA_BUNDLE")):
        return                                         # user/IT already configured a bundle
    try:
        import certifi
        extra = _os_roots_pem()
        if not extra:
            return
        bundle = cache_dir / "ca_bundle.pem"
        text = Path(certifi.where()).read_text() + "\n" + extra
        if not bundle.exists() or bundle.read_text() != text:
            bundle.write_text(text)
        os.environ["CURL_CA_BUNDLE"] = str(bundle)
    except Exception:
        pass
