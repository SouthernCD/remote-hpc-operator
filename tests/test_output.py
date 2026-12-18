"""Exercise the deployable single-file broker's output class without starting it."""
import ast
import json
from pathlib import Path
import tempfile
import unittest


class OutputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        path=Path(__file__).resolve().parents[1]/"scripts/kernel_service.py"
        tree=ast.parse(path.read_text())
        tree.body=[n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="OutputBuffer"]
        scope={"root":self.root,"json":json}
        exec(compile(tree,str(path),"exec"),scope)
        self.buffer=scope["OutputBuffer"](1024,4096,"test")
        self.item=dict(output_type="stream",name="stdout",text="hello\n")

    def test_small(self):
        self.buffer.add(self.item)
        self.assertEqual(self.buffer.finish(),([self.item],{}))
        self.assertFalse(self.buffer.path.exists())

    def test_unicode_archive(self):
        records=[self.item,dict(self.item,text="水"*500),self.item]
        for item in records:
            self.buffer.add(item)
        preview,details=self.buffer.finish()
        self.assertTrue(details["archive_complete"])
        self.assertLess(len(json.dumps(preview).encode()),1024)
        self.assertEqual([json.loads(line) for line in self.buffer.path.read_text().splitlines()],records)

    def test_disk_failure(self):
        self.buffer.path.mkdir()
        self.buffer.add(dict(self.item,text="x"*1200))
        _,details=self.buffer.finish()
        self.assertIsNone(details["archive"])
        self.assertFalse(details["archive_complete"])

    def test_archive_ceiling(self):
        for _ in range(10):
            self.buffer.add(dict(self.item,text="a"*1100))
        _,details=self.buffer.finish()
        self.assertFalse(details["archive_complete"])
        self.assertLessEqual(self.buffer.path.stat().st_size,4096)
