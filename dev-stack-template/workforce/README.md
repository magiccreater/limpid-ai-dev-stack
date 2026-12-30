# Limpid AI Workforce project board

A local, single-owner prototype for the first Workforce ticket. Create a task, choose an agent from the neutral Markdown definitions in your my-army checkout, and approve or revise its brief. Approval moves the card from Draft to Ready. Each revision keeps the earlier text and approval time. The board can queue approved public research briefs assigned to deep-researcher.

From this directory with uv installed, run the following. Change the army path to your local checkout.

```sh
mkdir -p ~/.local/share/limpid-workforce
uv run python board.py --army ~/projects/my-army --database ~/.local/share/limpid-workforce/project.sqlite
```

Open http://127.0.0.1:8765 as your starting page. **Tasks** opens the Workforce board. **Open WebUI** opens the comparison workspace. **Models & Keys** opens the local LiteLLM Admin UI in a new tab at http://127.0.0.1:4000/ui. Start LiteLLM with its database available and sign in with your LiteLLM account.

Each database file represents one project. Use the same file on restart. Store it outside the code checkout. To open the same board from another computer with SSH access, forward port 8765 to the worker's loopback interface. Forward port 4000 as well to use the Models & Keys link. Phone clients need an equivalent private tunnel. This prototype relies on local host access and has no internet-facing authentication.

Run the workflow tests with `uv run python -m unittest -v test_board`.

## Run public research

Use the existing loopback LiteLLM gateway with the Bedrock-backed `private-general` route. The worker also needs a Parallel Search API key. Set `PARALLEL_API_KEY` in the worker environment and load the gateway settings from your existing dev-stack environment file. Start the board first, then run this in a second terminal from the Workforce directory.

```sh
uv run --env-file ~/dev-stack/.env python research_worker.py --army ~/projects/my-army --database ~/.local/share/limpid-workforce/project.sqlite
```

Create a task whose title is a useful public search query, assign deep-researcher, and approve its brief. The Run form asks you to confirm that the title and brief can be shared with Parallel Search. The board and task page update status automatically. Open the cited report once the run succeeds. The worker uses the selected agent's instructions and skills with a fixed search-and-summarize flow. It sends the search excerpts to LiteLLM and requests one completion with gateway fallbacks disabled.

An interrupted run expires after five minutes. Retry the latest failed attempt to execute the same approved brief. Each attempt and its result stay in the project database. For changed instructions, save and approve a new brief version.

## Run a coding task

Use a trusted, clean Git checkout on the WSL Linux filesystem. Run the kit's `god doctor` with your existing private inference setup and Docker available. Start the board with `--coding-repo /path/to/repo`, then start a separate coding worker with the same project database and repository.

```sh
uv run python coding_worker.py --kit ~/projects/god-of-code-kit \
  --repository /path/to/repo --database ~/.local/share/limpid-workforce/project.sqlite
```

Assign the task to `feature-implementer`, approve the brief, and select **Run coding task**. The worker checks out the recorded commit in a disposable clone and invokes the kit's offline coding sandbox. The task shows the kit report, including the tests reported by the agent, and the UTF-8 patch. The worker also checks that Git can apply the patch to the base commit.

**Apply and stage patch** applies the exact displayed patch to the configured repository. The repository must still be clean and at the original commit. Review the staged changes before committing them. A changed brief requires a new run.


## Compare research reports in Open WebUI

Create a private connection token once:

```sh
mkdir -p ~/.local/share/limpid-workforce
(umask 077; set -o noclobber; printf 'WORKFORCE_OPEN_WEBUI_KEY=%s\n' "$(openssl rand -hex 32)" > ~/.local/share/limpid-workforce/open-webui.env)
```

Start the board and the pinned Open WebUI release in separate terminals from this directory:

```sh
uv run --env-file ~/.local/share/limpid-workforce/open-webui.env python board.py --army ~/projects/my-army --database ~/.local/share/limpid-workforce/project.sqlite
uv run --env-file ~/.local/share/limpid-workforce/open-webui.env bash open_webui.sh
```

Leave the research worker running. Approve a public deep-researcher brief and choose **Compare models**. One Parallel search supplies identical evidence to `private-general` and `private-reasoner` with fallback disabled. Workforce saves both outcomes, including any errors.

Open **Open WebUI** from the board header and create an account on first startup. Then choose **Open side-by-side in Open WebUI** from the task to select both Workforce models and prefill the comparison ID. Send that ID to open both reports. The connection displays saved reports without starting extra model calls. When both reports finish, use the Workforce task to save your verdict and reason.

If connecting manually in Open WebUI, use `http://127.0.0.1:8765/open-webui/v1` under **Admin Settings → Connections → OpenAI** and use the private connection token as the API key. Forward port 8767 if accessing Open WebUI through a private tunnel.


## Task boards in Open WebUI folders

Sign in as the local Open WebUI administrator and select **Task boards** in the
sidebar, below New Chat. The board fills the workspace beside the sidebar. Choose a
project, or select **Task boards** while viewing a folder to open that folder's board.
Create a folder in the sidebar if you need a new project. Use the project picker to
switch boards. Each board has its own address (`#task-boards/<folder id>`), so
refresh, Back and bookmarks work. The chat underneath stays open, including any draft.

Each folder has its own **To Do**, **In Progress**, **Review** and **Done** columns.
Create a task or add an existing unfiled Workforce task, then use its status selector
to move it. Cards are filed by folder ID, so renaming the folder keeps its board.
Nested folders have separate boards.

Board stages reflect your workflow. Queue agent runs, approve briefs, and review
results from **Details** on each card. The board and workers share the
same SQLite database. Set `WORKFORCE_DATABASE` and `WORKFORCE_ARMY` when starting
`open_webui.sh` if you use a custom path for either. The folder board is available
to the local administrator for folders they own.
