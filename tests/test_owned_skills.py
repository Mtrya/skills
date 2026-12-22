import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from runtime_skills import owned_skills, remove_agent_mirrors


class OwnedSkillsTests(unittest.TestCase):
    def test_missing_records_are_not_owned(self):
        entries = [{"name": "lark-doc", "source": "larksuite/cli", "path": None, "status": "missing"},
                   {"name": "lark-im", "source": "larksuite/cli", "path": "/x/lark-im", "status": "tracked"}]
        self.assertEqual(owned_skills("lark", entries), {"lark-im"})

    def test_pathless_entry_does_not_crash_hf_probe(self):
        entries = [{"name": "unrelated", "source": "stablyai/orca", "path": None, "status": "untracked"}]
        self.assertEqual(owned_skills("hf", entries), set())

    def test_source_match_is_case_insensitive(self):
        entries = [{"name": "inspire", "source": "RealZillionX/InspireSkill", "path": "/x/inspire", "status": "tracked"}]
        self.assertEqual(owned_skills("inspire", entries), {"inspire"})

    def test_untracked_entries_are_not_owned(self):
        entries = [{"name": "inspire", "source": None, "path": "/x/inspire", "status": "untracked"}]
        self.assertEqual(owned_skills("inspire", entries), set())

    def test_hf_manifest_fallback_claims_marketplace_copies(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / ".hf-skill-manifest.json").touch()
            entries = [{"name": "hf-cli", "source": "someone-else/repo", "path": temp, "status": "tracked"}]
            self.assertEqual(owned_skills("hf", entries), {"hf-cli"})

    def test_colab_claims_its_selected_untracked_skill(self):
        entries = [{"name": "colab-operator", "source": None, "path": "/x/colab-operator", "status": "untracked"}]
        self.assertEqual(owned_skills("colab", entries, {"colab-operator"}), {"colab-operator"})

    def test_colab_does_not_claim_unselected_untracked_skills(self):
        entries = [{"name": "mineru", "source": None, "path": "/x/mineru", "status": "untracked"}]
        self.assertEqual(owned_skills("colab", entries, {"colab-operator"}), set())


class AgentMirrorTests(unittest.TestCase):
    def test_removes_mirror_links_and_preserves_unrelated_skills(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            store = home / ".agents/skills"
            (store / "hyperframes").mkdir(parents=True)
            (store / "media-use").mkdir(parents=True)
            cursor = home / ".cursor/skills"
            cursor.mkdir(parents=True)
            (cursor / "unrelated-skill").mkdir()
            (cursor / "hyperframes").symlink_to(os.path.relpath(store / "hyperframes", cursor))
            (cursor / "custom-link").symlink_to(os.path.relpath(store / "hyperframes", cursor))
            nested = home / ".gemini/antigravity-cli/skills"
            nested.mkdir(parents=True)
            (nested / "media-use").symlink_to(os.path.relpath(store / "media-use", nested))
            (nested / "retired-skill").symlink_to(os.path.relpath(store / "retired-skill", nested))
            claude = home / ".claude/skills"
            (claude / "media-use").mkdir(parents=True)
            opencode = home / ".config/opencode/skills"
            opencode.mkdir(parents=True)
            (opencode / "media-use").symlink_to(os.path.relpath(claude / "media-use", opencode))
            remove_agent_mirrors({"hyperframes", "media-use", "retired-skill"}, home)
            self.assertTrue((cursor / "unrelated-skill").is_dir())
            self.assertTrue((cursor / "custom-link").is_symlink())
            self.assertTrue((claude / "media-use").is_dir())
            self.assertFalse(os.path.lexists(cursor / "hyperframes"))
            self.assertFalse(os.path.lexists(nested / "media-use"))
            self.assertFalse(os.path.lexists(nested / "retired-skill"))
            self.assertFalse(os.path.lexists(opencode / "media-use"))

    def test_keeps_links_pointing_outside_the_shared_stores(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            (home / ".agents/skills/hyperframes").mkdir(parents=True)
            external = home / "external/hyperframes"
            external.mkdir(parents=True)
            root = home / ".cursor/skills"
            root.mkdir(parents=True)
            (root / "hyperframes").symlink_to(external)
            remove_agent_mirrors({"hyperframes"}, home)
            self.assertTrue((root / "hyperframes").is_symlink())


if __name__ == "__main__":
    unittest.main()
