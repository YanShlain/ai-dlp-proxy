"""Install this repo's code factory into ~/.claude, so /code-factory works in any repo.

Run from the repo root: python .claude/skills/code-factory/install-global.py

A personal skill wins over a project skill of the same name, so after changing the factory in this
repo, run it again or the old global copy keeps running. The current global copy is backed up to
~/.claude/skills/code-factory/backup/<timestamp>/ first.
"""

import re
import shutil
import time
from pathlib import Path

SRC = Path(__file__).resolve().parent  # .claude/skills/code-factory
REPO_CLAUDE = SRC.parent.parent  # .claude
HOME = Path.home() / ".claude"
DST = HOME / "skills" / "code-factory"
SKILL_FILES = ["SKILL.md", "dashboard.html", "check-env.ps1", "check-env.sh", "install-global.py",
               "scripts/job.py", "scripts/checks.py", "scripts/common.py", "scripts/config.json"]
BUILDERS = {"cf-backend-builder.md": "python", "cf-frontend-builder.md": "react"}
CHECKS = '"$HOME/.claude/skills/code-factory/scripts/checks.py"'
HOOKS = """hooks:
  PreToolUse:
    - matcher: "Edit|Write|Bash"
      hooks:
        - type: command
          command: python {checks} --guard {type}
          timeout: 30
  Stop:
    - hooks:
        - type: command
          command: python {checks} --hook {type}
          timeout: 600
"""


def main() -> None:
    agents = sorted((REPO_CLAUDE / "agents").glob("cf-*.md"))
    backup = DST / "backup" / time.strftime("%Y%m%d-%H%M%S")
    for rel in SKILL_FILES:
        if (DST / rel).exists():
            (backup / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(DST / rel, backup / rel)
    for a in agents:
        if (HOME / "agents" / a.name).exists():
            (backup / "agents").mkdir(parents=True, exist_ok=True)
            shutil.copy2(HOME / "agents" / a.name, backup / "agents" / a.name)

    for rel in SKILL_FILES:
        (DST / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SRC / rel, DST / rel)
    skill = (SRC / "SKILL.md").read_text(encoding="utf-8")  # commands run from any repo: use the global scripts
    (DST / "SKILL.md").write_text(re.sub(r"python \.claude/skills/code-factory/scripts/(\w+\.py)",
                                         r'python "$HOME/.claude/skills/code-factory/scripts/\1"', skill),
                                  encoding="utf-8")

    (HOME / "agents").mkdir(parents=True, exist_ok=True)
    for a in agents:
        text = a.read_text(encoding="utf-8").replace(
            "`.claude/skills/karpathy-guidelines/SKILL.md`", "`~/.claude/skills/karpathy-guidelines/SKILL.md`")
        if a.name in BUILDERS:  # a repo's .claude/settings.json hooks don't exist elsewhere: use the agent's own
            text = text.replace("\nskills:\n", "\n" + HOOKS.format(checks=CHECKS, type=BUILDERS[a.name])
                                + "skills:\n", 1)
        (HOME / "agents" / a.name).write_text(text, encoding="utf-8")

    karpathy = HOME / "skills" / "karpathy-guidelines"
    if not karpathy.exists():
        shutil.copytree(REPO_CLAUDE / "skills" / "karpathy-guidelines", karpathy)
    print(f"Installed the code factory into {HOME} (previous copy backed up to {backup}).")
    print("Start a new Claude Code session to load it.")


if __name__ == "__main__":
    main()
