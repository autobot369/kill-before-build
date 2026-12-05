# kill-before-build

**Kill bad product ideas before you write the code.**

![License: MIT](https://img.shields.io/badge/license-MIT-blue) ![Python 3.12](https://img.shields.io/badge/python-3.12-blue) ![No packages to install](https://img.shields.io/badge/dependencies-none-brightgreen)

Test a product idea against live Google results, marketplaces and forums, with hard spend caps and pass/fail rules. It is a [Claude Code](https://claude.com/claude-code) skill plus three small Python scripts.

**The AI finds and reads the evidence. It does not get to decide. Plain code does.**

![Scorecard rejecting an invented idea: one criterion passes, one fails and four are unknown](docs/idea-gate.png)

<sub>Real output from the invented example in this repo, trimmed to the scorecard table. One failed criterion rejects the idea.</sub>

## How it works

```mermaid
flowchart LR
    A[Your idea] --> B["fetch.py<br/>saves raw posts and listings"]
    B --> C["AI reads, labels and<br/>writes the evidence file"]
    C --> D["evaluate.py<br/>checks quotes, applies rules"]
    D --> E{Verdict}
    E --> F[SHORTLIST]
    E --> G[NEEDS_EVIDENCE]
    E --> H[REJECT]
    D --> I[(Idea log)]
```

- **Quotes are checked.** Every scraped quote must appear word for word in a saved record, and the author, date and URL come from that record.
- **Spending is capped** per run, per week and per month.
- **Nothing gets researched twice by accident.** Verdicts go to an idea log, and a rejected idea needs a stated reason to be searched again.

## The keyword test

`serp.py` answers a separate question: is page one weak enough for a small free tool to rank?

![Keyword test output: five invented keywords all fail, with the reason for each](docs/keyword-test.png)

## Try it without any API key

Needs Python (tested on 3.12). No packages to install.

```
python .claude/skills/kill-before-build/scripts/evaluate.py examples/research/candidates
python .claude/skills/kill-before-build/scripts/serp.py --root examples/research/serp score demo
```

Everything in [examples/](examples/) is invented.

## Use it on your own idea

1. Clone the repo and open it in Claude Code.
2. Copy `.env.example` to `.env` and add the keys you want to use. Neither is needed for Hacker News.
3. Ask: *"Use kill-before-build to evaluate this idea: ..."*

To use it inside another project, copy `.claude/skills/kill-before-build/` there and add `.env` and `research/` to that project's `.gitignore`.

## The idea gate

| Criterion | Passes when (defaults) |
|---|---|
| Recurring pain | 5 different authors described the problem in the last 90 days |
| Existing spend | A listing with 5+ reviews, 3 paid job posts, or an established paid tool |
| Buildable | The first version covers every essential step and 80% of all steps |
| Paid offer | You can name what is sold, to whom, and why a chat assistant is not enough |
| Incumbent gap | 5 competitors checked, none already giving the paid feature free with no login |
| Reachable | 2 communities whose rules allow a helpful self-link |

One failed criterion rejects the idea. Missing evidence is `UNKNOWN`, not a failure: a shortfall in pain only fails after enough searches returned on-topic results, and the script works that out from the fetch log.

**With no Apify token** you can still pass the pain criterion, but not fail it: by default that needs two Reddit searches. Change this in `config.json` if you want to.

## Keyword pass rules

A keyword passes if at least 3 of the top 5 results are weak, no free no-signup tool is in the top 10, the AI Overview does not complete the task, and monthly volume is at least 100. A set passes if 20% of its keywords do. The keyword list is locked at the first run. You or the AI make the page judgments; the script applies the rules.

## Cost and spend caps

| Source | Needs | Default cap |
|---|---|---|
| Hacker News | nothing | free |
| Reddit, Upwork, Etsy, Fiverr, G2*, Capterra* | `APIFY_TOKEN` | USD 0.05 to 0.25 per run, USD 8 per 7 days |
| Google results | `SERPAPI_KEY` | 240 requests per calendar month |

\* G2 and Capterra support has never been run.

The per-run cap is sent to Apify. The weekly and monthly caps are counted from local files, so they only cover runs made from the same `research/` folder. Check your provider's dashboard and current prices.

All thresholds and caps live in [config.json](.claude/skills/kill-before-build/config.json). Changing a gate threshold changes the `Rules` value recorded in the idea log.

## Limits

- Code can prove that a quote exists, not that it means what the AI says it means.
- Topic labels, competitor flags and keyword judgments are AI or human judgments.
- Evidence marked `page` or `operator` is taken on trust; only `scraped` quotes are checked.
- A listing is not a sale, and a pass is not proof of demand. It is a reason to run a real test.

## Data and scraping

The paid sources are third-party scrapers, and scraping can breach a site's terms. The legal position depends on where you are and what you do with the data; that is yours to check. Saved records contain other people's posts and usernames. Keep `research/` private (it is git-ignored here), don't use it to contact authors, and delete raw data you no longer need.

## Tests

```
python -m unittest discover .claude/skills/kill-before-build/scripts
```

## License

[MIT](LICENSE)
