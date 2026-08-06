"""Tests for Neewer BLE model and protocol constants."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest


CONST_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "neewer_ble"
    / "const.py"
)
SPEC = importlib.util.spec_from_file_location("neewer_ble_const", CONST_PATH)
assert SPEC is not None and SPEC.loader is not None
CONST = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CONST)


class ModelDetectionTests(unittest.TestCase):
    """Test advertised-name model detection."""

    def test_gl1_pro_uses_standard_cct_only_protocol(self) -> None:
        """GL1 Pro should use separate standard brightness/CCT commands."""
        model = CONST.detect_model_info("NEEWER-GL1 PRO")

        self.assertIsNotNone(model)
        self.assertEqual("GL1 Pro", model["name"])
        self.assertTrue(model["cct_only"])
        self.assertEqual(0, model["light_type"])
        self.assertEqual((2900, 7000), model["cct_range"])

    def test_gl1c_is_not_misidentified_as_gl1(self) -> None:
        """The RGB GL1C should retain its distinct Infinity profile."""
        model = CONST.detect_model_info("NEEWER-GL1C")

        self.assertIsNotNone(model)
        self.assertEqual("GL1C", model["name"])
        self.assertTrue(model["rgb"])
        self.assertEqual(1, model["light_type"])

    def test_numeric_gl1_alias_is_supported(self) -> None:
        """The existing numeric GL1 advertisement should remain supported."""
        model = CONST.detect_model_info("NW-20220001&00000000")

        self.assertIsNotNone(model)
        self.assertEqual("GL1", model["name"])
        self.assertTrue(model["cct_only"])


class ProtocolTemperatureTests(unittest.TestCase):
    """Test conversion to Neewer protocol temperature values."""

    def test_gl1_pro_temperature_endpoints(self) -> None:
        """GL1 Pro's full 2900-7000 K range should be representable."""
        self.assertEqual(29, CONST.kelvin_to_protocol_temp(2900))
        self.assertEqual(70, CONST.kelvin_to_protocol_temp(7000))

    def test_standard_temperature_endpoints(self) -> None:
        """Existing 3200-5600 K models should retain their protocol values."""
        self.assertEqual(32, CONST.kelvin_to_protocol_temp(3200))
        self.assertEqual(56, CONST.kelvin_to_protocol_temp(5600))


if __name__ == "__main__":
    unittest.main()
