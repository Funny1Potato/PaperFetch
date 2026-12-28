"""Allow python -m unittest discover from the project root, including the hidden Skill."""
from pathlib import Path


def load_tests(loader, tests, pattern):
    skill = str(Path(__file__).resolve().parent / ".agents" / "skills" / "paper-fetch")
    return loader.discover(skill, pattern=pattern or "test*.py", top_level_dir=skill)
