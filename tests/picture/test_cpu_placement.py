import unittest
from unittest.mock import patch
from types import SimpleNamespace

from jasna_picture.cpu_placement import _preferred_mask, place_jasna_child


def cache(mib, mask, level=3):
    data = SimpleNamespace(size=mib << 20, level=level)
    return SimpleNamespace(relationship=2, mask=mask, info=SimpleNamespace(cache=data))


class CpuPlacementTests(unittest.TestCase):
    def test_cache_not_core_number_determines_the_preferred_group(self):
        for large, small in ((0xffff, 0xffff0000), (0xffff0000, 0xffff)):
            with self.subTest(large=large):
                processors = [cache(96, large), cache(32, small), cache(1, 3, level=2)]
                self.assertEqual(large, _preferred_mask(processors, 0xffffffff))
                self.assertFalse(_preferred_mask(processors, small))
                self.assertFalse(_preferred_mask(processors, 0x7fffffff))

    def test_unmeasured_configurations_keep_the_original_placement(self):
        for processors in (
            [], [cache(96, 0xffff)], [cache(32, 0xffff), cache(32, 0xffff0000)],
            [cache(96, 0xffff), cache(32, 0xffff)], [cache(96, 0xff), cache(32, 0xffffff00)],
        ):
            self.assertFalse(_preferred_mask(processors, 0xffffffff))

    def test_missing_windows_child_handle_or_other_cpu_is_safe(self):
        self.assertFalse(place_jasna_child(SimpleNamespace()))
        with patch("jasna_picture.cpu_placement.os.cpu_count", return_value=16):
            self.assertFalse(place_jasna_child(SimpleNamespace(_handle=None)))
