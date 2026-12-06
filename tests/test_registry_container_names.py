"""A container's name is a hostname the front door dials: over 63 characters
it cannot be resolved, so the registry refuses such a recipe, and no recipe
in the repo may have one."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from daemon.services import registry_service as rs

REGISTRY = Path(__file__).resolve().parent.parent / "registry" / "recipes"


def recipe(root: Path, slug: str, container_name: str | None = None) -> None:
    d = root / slug
    d.mkdir()
    (d / "recipe.yaml").write_text(f'name: "x"\nslug: {slug}\nversion: "1"\ndescription: "x"\nauthor: "x"\ncategory: llm\n')
    svc = f"    container_name: {container_name}\n" if container_name else ""
    (d / "docker-compose.yml").write_text(f"services:\n  app:\n    image: busybox\n{svc}")


class ContainerNameTests(unittest.TestCase):
    def test_long_slug_is_refused_at_load(self):
        ok, long = "a" * 50, "b" * 51
        with tempfile.TemporaryDirectory() as t, mock.patch.object(rs.settings, "registry_path", Path(t)):
            recipe(Path(t), ok)
            recipe(Path(t), long)
            recipe(Path(t), "c" * 60, container_name="spark-ai-hub-short")   # its own short name is fine
            loaded = rs.load_recipes()
        self.assertIn(ok, loaded)
        self.assertNotIn(long, loaded)
        self.assertIn("c" * 60, loaded)

    def test_every_recipe_in_the_repo_fits(self):
        too_long = [(d.name, n) for d in sorted(REGISTRY.iterdir()) if (d / "recipe.yaml").is_file()
                    for n in rs.container_names(d, d.name) if len(n) > rs.MAX_CONTAINER_NAME]
        self.assertEqual(too_long, [])


if __name__ == "__main__":
    unittest.main()
