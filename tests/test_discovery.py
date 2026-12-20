import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from parse import load

protocol = load("protocol")


class T(unittest.TestCase):
    def test_scales_with_and_without_name(self):
        for name, addr in (("MAVO LUMICURVE", "AA:BB:CC:DD:EE:FF"), (None, "CF:EA:07:16:71:7F"), (None, "cf:ea:07:16:61:4c"), ("", "CF:EA:07:16:00:01")):
            self.assertTrue(protocol.is_scale(name, addr), (name, addr))

    def test_other_devices(self):  # a cheap fff0 module or any other device must not be offered
        for name, addr in (("HM-10", "CF:EA:07:17:71:7F"), (None, "11:22:33:44:55:66"), ("Xiaomi Scale", "C8:47:8C:00:00:01")):
            self.assertFalse(protocol.is_scale(name, addr), (name, addr))


if __name__ == "__main__":
    unittest.main()
