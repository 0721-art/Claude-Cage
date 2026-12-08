import unittest
from pathlib import Path

source = Path(__file__).with_name("native-ime.py").read_text()
header, separator, _ = source.partition("import gi")
if not separator:
    raise RuntimeError("native-ime.py no longer has an import boundary for the probe predicate")
namespace = {"__name__": "native_ime_under_test"}
exec(header, namespace)
needs_focus_probe = namespace["needs_focus_probe"]


class FocusProbeTests(unittest.TestCase):
    def test_text_commit_does_not_wait_for_the_caret_probe(self):
        for mode in ("commit", "update", "cancel"):
            self.assertFalse(needs_focus_probe(mode, True))
            self.assertFalse(needs_focus_probe(mode, False, purpose=8, phone=True))

    def test_begin_reuses_a_field_that_already_answered(self):
        self.assertFalse(needs_focus_probe("begin", True))
        self.assertTrue(needs_focus_probe("begin", False))

    def test_status_still_probes_and_passwords_do_not(self):
        self.assertTrue(needs_focus_probe("status", True))
        self.assertFalse(needs_focus_probe("status", True, purpose=8))
        self.assertFalse(needs_focus_probe("status", False, purpose=9))

    def test_phone_text_still_probes(self):
        self.assertTrue(needs_focus_probe("phone-text", True, phone=True))
        self.assertTrue(needs_focus_probe("phone-char", False, purpose=8, phone=True))
        self.assertFalse(needs_focus_probe("phone-text", True, phone=False))


if __name__ == "__main__":
    unittest.main()
