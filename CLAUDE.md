@AGENTS.md

# Working in this repo

- Load and follow the karpathy-guidelines skill for all coding work: state assumptions, ask
  instead of guessing, keep it simple, change only what the task needs, verify with tests.
- Building an application from a brief: use `/code-factory`. It asks the clarifying questions,
  waits for plan approval and runs the build; never skip its gate or edit its locked tests.
- Any other task (an algorithm, a bug, a design question): clarify first, write the test before
  the code, and show the result of running it.
- The user is in an interview, often sharing the screen: keep answers short and plain, and say
  what you are about to do before long-running steps.
- The DLP proxy design is in `docs/design.md`; decisions and limitations are in `SOLUTION.md`.
  This is version 3 (tunnel idle rule, Host and Content-Type kept, separate upstream response
  timeout).
- Never commit secrets. Don't push or open pull requests unless the user asks.
