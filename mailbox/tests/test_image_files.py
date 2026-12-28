"""The image ships every runtime module: the Dockerfile's COPY names each mailbox/*.py,
except the few named in NOT_SHIPPED.

The other tests import the Pond from the source folder, so a module left out of COPY passes
them all and breaks only the image (the 1.19.0 release dry run: the container stopped at
start with an ImportError). This test reads the same COPY list that
scripts/check-image-files.py checks the built image against.
"""
import importlib.util
import unittest
from pathlib import Path

MAILBOX = Path(__file__).resolve().parent.parent
ROOT = MAILBOX.parent

# Top-level mailbox/*.py files that must not reach the image. None today: every module
# there is runtime code. A file added here is one the Pond never imports in production.
NOT_SHIPPED: frozenset[str] = frozenset()


def _copied() -> set[str]:
    spec = importlib.util.spec_from_file_location("check_image_files", ROOT / "scripts" / "check-image-files.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.copied_files((MAILBOX / "Dockerfile").read_text())


class ImageFilesTests(unittest.TestCase):
    def setUp(self):
        self.copied = _copied()
        self.modules = {path.name for path in MAILBOX.glob("*.py")}

    def test_every_module_is_copied_into_the_image(self):
        missing = sorted(self.modules - self.copied - NOT_SHIPPED)
        self.assertEqual(missing, [], "add these to the COPY list in mailbox/Dockerfile, "
                                      "or to NOT_SHIPPED if they must not ship")

    def test_the_copy_list_names_only_files_that_exist(self):
        self.assertEqual(sorted(name for name in self.copied if not (MAILBOX / name).is_file()), [])

    def test_no_file_that_must_not_ship_is_copied(self):
        self.assertEqual(sorted(self.copied & NOT_SHIPPED), [])


if __name__ == "__main__":
    unittest.main()
