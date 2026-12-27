import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import renew as r


class Rotation(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "issuer.pem"
        self.now = dt.datetime.now(dt.timezone.utc)
        self.ca = r.load_ca(self.path, self.now, True)
        mocked = patch.object(r, "kubectl")
        self.addCleanup(mocked.stop)
        self.k = mocked.start()

    def test_renewal_window_and_stable_trust(self):
        for name, usage in [(r.CLIENT, r.Usage.CLIENT_AUTH), (r.SERVER, r.Usage.SERVER_AUTH)]:
            leaf = r.reconcile(name, None, self.ca, self.now)
            secret = self.k.call_args.kwargs["body"]
            self.assertEqual(self.k.call_args.args[0], "create")
            self.assertEqual(list(leaf.extensions.get_extension_for_class(r.x509.ExtendedKeyUsage).value), [usage])
            self.assertFalse(leaf.extensions.get_extension_for_class(r.x509.BasicConstraints).value.ca)
            self.assertNotEqual(r.base64.b64decode(secret["data"]["tls.key"]), r.key_bytes(self.ca[1]))
            secret["metadata"]["resourceVersion"] = "15"
            self.k.reset_mock()
            ca = r.load_ca(self.path, self.now, False)
            self.assertEqual(r.reconcile(name, secret, ca, self.now + 59*r.DAY), leaf)
            self.k.assert_not_called()
            replacement = r.reconcile(name, secret, ca, self.now + 61*r.DAY)
            self.assertNotEqual(replacement.serial_number, leaf.serial_number)
            replacement.verify_directly_issued_by(ca[0])
            self.assertEqual(self.k.call_args.args[0], "replace")
            self.assertEqual(self.k.call_args.kwargs["body"]["metadata"]["resourceVersion"], "15")

    def test_pairs_are_bound_to_service_and_namespace(self):
        for name, dns in r.SERVERS.items():
            leaf = r.reconcile(name, None, self.ca, self.now)
            secret = self.k.call_args.kwargs["body"]
            ns = "postgres" if name == r.DATABASE else "assistant"
            self.assertEqual(self.k.call_args.kwargs["ns"], ns)
            self.assertEqual(secret["metadata"]["namespace"], ns)
            self.assertEqual(leaf.extensions.get_extension_for_class(
                r.x509.SubjectAlternativeName).value.get_values_for_type(r.x509.DNSName), [dns])
            other = r.DATABASE if name != r.DATABASE else r.SERVER
            with self.assertRaises(RuntimeError):
                r.reconcile(other, secret, self.ca, self.now)
            self.k.return_value = {"spec": {"template": {"spec": {"volumes": [
                {"secret": {"secretName": name}}]}, "metadata": {}}}}
            r.rollout(leaf, name)
            kind = "statefulset" if name == r.DATABASE else "deployment"
            target = "assistant-app" if name == r.ORIGIN else dns.split(".")[0]
            self.assertEqual(self.k.call_args.args[:3], ("patch", kind, target))
            self.assertEqual(self.k.call_args.kwargs["ns"], ns)

    def test_database_trust_contains_only_public_ca(self):
        self.k.return_value = None
        r.publish_trust(self.ca[0], "assistant")
        obj = self.k.call_args.kwargs["body"]
        self.assertEqual(obj["data"], {"ca.crt": self.ca[0].public_bytes(r.ser.Encoding.PEM).decode()})
        self.k.return_value = obj
        r.publish_trust(self.ca[0], "assistant")
        self.assertEqual(self.k.call_args.args[0], "get")
        obj["data"]["ca.crt"] = "foreign"
        with self.assertRaises(RuntimeError):
            r.publish_trust(self.ca[0], "assistant")

    @patch.object(r.time, "sleep")
    def test_database_ready_before_clients(self, sleep):
        def state(gen, revision, count):
            return {"metadata": {"generation": 2}, "spec": {"replicas": 1},
                    "status": {"observedGeneration": gen, "readyReplicas": count,
                               "currentRevision": revision, "updateRevision": "new"}}
        self.k.side_effect = [state(1, "new", 1), state(2, "old", 1),
                              state(2, "new", 0), state(2, "new", 1)]
        with patch.object(r, "rollout") as reload:
            r.reload_services({k: None for k in r.SERVERS})
        self.assertEqual(reload.call_args_list[0].args[1], r.DATABASE)
        self.assertEqual(reload.call_count, len(r.SERVERS))
        self.assertEqual(sleep.call_count, 3)

    @patch.object(r.time, "sleep")
    def test_database_timeout_skips_client_restarts(self, sleep):
        self.k.return_value = {"metadata": {"generation": 2}, "status": {}}
        with patch.object(r, "rollout") as reload:
            with self.assertRaises(RuntimeError):
                r.reload_services({k: None for k in r.SERVERS})
            reload.assert_called_once_with(None, r.DATABASE)

    def test_no_silent_replacement(self):
        with self.assertRaises(RuntimeError):
            r.load_ca(self.path.parent / "missing", self.now, False)
        with self.assertRaises(RuntimeError):
            r.reconcile(r.CLIENT, {"metadata": {}}, self.ca, self.now)
        r.reconcile(r.CLIENT, None, self.ca, self.now)
        secret = self.k.call_args.kwargs["body"]
        with self.assertRaises(RuntimeError):
            r.reconcile(r.SERVER, secret, self.ca, self.now)
        with self.assertRaises(RuntimeError):
            r.reconcile(r.CLIENT, secret, r.certificate("other", self.now), self.now)
        self.path.chmod(0o644)
        with self.assertRaises(RuntimeError):
            r.load_ca(self.path, self.now, False)

    def test_restart_once_after_a_server_change(self):
        leaf = r.reconcile(r.SERVER, None, self.ca, self.now)
        template = {"spec":{"volumes":[{"secret":{"secretName":r.SERVER}}]}, "metadata":{}}
        self.k.return_value = {"spec":{"template":template}}
        r.rollout(leaf)
        self.assertEqual(self.k.call_args.args[0], "patch")
        template["metadata"]["annotations"] = {r.MARKER: leaf.fingerprint(r.hashes.SHA256()).hex()}
        self.k.reset_mock()
        r.rollout(leaf)
        self.assertEqual(self.k.call_count, 1)
        self.assertEqual(self.k.call_args.args[0], "get")


if __name__ == "__main__":
    unittest.main()
