"""El manifiesto, la skill y el README no deben divergir."""
import json
import re
import unittest
from pathlib import Path

from tests import helpers

ROOT = helpers.SCRIPTS.parent.parent.parent
SKILL = ROOT / "skills/guardian-binaural/SKILL.md"


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
        self.skill = SKILL.read_text()

    def test_manifest_has_required_fields_and_semver(self):
        for key in ("name", "version", "description", "repository"):
            self.assertTrue(self.plugin.get(key), key)
        self.assertRegex(self.plugin["version"], r"^\d+\.\d+\.\d+$")

    def test_manifest_name_matches_skill_name_and_folder(self):
        front = re.match(r"---\nname: (.+)\ndescription: (.+)\n---", self.skill)
        self.assertIsNotNone(front, "SKILL.md debe abrir con frontmatter name/description")
        self.assertEqual(front.group(1), self.plugin["name"])
        self.assertEqual(SKILL.parent.name, self.plugin["name"])

    def test_skill_description_mentions_the_main_capabilities(self):
        desc = re.search(r"^description: (.+)$", self.skill, re.M).group(1).lower()
        for word in ("invariantes", "flujos", "causa raíz", "super", "contenedor"):
            self.assertIn(word, desc)

    def test_readme_documents_every_cli_command_and_every_script(self):
        readme = (ROOT / "README.md").read_text()
        for cmd in ("report", "run", "sync", "hooks", "consistency", "clean"):
            self.assertIn(f"$G {cmd}" if cmd != "report" else "$G report", readme)
        for script in (helpers.SCRIPTS).glob("*.py"):
            self.assertIn(script.name, readme, f"{script.name} no está en la estructura del README")


if __name__ == "__main__":
    unittest.main()
