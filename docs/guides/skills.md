# Skills

Skills follow the [Agent Skills format](https://agentskills.io/specification).
An application lists its own with the `Skills` plugin, and any other plugin can
bring the skills that belong to it. Only names and descriptions enter the system
prompt. The model loads complete instructions and UTF-8 resources when it needs them.

```python
from harnessed import Agent, Skill
from harnessed.plugins import Skills

skills = Skills(
    "./skills",
    "~/.harnessed/skills",
    Skill.from_dir("./vendor/pdf-forms"),
    Skill(
        name="release-notes",
        description="Write a release changelog.",
        instructions="Group changes by user-visible behavior.",
    ),
)
agent = Agent(
    model="deepseek:deepseek-chat",
    plugins=[skills],
)
```

A string or path names a folder of skills, like `Skill.scan(...)`;
`Skill.from_dir(...)` selects one skill. Directory sources require
`uv add 'harnessed[skills]'` for the optional YAML parser. Inline skills work
without that extra. Constructing the configuration does not read files; missing
folders and invalid declarations fail with `ConfigError` and their path when the
session opens. Relative folders resolve from the working directory in which the
agent is built.

## Skills a plugin brings

Override `skills()` to ship procedures together with the tools they use. Put what
the model must always know into `instructions()` and what it needs for some tasks
into `skills()`:

```python
from importlib.resources import files
from typing import override

from harnessed import Plugin, Skill, SkillSource, tool


class Hue(Plugin):
    @override
    def instructions(self) -> str:
        return "Use light names exactly as list_lights returns them."

    @override
    def skills(self) -> list[SkillSource]:
        return [Skill.scan(files(__package__) / "skills")]

    @tool
    async def set_light(self, name: str, brightness: int) -> str:
        """Set the brightness of a light."""
        return f"{name}: {brightness}%"


class HuePairing(Plugin):
    @override
    def skills(self) -> list[SkillSource]:
        return [
            Skill(
                name="hue-pairing",
                description="Pair a new Hue bridge or recover a lost one.",
                instructions="Ask the user to press the link button first.",
            ),
        ]
```

`Agent(model=model, plugins=[Hue()])` is all an application writes. Like
`instructions()`, `skills()` is synchronous and derives its content from the
plugin's configuration; folders are read when a session opens.

A plugin package ships each skill as a directory of package data. `SKILL.md`
names its other files by their path relative to that directory, and the model
reads them with `read_skill_file`:

```text
hue/
  __init__.py
  plugin.py
  skills/
    hue-scenes/
      SKILL.md              # "Read references/colors.md before changing a scene."
      references/colors.md
    hue-schedules/
      SKILL.md
```

`files(__package__)` from `importlib.resources` locates the package wherever it
is installed, also inside a zip archive. `Skill.scan(...)` selects every skill
directory in a folder and `Skill.from_dir(...)` selects one. Both accept a
package resource or a filesystem path; a filesystem path in `skills()` must be
absolute, because a relative path would depend on the application's working
directory. A plugin package with skill folders depends on `harnessed[skills]`.

List `HuePairing()` alongside `Hue()` when the application needs pairing
guidance. Authors can also let `skills()` select sources from a configuration
option. Each skill name belongs to one plugin, and contributing the same name
from two plugins raises `PluginConflict`. To supply application-specific pairing
guidance, compose `Hue()` with a `Skills` source that defines `hue-pairing`.

```python
plugins = [Hue(), HuePairing()]
```

Skills follow their plugin's lifetime. `session.mount(plugin)` adds them in a
section of their own and removes them on unmount. They cannot be loaded while the
plugin waits for a dependency, although a listed plugin's catalog entries stay in
the fixed system prompt, like its instructions.

## Discovery and loading

`Skill.scan(...)` examines the direct child directories of a folder that contain
`SKILL.md`. `Skill.from_dir(...)` selects one skill directory. Within one plugin,
earlier sources win on duplicate names, and shadowed entries are still validated.
New sessions discover current sources; an existing session keeps its catalog and
fixed system text.

```markdown
---
name: pdf-forms
description: Fill and validate PDF forms.
metadata:
  author: example
---
Read reference.md before filling a form.
```

Names contain 1–64 Unicode alphanumeric characters and single hyphens, are
lowercase, and have no leading or trailing hyphen. Names are trimmed and normalized
with Unicode NFKC; directory names must match after NFKC normalization.
Descriptions contain 1–1024 characters. Optional frontmatter is preserved in
`SkillInfo.metadata`; nested
metadata maps string keys to string values. Duplicate YAML keys and unsafe YAML
tags fail explicitly. Unquoted scalar values stay strings: `name: 123`,
`description: on` and `metadata: {version: 1.0}` retain their literal text rather
than becoming numbers or booleans. `allowed-tools` is retained as metadata and
grants no execution permission.

`load_skill(name)` reads the body fresh and returns a serialized `LoadedSkill`
with `name`, `instructions` and the resource `files`, as paths relative to the
skill's directory. `read_skill_file(name, path)` reads one of them as UTF-8 text;
absolute paths, traversal and escaping symlinks are rejected. `directory` is the
absolute path of a skill directory on the filesystem. It is `None` for an inline
skill, which has no resource files, and for a skill inside a zip archive. Scripts
remain resource files; executing them requires a separately configured tool such
as Shell and its approval policy, and a skill directory on the filesystem.

Both tools belong to the `SkillTools` plugin in the `skill_tools` slot, which
`Agent` lists for you. They are registered at session startup and appear in
every model request, even while the catalog is empty, so a runtime mount that
adds skills leaves the tool catalog unchanged. Without skills, each call returns
an error that no skills are available. Runtime mounts add and remove entries
that the tools resolve on each call. The tools are read-only
with `output_limit=None`. Import `SkillTools` from `harnessed` and use
`SkillTools.load_skill` and `SkillTools.read_skill_file` in policies, including
before the first skill is mounted.

A `Harness` lists the plugin itself:

```python
from harnessed import ReActLoop, Harness, SkillTools

harness = Harness(model, ReActLoop(), SkillTools(), Hue())
```

Opening a session or mounting a plugin raises `ConfigError` if discovery finds
skills and `SkillTools` is missing. An empty source list or a folder with no
skills can be used without `SkillTools`. For runtime-only skills, mount
`SkillTools()` before mounting the plugin that supplies them.

## Inspect and retain

`agent.prompt` describes the sources of every listed plugin. Inside an open
session, the `SkillCatalog` protocol exposes the skills of all active plugins as
frozen entries including metadata, the contributing plugin, the `source` of each
skill and `shadows`. The source is the inline `Skill` or a `SkillDirectory` for
the skill's own directory, also when `Skill.scan(...)` found it:

```python
from harnessed.skills import SkillCatalog


async def inspect(agent: Agent):
    async with agent.session() as session:
        for entry in session.scope[SkillCatalog].entries:
            print(entry.plugin, entry.info.name, entry.source, entry.shadows)
```

Loaded instructions are ordinary durable tool results. After compaction, the
session restores them as `skill:<name>` context facts from the log. Reopening a
session uses the previously loaded instructions for these facts, even if a source
has changed. A subsequent load reads the new body and updates retained context.
Retained facts follow the leading system messages, before the conversation, so
the current user input or tool result keeps its place at the end of the dialogue.
The facts join a request only while a plugin contributes a skill of that name, so
instructions do not outlive the tools they describe. Historical results and
retained facts remain part of the session log.

Run `uv run python -m examples.applications.08_skills` for an offline example.
