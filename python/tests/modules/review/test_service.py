"""The service over the packaged skills: the manifest, exact bytes and refused lookups."""

import hashlib

import pytest

from review_sessions.modules.review.adapters.skills import (
    SKILLS_ROOT,
    PackagedSkills,
    skill_pairs,
)
from review_sessions.modules.review.application.service import (
    UNKNOWN,
    ReviewService,
    media_type,
)
from review_sessions.modules.review.domain.models import UnknownSkillError
from tests.modules.review.fakes import OneSkill

SKILLS = {"review-start", "review-iterate", "review-close"}


@pytest.mark.anyio
async def test_lists_the_three_bundled_skills_with_every_file(service: ReviewService) -> None:
    catalog = await service.list_skills()
    assert {skill.name for skill in catalog.skills} == SKILLS
    for skill in catalog.skills:
        on_disk = sorted(
            path.relative_to(SKILLS_ROOT / skill.name).as_posix()
            for path in (SKILLS_ROOT / skill.name).rglob("*")
            if path.is_file()
        )
        assert [file.path for file in skill.files] == on_disk
        assert skill.description


@pytest.mark.anyio
async def test_every_file_reads_back_byte_for_byte(service: ReviewService) -> None:
    for skill in (await service.list_skills()).skills:
        for info in skill.files:
            read = await service.read_skill(skill.name, info.path)
            raw = (SKILLS_ROOT / skill.name / info.path).read_bytes()
            assert read.text.encode() == raw
            assert read.digest == info.digest == f"sha256:{hashlib.sha256(raw).hexdigest()}"
            assert read.size == len(raw)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("review-start", "../review-close/SKILL.md"),
        ("review-start", "/etc/passwd"),
        ("review-start", "references/../../review-close/SKILL.md"),
        ("review-start", "references/.."),
        ("review-start", "references\\..\\SKILL.md"),
        ("review-start", "missing.md"),
        ("..", "SKILL.md"),
        ("unknown", "SKILL.md"),
    ],
)
async def test_unknown_entries_and_traversal_fail_without_host_paths(
    service: ReviewService, name: str, path: str
) -> None:
    with pytest.raises(UnknownSkillError) as error:
        await service.read_skill(name, path)
    assert str(error.value) == UNKNOWN
    assert str(SKILLS_ROOT) not in str(error.value)


@pytest.mark.anyio
async def test_reads_only_what_the_store_lists() -> None:
    service = ReviewService(store=OneSkill())
    assert (await service.read_skill("museum-tour", "SKILL.md")).text == "Hall\n"
    with pytest.raises(UnknownSkillError):
        await service.read_skill("museum-tour", "other.md")


@pytest.mark.parametrize(
    ("path", "kind"),
    [("SKILL.md", "text/markdown"), ("a/b.json", "application/json"), ("x", "text/plain")],
)
def test_media_types(path: str, kind: str) -> None:
    assert media_type(path) == kind


@pytest.mark.anyio
async def test_store_and_native_provider_share_one_catalog(store: PackagedSkills) -> None:
    catalog = dict(skill_pairs(await store.provider.load_skills()))
    bundles = await store.bundles()
    assert set(catalog) == set(bundles)
    for name, bundle in bundles.items():
        assert dict(catalog[name].files) == bundle.contents


@pytest.mark.anyio
async def test_a_relative_path_within_the_skill_names_its_entry(service: ReviewService) -> None:
    """``references/../SKILL.md`` is SKILL.md, as the native path normalises it."""
    direct = await service.read_skill("review-start", "SKILL.md")
    linked = await service.read_skill("review-start", "references/../SKILL.md")
    assert (linked.path, linked.text) == ("SKILL.md", direct.text)
