# IT Assistant infrastructure

Flux reconciles [the cluster](clusters/bigserver) from main. The workspace calls the provider API at `https://thesis-api.assistant.svc.cluster.local` on port 443. The API requires a trusted client certificate and service authentication. Its only provider routes use credentials and a target supplied for the current user. The deployment reads just the two service authentication keys from `thesis-api-env`.

## Mutual TLS

The [API deployment](clusters/bigserver/assistant/api-deployment.yaml) runs Uvicorn on 8443 with mandatory client verification. A [NetworkPolicy](clusters/bigserver/assistant/api-policy.yaml) limits incoming connections to workspace pods in the same namespace. The workload probes check the socket. Verify the actual TLS handshake and /healthz from the workspace before closing a release. The other services are outside this certificate pair.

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

The issuer key lives in a root-only file under `/var/lib/thesis-api-tls` on the host. Keep a protected backup. Only the leaf keys and CA certificate enter Kubernetes. Each pod mounts its own Secret read-only as a volume, so that updates propagate. The server certificate is valid only for the API service DNS name. The workspace certificate is for client authentication only.

The daily timer replaces 90-day leaf certificates when 30 days remain. The API rolls when the served certificate fingerprint changes. The workspace opens fresh sessions with its mounted keypair. Check `systemctl status thesis-api-tls.timer` and `sudo journalctl -u thesis-api-tls.service`. An unknown issuer or unmanaged Secret stops the job. The root has a ten-year lifetime. Plan a coordinated trust rollover well before the final 120 days. Never bypass verification or add a plaintext listener to recover.

Run `python3 -B -m unittest discover -s ops/api-tls` to exercise issuance and renewal with throwaway keys and a mocked cluster. Render with `kubectl kustomize clusters/bigserver` before applying changes. A rollback must retain TLS and personal-only routing across both images and the service manifests.
