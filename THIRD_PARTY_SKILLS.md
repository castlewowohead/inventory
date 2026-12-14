# Project skills

These skills are vendored for this repository in both `.agents/skills/` (Codex) and `.claude/skills/` (Claude Code). Each copy is project scoped.

| Skill | Upstream source | Pinned revision | License |
| --- | --- | --- | --- |
| Impeccable | [pbakaus/impeccable](https://github.com/pbakaus/impeccable), `.agents/skills/impeccable` and `.claude/skills/impeccable` | `e009f2ec23b43ddc9ff975ec7cdf15aa17f904f4` (skill version `4.13.8`) | Apache-2.0; license and notices included in each copy |
| frontend-design | [anthropics/skills](https://github.com/anthropics/skills), `skills/frontend-design` | `c82f95bc9d46711013adb11f692bcd915f559ce0` | Apache-2.0; `LICENSE.txt` included in each copy |

The upstream skill directories were copied without changes to their original files. Impeccable's five Claude helper agent definitions are included in `.claude/agents/` because its playbooks call them. Optional project hooks were not installed.
