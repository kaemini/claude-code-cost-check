# Claude Code cost check

One Python file that reads your local Claude Code logs and tells you how much of your spend
was routine work that a cheaper open model could have done.

- Runs on your machine only. It opens no network connection.
- Prints totals only. No prompts, file names or paths are printed or saved.
- Needs Python 3.8+ and nothing else.

## Run it

```bash
curl -O https://raw.githubusercontent.com/kaemini/claude-code-cost-check/main/measure.py
python3 measure.py
```

Read the file first if you like; it is one short Python file with no dependencies.

Options:

| Option | What it does |
|---|---|
| `--days 30` | How many days of logs to read (default 30) |
| `--open deepseek` | Which open model's prices to compare with: `deepseek` (default), `deepseek-flash`, `glm`, `glm-flash`, `kimi` |
| `--share` | Also writes `unthrottle-report.md` with the same totals, so you can send it to someone |
| `--root PATH` | Read logs from another folder (default `~/.claude/projects`) |

Read `unthrottle-report.md` before you share it. It should hold only numbers and labels.

## What it measures

Each prompt you typed plus all the agent work that followed is one **turn**. The script
labels each turn from what the agent actually did:

- **routine**: few files, few steps, no errors (tests, docs, small edits, explanations)
- **complex**: many files or steps, repeated errors, planning or sub-agents, debugging
- **unclear**: everything else; counted as staying on Claude

It then prices every turn at Anthropic list prices and the routine turns at the open
model's prices, including cache reads.

## Why cache reads matter

Most of an agent's cost is re-reading context it has already seen (cache reads). Claude's
cache reads are cheap, so an open model only saves money if its cache reads are cheap too.
A model with expensive or no caching can cost **more** than Claude on the same task.

Caches are per model. Switching models in the middle of a task throws the cache away, so
routing should move whole tasks or whole sub-agents, not single steps.

## Prices used

USD per million tokens. Checked 2026-12-12; edit `PRICES` and `OPEN_MODELS` at the top of
the file if they change.

| Model | Input | Output | Cache read |
|---|---|---|---|
| Claude Opus 5.5 | 4.00 | 20.00 | 0.20 |
| Claude Sonnet 5.5 | 2.00 | 10.00 | 0.10 |
| DeepSeek V4 Pro (off-peak) | 0.66 | 1.98 | 0.022 |
| DeepSeek V4.1 Flash (off-peak) | 0.15 | 0.60 | 0.003 |
| GLM-5.4 | 1.40 | 4.40 | 0.26 |
| GLM-5.3-Flash | 0.15 | 0.50 | 0.03 |
| Kimi K3.1 Pro (unconfirmed) | 2.00 | 10.00 | 0.20 |

DeepSeek charges twice as much in its peak hours (01:00-04:00 and 06:00-10:00 UTC on
weekdays). US working hours fall mostly outside them.

## Limits

- The labels are a rule of thumb, not a quality test. Whether an open model actually does
  your routine work well is a separate question.
- Claude subscription (Pro/Max) users pay a flat fee, so the dollar figures are what the
  same work would cost on the API, not what you paid.
