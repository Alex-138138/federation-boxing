"""Dependency-free unit checks of the actual CMS block validator."""
import ast
import re
import unittest
from pathlib import Path


class HTTPException(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code
        self.detail = detail


source = Path(__file__).resolve().parents[1] / "backend/app/api/routes/cms.py"
tree = ast.parse(source.read_text(encoding="utf-8"))
validator = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "validate_blocks")
namespace = {"re": re, "HTTPException": HTTPException}
exec(compile(ast.Module(body=[validator], type_ignores=[]), str(source), "exec"), namespace)
validate = namespace["validate_blocks"]


class CMSValidationTests(unittest.TestCase):
    def test_valid(self):
        validate([])
        validate([{"type": "card", "visible": True, "content": {"title": "Бокс"}, "style": {}}])
        validate([{"type": "gallery", "content": {"images": ["/photo.jpg", {"url": "/photo2.jpg", "alt": "Фото"}]}}])

    def test_invalid(self):
        cases = [
            {}, {"type": "<script>"}, {"type": "card", "visible": "false"},
            {"type": "card", "style": []}, {"type": "card", "content": []},
            {"type": "card", "content": {"title": 123}},
            {"type": "gallery", "content": {"images": "url"}},
            {"type": "gallery", "content": {"images": ["/x"] * 41}},
            {"type": "gallery", "content": {"images": [{"url": 1}]}},
        ]
        for block in cases:
            with self.subTest(block=block):
                with self.assertRaises(HTTPException) as error:
                    validate([block])
                self.assertEqual(error.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main(verbosity=2)
