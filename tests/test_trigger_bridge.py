import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py_modules"))

from split_apk_installer.trigger_bridge import (
    ABS_BRAKE,
    ABS_GAS,
    ABS_RX,
    ABS_RY,
    ABS_RZ,
    ABS_X,
    ABS_Z,
    BTN_A,
    BTN_TL2,
    BTN_TR2,
    EV_ABS,
    EV_KEY,
    EV_SYN,
    SYN_REPORT,
    TriggerTranslator,
)


class TestTriggerTranslator(unittest.TestCase):
    def test_trigger_analog_and_digital_synthesis_with_hysteresis(self) -> None:
        tr = TriggerTranslator()

        # Below press threshold -> only analog BRAKE, no digital BTN_TL2
        self.assertEqual(tr.translate(EV_ABS, ABS_Z, 40), [(EV_ABS, ABS_BRAKE, 40)])
        self.assertFalse(tr.l2_down)

        # Crosses press threshold -> analog BRAKE + digital BTN_TL2 down
        self.assertEqual(
            tr.translate(EV_ABS, ABS_Z, 255),
            [(EV_ABS, ABS_BRAKE, 255), (EV_KEY, BTN_TL2, 1)],
        )
        self.assertTrue(tr.l2_down)

        # Stays held in hysteresis band (32..63) -> no bounce
        self.assertEqual(tr.translate(EV_ABS, ABS_Z, 50), [(EV_ABS, ABS_BRAKE, 50)])
        self.assertTrue(tr.l2_down)

        # Drops below release threshold -> analog BRAKE + digital BTN_TL2 up
        self.assertEqual(
            tr.translate(EV_ABS, ABS_Z, 0),
            [(EV_ABS, ABS_BRAKE, 0), (EV_KEY, BTN_TL2, 0)],
        )
        self.assertFalse(tr.l2_down)

        # Right trigger -> GAS + BTN_TR2
        self.assertEqual(
            tr.translate(EV_ABS, ABS_RZ, 255),
            [(EV_ABS, ABS_GAS, 255), (EV_KEY, BTN_TR2, 1)],
        )
        self.assertEqual(
            tr.translate(EV_ABS, ABS_RZ, 0),
            [(EV_ABS, ABS_GAS, 0), (EV_KEY, BTN_TR2, 0)],
        )

    def test_sticks_and_buttons_remapped_for_generic_kl(self) -> None:
        tr = TriggerTranslator()
        self.assertEqual(tr.translate(EV_ABS, ABS_X, 1234), [(EV_ABS, ABS_X, 1234)])
        self.assertEqual(tr.translate(EV_ABS, ABS_RX, -5000), [(EV_ABS, ABS_Z, -5000)])
        self.assertEqual(tr.translate(EV_ABS, ABS_RY, 9000), [(EV_ABS, ABS_RZ, 9000)])
        self.assertEqual(tr.translate(EV_KEY, BTN_A, 1), [(EV_KEY, BTN_A, 1)])
        self.assertEqual(tr.translate(EV_SYN, SYN_REPORT, 0), [(EV_SYN, SYN_REPORT, 0)])


if __name__ == "__main__":
    unittest.main()
