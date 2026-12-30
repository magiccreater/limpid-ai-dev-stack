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
| `free-auto` | free models, best first | public work |
| `free-coder`, `free-fast` | same pool, ordered by coding or speed | public work |
| `auto` | same as `free-auto` | public work |
| `private-coder`, `private-general`, ... | that Bedrock model in Sydney (**paid**) | client code, finances, anything private |
| `private-auto` | Bedrock, best first (**paid**) | the same |

**Free providers may keep or train on prompts.** Send them only what you would publish.

The first `up` copies the dev stack's `litellm` database, which must not be in use. If the
older `litellm` container is running, stop it first: `docker stop litellm`.

`connect` needs the default state folder, `~/litellm-home`.

## Paid models

A paid model runs only when you ask for it by name. `free-*` and `auto` never move to
one, and `private-*` never moves to a free one. Each Bedrock model and each project key
stops at $1 a month.

`private-*` needs `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in `~/dev-stack/.env`.
Check which AWS account they bill first (`aws sts get-caller-identity`), then run
`./gateway.sh up`. `aws/bedrock-access.yaml` creates a user that can call only these models.

## OpenCode and OpenClaw

```sh
npm install -g @opencode/cli@2.7.0 openclaw@2026.12.23   # Node 24.24.0 or later
./gateway.sh connect opencode    # then run: opencode
./gateway.sh connect openclaw    # then run: openclaw gateway, or openclaw agent --local
```

Each starts on a free model. To switch, use `/models` in OpenCode or `/model Private` in
OpenClaw, and switch back afterwards. For one run, use
`opencode run -m litellm/private-coder "..."` or `openclaw agent --model litellm/private-coder`.

Each gets its own key and a config from `clients/`. An existing config is backed up beside the new one. OpenCode may use no other
provider and may not read `.env` files with its read tool; shell commands still can.
OpenClaw starts with no chat channels. Do not connect one that carries private messages.

`just client-configs` and `scripts/setup_openclaw.sh` replace the OpenClaw config with the
one that starts on a paid model. Run `connect openclaw` again afterwards.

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
shares in `catalog.yaml`. Models under 50% accuracy go last, whatever their score, just after ones that never answered. An
unpublished quota counts as 0.5. A scheduled run sends two tests per free model and at
most 12 a day to OpenRouter. Only `bench --paid` tests Bedrock, for a few cents.

Six tests separate working models from poor ones. They do not settle close scores.

If a model fails or is rate limited, the request moves to the next one, and the failed
model rests for five minutes. Applying a new order restarts the gateway for about a minute.
