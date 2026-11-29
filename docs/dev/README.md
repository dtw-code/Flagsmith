# Development history

Everything in this folder is for someone changing the code — not for someone using it. Users want
the [README](../../README.md) and [docs/RUNBOOK.md](../RUNBOOK.md).

| | |
| --- | --- |
| **[PROGRESS.md](PROGRESS.md)** | **Start here.** The resume point: status board, what's built and what isn't, and the facts worth not re-deriving. |
| **[DECISIONS.md](DECISIONS.md)** | Every design decision and the reason for it, with ids (`D-I9-16`) that the code comments cite. Grep it before re-litigating anything. |
| **[SPIKE_FINDINGS.md](SPIKE_FINDINGS.md)** | What the live Flagsmith calls really returned — routes, payload shapes, status codes, surprises. The source of truth for `guardian/mapping.py`. |
| **[INTEGRATION_MAP.md](INTEGRATION_MAP.md)** | Where each module came from when the two sub-projects were merged, and what was rewritten. |
| **[checkpoints/](checkpoints/)** | One report per milestone, in order. `I8`–`I10` are the live-run reports: what was done against real infrastructure and the bugs it found. |
| **[phase2b/](phase2b/)** | The decision-slice sub-project's own spike reports, `B1`–`B9`. `B8` covers the GitHub token setup in detail. |

Two conventions worth keeping:

- **Decision ids are load-bearing.** Code comments and test docstrings cite `D-…` ids. If you change a decision, update its entry rather than writing a new one somewhere else.
- **Anything not verified against the real service is marked `UNVERIFIED`** and takes the no-action branch. Keep it that way: the project's credibility rests on nothing being shown as working when it hasn't been.

Where to change what: [docs/ARCHITECTURE.md](../ARCHITECTURE.md), section 11 ("known gaps and where
to start").
