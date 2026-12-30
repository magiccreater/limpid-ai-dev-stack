# Home LiteLLM gateway

One address for every project on this machine: `http://127.0.0.1:4000/v1`
(OpenAI-compatible). It runs in Docker, restarts with it, and is not reachable from
the network. Keys come from `~/dev-stack/.env`; state is in `~/litellm-home`.

```sh
./gateway.sh up              # start or update
./gateway.sh status          # is it ready, and which provider keys are missing
./gateway.sh key my-project  # writes ~/litellm-home/keys/my-project.env
./gateway.sh rank            # current ranking
./gateway.sh schedule        # test every 6 hours, apply a new order at 04:40
```

A project loads its key file, which sets `OPENAI_BASE_URL` and `OPENAI_API_KEY`, and
picks a model name:

| Model | Route | Use for |
|---|---|---|
| `private-auto` | Bedrock Sydney, best first | client code, finances, anything private |
| `auto` | free models, then Bedrock | public work that must get an answer |
| `free-auto` | free models only | public work at no cost |
| `free-coder`, `free-fast` | same pool, ordered by coding or speed | public work at no cost |

**Free providers may keep or train on prompts.** Use `private-auto` for anything you
would not publish. `auto` tries the free providers first, so it is not private.

## Providers

| Provider | Key | Free allowance (checked 2026-12-30) |
|---|---|---|
| OpenRouter | `OPENROUTER_API_KEY` | 50 requests a day across all free models; 1,000 after adding 10 credits |
| Groq | `GROQ_API_KEY` | 100 requests a day per model |
| Google Gemini | `GEMINI_API_KEY` | Helium and Hydrogen models; limits shown in AI Studio |
| NVIDIA | `NVIDIA_NIM_API_KEY` | prototyping access; no published daily limit |

Add a key to `~/dev-stack/.env`, then run `./gateway.sh up`,
`./gateway.sh bench --full` and `./gateway.sh apply`.

Not included:

- **Claude Code and Codex subscriptions.** Anthropic limits subscription logins to Claude
  Code and its own apps. OpenAI allows plan use in named partner tools only. Keep using
  both through their own command-line tools.
- **Grok and Perplexity.** Neither documents a renewing free API allowance.
- **Cerebras and Mistral.** Cerebras is a 30-day trial that needs a card. Mistral's free
  plan has no API use.
- **GitHub Models.** Retired on 2026-07-30.

## Ranking

`rank.py` sends six tests through the gateway: write a function, fix a bug, solve a word
problem, extract JSON, follow a strict format, and call a tool. Each has one checkable
answer. Model-written code runs in a container with no network or files.

Score = 40% accuracy + 30% availability + 15% speed + 15% quota, over 14 days. Change the
shares in `catalog.yaml`. Models under 50% accuracy go last, whatever their score. An
unpublished quota counts as 0.5. A scheduled run sends two tests per free model and at
most 12 a day to OpenRouter. Only `bench --full` tests Bedrock, for a few cents.

Six tests separate working models from poor ones. They do not settle close scores.

If a model fails or is rate limited, the request moves to the next one, and the failed
model rests for five minutes. Applying a new order restarts the gateway for about a minute.
