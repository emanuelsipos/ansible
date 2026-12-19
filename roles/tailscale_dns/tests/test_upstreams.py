import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "filter_plugins"))
from upstreams import tailscale_dns_upstreams


class UpstreamTests(unittest.TestCase):
    def test_canonical_addresses_and_duplicates(self):
        self.assertEqual(
            tailscale_dns_upstreams(
                ["192.0.2.54", "2001:DB8::54", "2001:db8:0:0:0:0:0:54", "192.0.2.54"], []
            ),
            ["192.0.2.54", "2001:db8::54"],
        )

    def test_scope_case_is_preserved_and_part_of_identity(self):
        self.assertEqual(
            tailscale_dns_upstreams(
                ["fe80:0:0:0:0:0:0:53%enP0", "fe80::53%enP0", "fe80::53%enp0"], []
            ),
            ["fe80::53%enP0", "fe80::53%enp0"],
        )

    def test_malformed_addresses_and_scopes_are_rejected(self):
        self.assertEqual(
            tailscale_dns_upstreams(
                ["1:2:3", "2001:db8::1::2", "256.0.0.1", "192.0.2.54%eth0", "fe80::53%",
                 "fe80::53%eth 0", "fe80::53%eth0%other", "fe80::53%/eth0", "resolver.test", None], []
            ),
            [],
        )

    def test_loopback_unspecified_and_multicast_are_rejected(self):
        self.assertEqual(
            tailscale_dns_upstreams(
                ["127.0.0.53", "127.2.3.4", "::1", "0:0:0:0:0:0:0:1", "::1%enP0",
                 "::ffff:127.0.0.53", "::ffff:7f00:1", "0.0.0.0", "::", "0:0:0:0:0:0:0:0",
                 "::ffff:0.0.0.0", "224.0.0.53", "ff02::53", "ff02::53%enP0", "::ffff:224.0.0.53"], []
            ),
            [],
        )

    def test_canonical_tailscale_equivalents_are_excluded(self):
        self.assertEqual(
            tailscale_dns_upstreams(
                ["100.100.100.100", "::ffff:100.100.100.100", "::ffff:6464:6464",
                 "FD7A:115C:A1E0:0:0:0:0:53", "fd7a:115c:a1e0::53%enP0", "192.0.2.54"],
                ["100.100.100.100", "fd7a:115c:a1e0::53"],
            ),
            ["192.0.2.54"],
        )

    def test_custom_exclusions_use_canonical_identity(self):
        self.assertEqual(
            tailscale_dns_upstreams(
                ["192.0.2.53", "::ffff:c000:235", "2001:DB8::53%enP0", "2001:db8::54"],
                ["::ffff:192.0.2.53", "2001:db8:0:0:0:0:0:53", "not-an-address"],
            ),
            ["2001:db8::54"],
        )


if __name__ == "__main__":
    unittest.main()
