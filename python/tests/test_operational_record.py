"""The operational record's list of retained skill grants cannot drift from the skill files.

https://github.com/Richard-Lynch/review-sessions/issues/20 records the limit of the template skills'
pre-granted commands, and docs/operational-config.md lists each skill's grants; this holds the two
equal.
"""

import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
RECORD = ROOT / "docs" / "operational-config.md"
SKILLS = ROOT / ".claude" / "skills"
ROW = re.compile(r"^\| S[0-9]+ \| `(?P<skill>[a-z-]+)` \| (?P<grants>.+) \|$")


def recorded() -> dict[str, list[str]]:
    """Each skill's grants, in order, as the record's table lists them."""
    section = RECORD.read_text().split("## Skills", 1)[1].split("\n## ", 1)[0]
    rows = (ROW.match(line) for line in section.splitlines())
    return {row["skill"]: re.findall(r"`(Bash\([^`]+\))`", row["grants"]) for row in rows if row}


def granted(skill: str) -> list[str]:
    """The ``allowed-tools`` entries of a skill's frontmatter, in order."""
    front = (SKILLS / skill / "SKILL.md").read_text().split("---", 2)[1]
    tools = front.split("allowed-tools:", 1)[1]
    items: list[str] = []
    for line in tools.splitlines()[1:]:
        if not line.startswith("  - "):
            break
        items.append(line.removeprefix("  - ").strip())
    return items


def test_the_record_lists_exactly_the_skills_present() -> None:
    present = {path.name for path in SKILLS.iterdir() if (path / "SKILL.md").is_file()}
    assert set(recorded()) == present
    assert len(recorded()) == 9


def test_the_record_lists_each_skill_grant_as_its_file_does() -> None:
    for skill, grants in recorded().items():
        assert grants, skill
        assert granted(skill) == grants, skill
