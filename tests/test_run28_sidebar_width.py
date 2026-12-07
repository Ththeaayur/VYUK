"""Run #28 regression: the wide-tier sidebar must fit its content.

Root cause (2026-12-08, real PC, run #27): at a 1536 window the
sidebar rendered 170 wide and clipped its own bottom cards —
"Off - click to enable" and "Private by design" cut off
mid-word. The tier table gave the wide tier (1152-1599) a 170
sidebar while the standard tier (962-1151) had 200 and
ultrawide (1600+) had 220, and the layout already reserves a
220 slot (the stack starts at x=220). 170 was the odd one out
and left a 50 px dead gap. Fix: wide tier sidebar 170 -> 220,
so the sidebar fills its slot and the pills fit.
"""
import unittest

from gui.breakpoints import hud_sidebar_for, tier_for


class TestRun28SidebarWidth(unittest.TestCase):
    def test_wide_tier_sidebar_fits_pills(self):
        # The owner's 1536 window: the sidebar takes its full
        # 220 now that the window affords it.
        self.assertEqual(hud_sidebar_for(1536), 220)

    def test_reference_width_budget_unchanged(self):
        # At the tier's reference width the §5 budget still sums
        # exactly (170 + 698 + 400 + 12 = 1280), so the sidebar
        # stays 170 there — the 220 only applies where there is
        # slack for it.
        self.assertEqual(hud_sidebar_for(1280), 170)

    def test_other_tiers_unchanged(self):
        self.assertEqual(hud_sidebar_for(1700), 220)
        self.assertEqual(hud_sidebar_for(1000), 200)
        self.assertEqual(hud_sidebar_for(800), 64)

    def test_tier_names_unchanged(self):
        self.assertEqual(tier_for(1536), "wide")
        self.assertEqual(tier_for(1700), "ultrawide")
        self.assertEqual(tier_for(1000), "standard")


if __name__ == "__main__":
    unittest.main()
