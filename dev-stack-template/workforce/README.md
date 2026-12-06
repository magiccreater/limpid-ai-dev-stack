# Limpid AI Workforce project board

A local, single-owner prototype for the first Workforce ticket. Create a task, choose an agent from the neutral Markdown definitions in your my-army checkout, and approve or revise its brief. Approval moves the card from Draft to Ready. Each revision keeps the earlier text and approval time. The board can queue approved public research briefs assigned to deep-researcher.

From this directory with uv installed, run the following. Change the army path to your local checkout.

```sh
mkdir -p ~/.local/share/limpid-workforce
uv run python board.py --army ~/projects/my-army --database ~/.local/share/limpid-workforce/project.sqlite
```

Open http://127.0.0.1:8765. Each database file represents one project. Use the same file on restart. Store it outside the code checkout. To open the same board from another computer with SSH access, forward port 8765 to the worker's loopback interface. Phone clients need an equivalent private tunnel. This prototype relies on local host access and has no internet-facing authentication.

Run the workflow tests with `uv run python -m unittest -v test_board`.

## Run public research

Use the existing loopback LiteLLM gateway with the Bedrock-backed `private-general` route. The worker also needs a Parallel Search API key. Set `PARALLEL_API_KEY` in the worker environment and load the gateway settings from your existing dev-stack environment file. Start the board first, then run this in a second terminal from the Workforce directory.

```sh
uv run --env-file ~/dev-stack/.env python research_worker.py --army ~/projects/my-army --database ~/.local/share/limpid-workforce/project.sqlite
```

Create a task whose title is a useful public search query, assign deep-researcher, and approve its brief. The Run form asks you to confirm that the title and brief can be shared with Parallel Search. The board and task page update status automatically. Open the cited report once the run succeeds. The worker uses the selected agent's instructions and skills with a fixed search-and-summarize flow. It sends the search excerpts to LiteLLM and requests one completion with gateway fallbacks disabled.

An interrupted run expires after five minutes. Retry the latest failed attempt to execute the same approved brief. Each attempt and its result stay in the project database. For changed instructions, save and approve a new brief version.
