"""The Tailscale sidecar fragment that public Hook copies byte for byte."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class TestPrivateFragment(unittest.TestCase):
    def test_fragment_shape(self):
        spec = json.loads((ROOT / "mailbox/compose.private.json").read_text())
        self.assertEqual(set(spec), {"services", "volumes"})
        self.assertEqual(set(spec["services"]), {"tailscale"})
        ts = spec["services"]["tailscale"]
        self.assertEqual(set(ts), {"image", "restart", "environment", "volumes"})
        self.assertEqual(ts["image"], "TAILSCALE_IMAGE")
        self.assertEqual(ts["restart"], "unless-stopped")
        self.assertNotIn("ports", ts)            # the tailnet is the only way in
        self.assertNotIn("network_mode", ts)     # own Docker network, never a shared namespace
        self.assertNotIn("cap_add", ts)
        self.assertNotIn("devices", ts)
        env = ts["environment"]
        self.assertEqual(env["TS_USERSPACE"], "true")
        self.assertEqual(env["TS_AUTH_ONCE"], "true")
        self.assertEqual(env["TS_STATE_DIR"], "/var/lib/tailscale")
        self.assertEqual(env["TS_SERVE_CONFIG"], "/config/serve.json")
        self.assertEqual(env["TS_HOSTNAME"], "NAME")
        self.assertEqual(env["TS_EXTRA_ARGS"], "EXTRA_ARGS")
        self.assertNotIn("TS_AUTHKEY", env)
        self.assertEqual(
            env,
            {
                "TS_USERSPACE": "true",
                "TS_AUTH_ONCE": "true",
                "TS_STATE_DIR": "/var/lib/tailscale",
                "TS_SERVE_CONFIG": "/config/serve.json",
                "TS_HOSTNAME": "NAME",
                "TS_EXTRA_ARGS": "EXTRA_ARGS",
            },
        )
        self.assertIn("tailscale:/var/lib/tailscale", ts["volumes"])
        self.assertIn("./tailscale:/config:ro", ts["volumes"])
        self.assertEqual(spec["volumes"]["tailscale"]["name"], "tailscale-INSTALLATION")
        self.assertNotIn("external", spec["volumes"]["tailscale"])

    def test_serve_config(self):
        serve = json.loads((ROOT / "mailbox/serve.private.json").read_text())
        self.assertEqual(serve["TCP"], {"443": {"HTTPS": True}})
        self.assertEqual(
            serve["Web"],
            {"${TS_CERT_DOMAIN}:443": {"Handlers": {"/": {"Proxy": "http://mailbox:8790"}}}},
        )
        self.assertNotIn("AllowFunnel", serve)
        self.assertEqual(
            serve,
            {
                "TCP": {"443": {"HTTPS": True}},
                "Web": {
                    "${TS_CERT_DOMAIN}:443": {
                        "Handlers": {"/": {"Proxy": "http://mailbox:8790"}}
                    }
                },
            },
        )


if __name__ == "__main__":
    unittest.main()
