"""The operational record's list of retained skill grants cannot drift from the skill files.

https://github.com/Richard-Lynch/review-sessions/issues/20 retains five template skills unchanged
and docs/operational-config.md lists each one's grants; this holds the two equal.
"""

import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
RECORD = ROOT / "docs" / "operational-config.md"
SKILLS = ROOT / ".claude" / "skills"
# Withheld from the published tree (W9 in the record); present only in the source tree.
WITHHELD = {"template-update", "template-stack", "template-module", "template-web"}
ROW = re.compile(r"^\| S[0-9]+ \| `(?P<skill>[a-z-]+)` \| (?P<grants>.+) \|$")


def recorded() -> dict[str, list[str]]:
    """Each retained skill's grants, in order, as the record's table lists them."""
    section = RECORD.read_text().split("## Retained template skills", 1)[1].split("\n## ", 1)[0]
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


def test_the_record_lists_exactly_the_retained_skills() -> None:
    present = {path.name for path in SKILLS.iterdir() if (path / "SKILL.md").is_file()}
    assert set(recorded()) == present - WITHHELD
    assert len(recorded()) == 5


def test_the_record_lists_each_retained_skill_grant_as_its_file_does() -> None:
    for skill, grants in recorded().items():
        assert grants, skill
        assert granted(skill) == grants, skill
