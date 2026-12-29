# IT Assistant infrastructure

[Start all six services locally and repeat the model tests](local/README.md)

Flux reconciles [the cluster](clusters/bigserver) from main. The workspace calls the provider API at `https://thesis-api.assistant.svc.cluster.local` on port 443. The API requires a trusted client certificate and service authentication. Its only provider routes use credentials and a target supplied for the current user. The deployment reads just the two service authentication keys from `thesis-api-env`.

## Mutual TLS

The [API deployment](clusters/bigserver/assistant/api-deployment.yaml) runs Uvicorn on 8443 with mandatory client verification. A [NetworkPolicy](clusters/bigserver/assistant/api-policy.yaml) limits incoming connections to workspace pods in the same namespace. The workload probes check the socket. Verify the actual TLS handshake and /healthz from the workspace before closing a release. History, BERT, mapper and LLM use the same policy with distinct server keypairs. Each private service accepts only HTTPS on 443 and targets 8443 in its own pod. The workspace presents the client certificate in addition to the service credentials.

Before the first rollout install [the issuer](ops/api-tls/renew.py) on the single k3s host. It requires the system Python cryptography library, systemd and k3s. The parent workspace installer handles the steps below over the verified SSH profile. For a fresh console install run from this repository.

```sh
sudo install -d -m 0755 /usr/local/lib/thesis
sudo install -m 0644 ops/api-tls/renew.py /usr/local/lib/thesis/
sudo install -m 0644 ops/api-tls/thesis-api-tls.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo /usr/bin/python3 -I -B /usr/local/lib/thesis/renew.py --bootstrap
sudo systemctl start thesis-api-tls.service
sudo systemctl enable --now thesis-api-tls.timer
```

The issuer key lives in a root-only file under `/var/lib/thesis-api-tls` on the host. Keep a protected backup. Only the leaf keys and CA certificate enter Kubernetes. Each pod mounts its own Secret read-only as a volume, so that updates propagate. Each server certificate is valid for one service DNS name. The workspace certificate is for client authentication only.

The daily timer replaces 90-day leaf certificates when 30 days remain. The servers roll when the certificate fingerprint changes or is first recorded. PostgreSQL copies its mounted key to a memory volume on startup, preserving data directory ownership. Allow a short database interruption when its certificate rotates. The workspace opens fresh sessions with its mounted keypair. Check `systemctl status thesis-api-tls.timer` and `sudo journalctl -u thesis-api-tls.service`. An unknown issuer or unmanaged Secret stops the job. The root has a ten-year lifetime. Plan a coordinated trust rollover well before the final 120 days. Never bypass verification or add a plaintext listener to recover.

Run `python3 -B -m unittest discover -s ops/api-tls` to exercise issuance and renewal with throwaway keys and a mocked cluster. Render with `kubectl kustomize clusters/bigserver` before applying changes. A rollback must retain TLS and personal-only routing across both images and the service manifests.

## PostgreSQL and recovery

Before applying [the database policy](clusters/bigserver/postgres/network-auth.yaml), make and test a database backup. Prepare the existing schema, including the chat owner column and activity index, with a migration role. Provision each service with its own non-admin login and SCRAM password. Keep those credentials in the corresponding Secret in the assistant namespace. Require different passwords across services. The authenticated workspace has a separate account database.

| Secret | Access in the application database |
| --- | --- |
| thesis-history-db | Select, insert, update and delete on chats and messages |
| thesis-bert-db | Select and insert on bert_training |
| thesis-mapper-db | Select and insert on mapper_training |

Each Secret has DB_USER and DB_PASSWORD. Grant schema usage and sequence usage only as needed. Run schema changes separately before updating the clients. The issuer publishes only the public root to the internal-ca ConfigMaps. Database clients use verify-full with the full cluster DNS name. PostgreSQL accepts network connections only with TLS 1.2 or newer and SCRAM authentication. Pod-local socket access is reserved for administration and backup. Restrict permission to exec in the database pod accordingly.

On a single-server SQLite installation, take a consistent snapshot with its matching server token, configuration, issuer and current encryption keys before maintenance. Store encrypted copies off the server. Follow the [K3s version-specific enablement sequence](https://docs.k3s.io/cli/secrets-encrypt#enabling-secrets-encryption) only once. The existing installation has secrets-encryption enabled persistently. Verify enabled status, finished re-encryption and matching hashes after restart. Check the latest live Secret versions in the datastore by counting encrypted records without logging contents. Old snapshots and historical rows can retain plaintext. Treat them as sensitive. See the [backup and restore guide](https://docs.k3s.io/datastore/backup-restore).

Verify every workload after maintenance, including the provider feeds and TLS rejection tests. Check the backup monitor on the operator Mac, authenticate the newest encrypted archive and rehearse a restore in an isolated PostgreSQL 16 container. Keep the matching recovery keys separately. Role passwords, persistent model caches and the cluster state require separate recovery material.

## Tunnel origin

The externally managed route still names the former workspace hostname. Only inside the connector pod, a host alias maps that name to loopback. A pinned HAProxy sidecar listens exclusively on 127.0.0.1 port 80. It verifies the issuer and exact DNS name of [assistant-origin](clusters/bigserver/assistant/app-service.yaml) on 443 before forwarding the byte stream. The workspace serves HTTPS on 8501. No HTTP Service or public backend ingress is needed. The public network rule and application sign-in remain separate requirements.

The connector starts only after the sidecar fetches the health response through verified TLS. If this fails, inspect the host alias, internal-ca ConfigMap, Service endpoints and the certificate for assistant-origin.assistant.svc.cluster.local. Never turn off certificate verification. Roll the connector when changing the trust bundle or proxy configuration. The regular leaf timer restarts the origin when its certificate changes. During combined rotations PostgreSQL must finish its rollout before application restarts. On failure check database readiness and retry the timer service.
