"""Issue and rotate the certificates for one private mTLS service on bigserver."""
import argparse
import base64
import datetime as dt
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID as Usage, NameOID

HOME = Path("/var/lib/thesis-api-tls")
DNS = "thesis-api.assistant.svc.cluster.local"
SERVER = "thesis-api-server-tls"
CLIENT = "assistant-api-client-tls"
MANAGED = "thesis-api-tls"
MARKER = "thesis.local/server-certificate"
DAY = dt.timedelta(days=1)


def kubectl(*args, body=None):
    cmd = ["/usr/local/bin/k3s", "kubectl", "--kubeconfig=/etc/rancher/k3s/k3s.yaml",
           "--namespace=assistant", "--request-timeout=20s", *args]
    proc = subprocess.run(cmd, input=json.dumps(body).encode() if body is not None else b"",
                          capture_output=True, timeout=30)
    # Errors may echo a rejected Secret. Never forward a command payload or response.
    if proc.returncode:
        raise RuntimeError("Kubernetes operation failed: " + args[0])
    return json.loads(proc.stdout) if proc.stdout.strip() else None


def key_bytes(key):
    return key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())


def certificate(name, now, ca=None, server=False):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    issuer, signer = ca if ca else (None, key)
    builder = (x509.CertificateBuilder().subject_name(subject)
               .issuer_name(issuer.subject if issuer else subject)
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now - dt.timedelta(minutes=5))
               .not_valid_after(now + (90 if ca else 3650) * DAY)
               .add_extension(x509.BasicConstraints(ca=not ca, path_length=None if ca else 0), True)
               .add_extension(x509.KeyUsage(True, False, False, False, False, not ca, not ca, False, False), True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), False))
    if ca:
        builder = builder.add_extension(x509.ExtendedKeyUsage(
            [Usage.SERVER_AUTH if server else Usage.CLIENT_AUTH]), True)
        if server:
            builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(DNS)]), False)
    return builder.sign(signer, hashes.SHA256()), key


def expires(cert):
    if hasattr(cert, "not_valid_after_utc"):
        return cert.not_valid_after_utc
    return cert.not_valid_after.replace(tzinfo=dt.timezone.utc)


def load_ca(path, now, create):
    if not path.exists():
        if not create:
            raise RuntimeError("Missing issuer, refusing to change trust automatically")
        cert, key = certificate("Assistant provider API issuer", now)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(cert.public_bytes(ser.Encoding.PEM) + key_bytes(key))
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, path)
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise RuntimeError("Unsafe issuer permissions")
    bundle = path.read_bytes()
    cert = x509.load_pem_x509_certificate(bundle)
    key = ser.load_pem_private_key(bundle[bundle.index(b"-----BEGIN PRIVATE KEY"):], password=None)
    if cert.public_key().public_numbers() != key.public_key().public_numbers() or expires(cert) < now + 120 * DAY:
        raise RuntimeError("Manual issuer rollover required")
    return cert, key


def reconcile(name, current, ca, now):
    is_server = name == SERVER
    root = ca[0].public_bytes(ser.Encoding.PEM)
    if current:
        if current["metadata"].get("labels", {}).get("app.kubernetes.io/managed-by") != MANAGED:
            raise RuntimeError("Refusing to overwrite an unmanaged Secret")
        data = {k: base64.b64decode(v, validate=True) for k, v in current["data"].items()}
        if data.get("ca.crt") != root:
            raise RuntimeError("Unexpected trust anchor")
        cert = x509.load_pem_x509_certificate(data["tls.crt"])
        key = ser.load_pem_private_key(data["tls.key"], password=None)
        cert.verify_directly_issued_by(ca[0])
        usage = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if (list(usage) != [Usage.SERVER_AUTH if is_server else Usage.CLIENT_AUTH]
                or cert.public_key().public_numbers() != key.public_key().public_numbers()):
            raise RuntimeError("Invalid key or certificate usage")
        if is_server and cert.extensions.get_extension_for_class(
                x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName) != [DNS]:
            raise RuntimeError("Unexpected service identity")
        if expires(cert) > now + 30 * DAY:
            return cert
    cert, key = certificate(DNS if is_server else "assistant-app", now, ca, is_server)
    meta = {"name": name, "namespace": "assistant", "labels": {"app.kubernetes.io/managed-by": MANAGED}}
    if current:
        meta["resourceVersion"] = current["metadata"]["resourceVersion"]
    data = {"ca.crt": root, "tls.crt": cert.public_bytes(ser.Encoding.PEM), "tls.key": key_bytes(key)}
    secret = {"apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/tls", "metadata": meta,
              "data": {k: base64.b64encode(v).decode() for k, v in data.items()}}
    kubectl("replace" if current else "create", "-f", "-", "-o", "json", body=secret)
    print("Renewed", name)
    return cert


def rollout(server):
    # The API process loads its certificate only at startup. The workspace creates
    # a fresh HTTPS session for each request and reads the mounted files again.
    template = kubectl("get", "deployment", "thesis-api", "-o", "json")["spec"]["template"]
    if not any(v.get("secret", {}).get("secretName") == SERVER for v in template["spec"].get("volumes", [])):
        return
    fingerprint = server.fingerprint(hashes.SHA256()).hex()
    if template["metadata"].get("annotations", {}).get(MARKER) != fingerprint:
        patch = {"spec": {"template": {"metadata": {"annotations": {MARKER: fingerprint}}}}}
        kubectl("patch", "deployment", "thesis-api", "--type=merge", "--field-manager=flux-client-side-apply",
                "--patch", json.dumps(patch), "-o", "json")
        print("Requested server reload")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bootstrap", action="store_true")
    args = parser.parse_args()
    if os.getuid() != 0 or socket.gethostname().split(".")[0] != "bigserver":
        raise RuntimeError("Run as root on bigserver")
    os.umask(0o077)
    HOME.mkdir(mode=0o700, exist_ok=True)
    if HOME.is_symlink() or HOME.stat().st_uid or HOME.stat().st_mode & 0o077:
        raise RuntimeError("Unsafe state directory")
    now = dt.datetime.now(dt.timezone.utc)
    existing = {n: kubectl("get", "secret", n, "-o", "json", "--ignore-not-found")
                for n in (CLIENT, SERVER)}
    ca = load_ca(HOME / "issuer.pem", now, args.bootstrap and not any(existing.values()))
    certs = {n: reconcile(n, old, ca, now) for n, old in existing.items()}
    for n, cert in certs.items():
        print(n, "expires", expires(cert).isoformat())
    rollout(certs[SERVER])


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(str(exc) if isinstance(exc, RuntimeError) else "Renewal failed: " + type(exc).__name__)
