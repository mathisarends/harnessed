"""Run with: uv run python -m examples.applications.08_skills"""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import override

from harnessed import Agent, Context, Plugin, Skill, SkillSource, tool
from harnessed.plugins import Skills, ToolOutputPreview
from harnessed.skills import SkillCatalog
from harnessed.testing import ScriptedModel, call


class Hue(Plugin):
    """Ship the procedure for scenes together with the tool it uses."""

    @override
    def skills(self) -> list[SkillSource]:
        return [
            Skill(
                name="hue-scenes",
                description="Set the lights to a scene.",
                instructions="Dim every light before changing its color.",
            )
        ]

    @tool(description="Set the brightness of a light.")
    async def set_light(self, name: str, brightness: int) -> str:
        return f"{name}: {brightness}%"


async def main() -> None:
    with TemporaryDirectory(prefix="harnessed-skills-") as directory:
        source = Path(directory) / "release-notes"
        source.mkdir()
        (source / "SKILL.md").write_text(
            "---\nname: release-notes\ndescription: Write a release changelog.\n---\n"
            "Read reference.md. Group changes by user-visible behavior.\n",
            encoding="utf-8",
        )
        (source / "reference.md").write_text(
            "Keep fixes, features and migrations separate.\n", encoding="utf-8"
        )
        model = ScriptedModel(
            [
                call("load_skill", name="release-notes"),
                call("read_skill_file", name="release-notes", path="reference.md"),
                "I will group the changelog by features, fixes and migrations.",
            ]
        )
        skills = Skills(
            Skill.from_dir(source),
            Skill(
                name="testing",
                description="Run and diagnose tests.",
                instructions="Read the first failure first.",
            ),
        )
        preview = ToolOutputPreview(threshold_tokens=1)
        agent = Agent(
            model=model,
            plugins=[skills, Hue(), preview],
            context=Context(max_tool_output_chars=256),
        )
        async with agent.session() as session:
            for entry in session.scope[SkillCatalog].entries:
                print(f"{entry.plugin}: {entry.info.name}")
            result = await session.run("Prepare release notes.")
            loaded = json.loads(result.tool_calls[0][1].text)
            print("Instructions:", loaded["instructions"].strip())
            print("Resources:", loaded["files"])
            print(result.text)


if __name__ == "__main__":
    asyncio.run(main())
