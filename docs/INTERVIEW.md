# Interview checklist

## Before (the day before, and again 15 minutes before)

- Create the interview repo from this template and clone it. Keep the root free of other project
  files: a `pyproject.toml` or `package.json` there makes the factory treat the repo as an existing
  project.
- Run the environment check (`.claude/skills/code-factory/check-env.ps1`, or `check-env.sh`) and
  fix what it reports. The first full-stack gate downloads a browser if Playwright has none.
- Start Docker Desktop if the interviewer may want to see the containers run: when the
  requirements ask for containers, the job isn't finished until they start.
- Open Claude Code in the repo, confirm that you trust the folder, and run `/code-factory dashboard`. Arrange the screen so the chat
  and the board are both visible.
- Rehearse once with a small brief and time it.

## During

| Phase | What you do | What to show |
|---|---|---|
| Brief | `/code-factory <brief>` or a path to the brief file | |
| Requirement discovery | Ask the interviewer the numbered functional questions, then show the non-functional table and ask them to confirm or correct it; reply with their answers ("defaults" accepts all defaults) | `docs/<job>/requirements.md` |
| Plan | Read `plan.md` aloud, including `## Skipped`: every skip needs the interviewer's OK; approve it or ask for changes | `plan.md` |
| Spec and tests | Explain the design while the agents work | `design.md`, `workplan.md`, `briefing.md`, `AGENTS.md` |
| Build and gate | Watch the board; read the gate results | `rounds/N/checks.md`, browser screenshots |
| Review | Walk through "Critical logic to audit" in the code yourself | `rounds/N/review.md` |
| Changes | A new requirement: `/code-factory followup <change>`. Your own code fix: `/code-factory regate` | |
| Containers | Runs by itself when the requirements ask for containers; otherwise `/code-factory package` | `rounds/N/package.md` |
| Deep dive | Answer from the walkthrough | `walkthrough.md` |

Time savers:
- Answer intake's questions in one reply; say "defaults" for the ones the interviewer leaves open.
- Ask for design decisions early; a question raised after the build starts costs a full round.
- Keep the app small. Extras go under "out of scope" in the plan; anything production would have
  but this build leaves out goes under "Skipped", with the interviewer's OK.

## After

- Commit and push. Share the repo link: `README.md` explains how to run it and links the
  design and walkthrough in `docs/<job>/`.
- Note what slowed you down or confused you. It is the best input for improving the factory.
