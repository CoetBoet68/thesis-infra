"""Create local-only service settings and an independent two-day certificate chain."""
import datetime
import os
from pathlib import Path
import secrets

from argon2 import PasswordHasher
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

os.umask(0o077)
root = Path("/data")
now = datetime.datetime.now(datetime.timezone.utc)
hosts = [f"thesis-{n}.assistant.svc.cluster.local" for n in ("bert", "mapper", "llm", "history", "api")]


def certificate(name, signer=None, usage=None):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    builder = (x509.CertificateBuilder().subject_name(subject)
               .issuer_name(signer[0].subject if signer else subject)
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now-datetime.timedelta(minutes=5))
               .not_valid_after(now+datetime.timedelta(days=2))
               .add_extension(x509.BasicConstraints(ca=not signer, path_length=None), True))
    if usage:
        builder = builder.add_extension(x509.ExtendedKeyUsage([usage]), False)
    if usage == ExtendedKeyUsageOID.SERVER_AUTH:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(h) for h in hosts]), False)
    return builder.sign(signer[1] if signer else key, hashes.SHA256()), key


ca = certificate("Review CA")
for service, usage in (("client", ExtendedKeyUsageOID.CLIENT_AUTH), ("server", ExtendedKeyUsageOID.SERVER_AUTH)):
    cert, key = certificate(service, ca, usage)
    folder = root/service
    folder.mkdir(exist_ok=True)
    (folder/"ca.crt").write_bytes(ca[0].public_bytes(serialization.Encoding.PEM))
    (folder/"tls.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder/"tls.key").write_bytes(key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))

if not (root/"configured").exists():
    def secret():
        return secrets.token_urlsafe(32)

    def write(name, **settings):
        (root/(name+".env")).write_text("".join(f"{key}={value}\n" for key,value in settings.items()))

    password, db, history, api, bert, mapper, llm = (secret() for _ in range(7))
    (root/"password").write_text(password+"\n")
    write("postgres", POSTGRES_PASSWORD=db, POSTGRES_DB="review")
    write("db", DB_USER="postgres", DB_PASSWORD=db, DB_HOST="db", DB_NAME="review")
    write("history", BASIC_AUTH_USER="review", BASIC_AUTH_PASSWORD=history)
    write("api", API_BASIC_USER="review", API_BASIC_PASS=api)
    for service, token in (("bert",bert), ("mappers",mapper), ("llm",llm)):
        write(service, API_KEY=token)
    write("fe", AUTH_DATABASE_URL=f"postgresql://postgres:{db}@db/review",
          AUTH_OWNER_EMAIL="reviewer@example.org", AUTH_OWNER_NAME="Reviewer",
          AUTH_OWNER_PASSWORD_HASH=PasswordHasher().hash(password), CONNECTIONS_KEY=secret(),
          API_BASIC_USER="review", API_BASIC_PASSWORD=api,
          HISTORY_BASIC_USER="review", HISTORY_BASIC_PASSWORD=history,
          BERT_API_TOKEN=bert, MAPPER_API_TOKEN=mapper, LLM_API_TOKEN=llm)
    (root/"configured").touch()
