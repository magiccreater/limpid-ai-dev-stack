# Limpid AI Workforce project board

A local, single-owner prototype for the first Workforce ticket. Create a task, choose an agent from the neutral Markdown definitions in your my-army checkout, and approve or revise its brief. Approval moves the card from Draft to Ready. Each revision keeps the earlier text and approval time. The board records assignments only. Agent execution is a later milestone.

From this directory with uv installed, run the following. Change the army path to your local checkout.

```sh
mkdir -p ~/.local/share/limpid-workforce
uv run python board.py --army ~/projects/my-army --database ~/.local/share/limpid-workforce/project.sqlite
```

Open http://127.0.0.1:8765. Each database file represents one project. Use the same file on restart. Store it outside the code checkout. To open the same board from another computer with SSH access, forward port 8765 to the worker's loopback interface. Phone clients need an equivalent private tunnel. This prototype relies on local host access and has no internet-facing authentication.

Run the workflow tests with `uv run python -m unittest -v test_board`.
