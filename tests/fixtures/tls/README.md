# Public TLS test material

Every key in this directory is PUBLIC TEST DATA, not a secret. Never use these
certificates or keys outside a disposable test environment. Do not install either
CA in macOS Keychain, a Windows installation, or your game/default Wine prefix.
The CA signing keys are discarded during generation. `server.key` is deliberately
public and shared by the eight leaf certificates and the legacy self-signed one.

| File | Issuer | Identity | Validity |
| --- | --- | --- | --- |
| `valid.pem` | `ca.pem` | IP and DNS SAN `127.0.0.1` | 2020-2040 |
| `untrusted.pem` | `untrusted-ca.pem` | IP and DNS SAN `127.0.0.1` | 2020-2040 |
| `expired.pem` | `ca.pem` | IP and DNS SAN `127.0.0.1` | 2020-2021 |
| `hostname.pem` | `ca.pem` | DNS SAN `wrong-host.invalid` | 2020-2040 |
| `expired-untrusted.pem` | `untrusted-ca.pem` | IP and DNS SAN `127.0.0.1` | 2020-2021 |
| `hostname-untrusted.pem` | `untrusted-ca.pem` | DNS SAN `wrong-host.invalid` | 2020-2040 |
| `expired-hostname.pem` | `ca.pem` | DNS SAN `wrong-host.invalid` | 2020-2021 |
| `expired-hostname-untrusted.pem` | `untrusted-ca.pem` | DNS SAN `wrong-host.invalid` | 2020-2021 |
| `legacy-self-signed.pem` | itself | `CN=127.0.0.1`, IP and DNS SAN `127.0.0.1` | 2020-2021 |

`legacy-self-signed.pem` is not part of the case matrix. Only the TLS 1.0 legacy
mode serves it (`tls_test_server.py --legacy-tls10`). It mirrors Nadeo's
self-signed, expired account server certificates: a client sees an untrusted root
(12045) and not a revocation failure (12057), which a leaf from an unsent private
CA would give. `tests/inet_legacy.c` uses it for the account creation regression.

The roots are valid from 2019 to 2041, covering every leaf's entire validity
period. Tests fail if the clock is outside the valid control's validity window.
No certificate contains AIA, CRL, or OCSP URLs. The server sends only the leaf
certificate and listens on IPv4 loopback. The additional numeric DNS SAN lets
Wine versions with DNS-only SSL name matching validate the positive control.
Python still checks the IP SAN. These checks do not qualify Wine's IP SAN support.

## Offline checks

From the repository root:

```sh
uv run --frozen --group test pytest -q tests/test_network.py
PYTHONPATH=src/python python3 -m trackmania_mac.probes.tls_test_server
```

The server prints one JSON object containing a URL for each leaf listed above,
on separate ephemeral ports. It stays running until SIGINT, SIGTERM, or
SIGHUP. Python tests use a private OpenSSL trust context containing only `ca.pem`;
they never run Wine or modify a certificate store. Serving and testing committed
fixtures requires Python 3.12 or newer, with no dependencies or external network.

`src/shell/tools/probes/smoke-network.sh --local CONTROL_URL CASE_URL KIND` runs
`tests/network.c` against these endpoints in the game prefix (`--async` makes the
WinHTTP request asynchronous). `smoke-tls10.sh` runs `tests/inet_legacy.c`
against the `--legacy-tls10` server, and `tests/test_network_runtime.py` does the
same in a disposable prefix when `TRACKMANIA_MAC_TEST_RUNTIME` names a runtime.

Regenerate the public test material with OpenSSL 1.1.1 or newer:

```sh
PYTHONPATH=src/python python3 -m trackmania_mac.probes.tls_test_server --generate-fixtures tests/fixtures/tls
```

Regeneration replaces both roots and all leaves. An old imported root will no
longer validate the regenerated control. Never keep a prefix across regeneration.
