"""Network check: can this computer reach every data source? Run:

    .venv/bin/python -m pipeline.netcheck          (Windows: .venv\\Scripts\\python -m pipeline.netcheck)

For each host it prints OK / the error, and for SSL failures WHO issued the certificate the
laptop actually received — that tells you whether antivirus / an office proxy / the ISP is
intercepting HTTPS (issuer = Kaspersky, Avast, ESET, Zscaler, Fortinet, Jio, ... instead of a
public CA like DigiCert / Let's Encrypt / Sectigo / GlobalSign / Google Trust Services).
"""
import socket
import ssl

import config  # noqa: F401  (turns on the OS certificate store, same as the app)

HOSTS = [
    ("Symbol list (Angel One)", "margincalculator.angelone.in",
     "/OpenAPI_File/files/OpenAPIScripMaster.json"),
    ("Symbol list (Angel One, old domain)", "margincalculator.angelbroking.com",
     "/OpenAPI_File/files/OpenAPIScripMaster.json"),
    ("Symbol list (Upstox)", "assets.upstox.com",
     "/market-quote/instruments/exchange/complete.csv.gz"),
    ("Prices (Yahoo)", "query1.finance.yahoo.com", "/v8/finance/chart/RELIANCE.NS?range=5d"),
    ("Fundamentals (screener.in)", "www.screener.in", "/company/TCS/"),
    ("Corporate events (NSE)", "www.nseindia.com",
     "/api/corporate-board-meetings?index=equities"),
]


def _issuer(host):
    """Certificate actually presented to us, fetched WITHOUT verification (diagnosis only)."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, 443), timeout=10) as s:
            with ctx.wrap_socket(s, server_hostname=host) as t:
                der = t.getpeercert(binary_form=True)
        import tempfile, os
        pem = ssl.DER_cert_to_PEM_cert(der)
        with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as f:
            f.write(pem)
        try:
            d = ssl._ssl._test_decode_cert(f.name)
        finally:
            os.unlink(f.name)
        flat = lambda x: ", ".join(f"{k}={v}" for rdn in x for k, v in rdn)
        sans = [v for k, v in d.get("subjectAltName", ()) if k == "DNS"]
        return f"issued to [{flat(d['subject'])}] by [{flat(d['issuer'])}]; valid names: " \
               f"{', '.join(sans[:6])}{' …' if len(sans) > 6 else ''}"
    except Exception as e:
        return f"(could not read certificate: {type(e).__name__}: {e})"


def main():
    import requests
    print(f"Python ssl: {ssl.OPENSSL_VERSION}")
    try:
        import truststore  # noqa: F401
        print("OS certificate store: ON (truststore)")
    except ImportError:
        print("OS certificate store: OFF — run start.sh/start.bat once to install truststore")
    bad = 0
    for label, host, path in HOSTS:
        try:
            ip = socket.gethostbyname(host)
        except Exception as e:
            print(f"\n❌ {label}: DNS lookup failed for {host} ({e})"); bad += 1; continue
        try:
            r = requests.get(f"https://{host}{path}", timeout=20, stream=True,
                             headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.nseindia.com/",
                                      "Accept": "application/json,*/*"})
            print(f"\n✅ {label}: HTTP {r.status_code}  ({host} → {ip})")
            r.close()
        except Exception as e:
            bad += 1
            print(f"\n❌ {label}: {type(e).__name__}  ({host} → {ip})\n   {str(e)[:220]}")
            if "SSL" in str(e).upper() or "CERTIFICATE" in str(e).upper():
                print("   certificate received: " + _issuer(host))
    try:   # yfinance talks to Yahoo through curl_cffi, which uses its own cert file
        from curl_cffi import requests as creq
        r = creq.get("https://query1.finance.yahoo.com/v8/finance/chart/RELIANCE.NS?range=5d",
                     impersonate="chrome", timeout=20)
        print(f"\n✅ Prices via yfinance's client (curl_cffi): HTTP {r.status_code}")
    except Exception as e:
        bad += 1
        print(f"\n❌ Prices via yfinance's client (curl_cffi): {type(e).__name__}\n   {str(e)[:220]}")
    import os
    print(f"\ncurl CA bundle: {os.environ.get('CURL_CA_BUNDLE') or '(default)'}")
    print("\n" + ("All sources reachable." if not bad else
                  f"{bad} source(s) failed. Send this whole output to whoever maintains the app."))


if __name__ == "__main__":
    main()
