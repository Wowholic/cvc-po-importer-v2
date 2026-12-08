import unittest

from sheet import SheetError, pick_tab

NAME = "PO/SO/INV TRACKING 2026"
TABS = ["INVENTORY", "PO/SO/INV TRACKING 2025", "PO/SO/INV TRACKING 2026", "Sheet9"]


class TrackingTabTest(unittest.TestCase):
    def test_this_years_tab_is_used(self):
        self.assertEqual(pick_tab(TABS, NAME, 2026), ("PO/SO/INV TRACKING 2026", ""))
        self.assertEqual(pick_tab(TABS, NAME, 2025), ("PO/SO/INV TRACKING 2025", ""))

    def test_a_new_years_tab_is_found_without_changing_the_setting(self):
        tabs = TABS + ["PO/SO/INV TRACKING 2027"]
        self.assertEqual(pick_tab(tabs, NAME, 2027), ("PO/SO/INV TRACKING 2027", ""))

    def test_until_the_new_tab_exists_the_last_one_is_used_with_a_note(self):
        tab, note = pick_tab(TABS, NAME, 2027)
        self.assertEqual(tab, "PO/SO/INV TRACKING 2026")
        self.assertIn("no PO/SO/INV TRACKING 2027 tab yet", note)

    def test_a_later_years_tab_is_never_used(self):
        with self.assertRaises(SheetError):
            pick_tab(["PO/SO/INV TRACKING 2026"], NAME, 2025)

    def test_a_name_without_a_year_is_used_as_it_is(self):
        self.assertEqual(pick_tab(["POs"], "POs", 2027), ("POs", ""))


if __name__ == "__main__":
    unittest.main()
