# SPDX-License-Identifier: MIT
"""Checks of single_file.py, which CI runs (Python 3.11 or later):
python3 -m unittest discover -s ui/tools
"""

import json
import unittest

import single_file


class JsonModuleTest(unittest.TestCase):
    def test_no_text_can_end_its_script_or_change_how_it_ends(self) -> None:
        data = {"end": "</script>", "comment": "<!--<script>", "text": "Tiếng Việt"}
        code = single_file.json_module(json.dumps(data, ensure_ascii=False))
        self.assertNotIn("<", code)
        self.assertTrue(code.isascii())
        self.assertEqual(json.loads(code), data)


if __name__ == "__main__":
    unittest.main()
