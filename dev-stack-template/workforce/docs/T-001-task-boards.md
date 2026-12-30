# T-001: Task boards inside Open WebUI

Status: approved by the owner on 2026-12-30. Target: pinned Open WebUI 0.13.4.

## Problem

Task boards open from a floating button into a modal dialog. The button only
appears on the home and folder pages, the dialog covers the sidebar, a board has
no address, and four columns are cramped inside a 72rem box.

## Spec

1. **Sidebar entry.** "Task boards" sits directly below New Chat, on every page
   where the sidebar is shown. It is shown only to the signed-in administrator,
   because the API rejects everyone else. It is marked as current while a board is
   open. When the sidebar is collapsed, an icon with the same accessible name
   appears in the rail. The floating button is removed.
2. **Full-page board.** The board fills the workspace beside the sidebar, which
   stays usable. On narrow screens it fills the whole window. Opening a chat or
   folder closes it. The chat underneath stays loaded, including any draft.
3. **Address.** `#task-boards` shows all projects and `#task-boards/<folder id>`
   shows one board. Refresh, Back, Forward and bookmarks work.
4. **Project navigation.** The header has an "All projects" link and a project
   picker showing nested folders as "Parent / Child". Opening from a folder page
   goes straight to that folder's board.
5. **Cards.** The title is most prominent, then the agent, a two-line brief preview
   that expands, a status selector, and a link to task details.
6. **Columns.** To Do, In Progress, Review and Done, each with a count. Four
   columns when the workspace is wide, two at medium width, one on a phone. The
   layout responds to the workspace width, not the window, so an open sidebar does
   not squash it. Columns scroll with the page.
7. **Forms.** New task and Add existing task open in one panel above the columns.
   A failed save keeps what was typed and shows the error.
8. **Access.** Everything works by keyboard. Opening moves focus to the board
   heading, and closing returns it to the sidebar entry. Light and dark themes
   both work.

No change to the database, API routes, permissions, or the standalone board on
port 8765. Existing cards, folder placement and stages carry over as they are.

Not included: drag and drop, live updates, search or filters, card counts on the
project list, and boards for non-administrators.

## Plan

1. **Prove the two risky parts first.** In the real Open WebUI, confirm the entry
   survives sidebar re-renders and collapse, and that hash changes leave its router
   alone. If hashes conflict, stop and bring the alternative back for approval.
2. Replace the launcher and dialog in `static/folder-board.js` with the sidebar
   entry, hash routing and the page region. Keep the existing request, retry and
   save logic.
3. Rework `static/folder-board.css` for the page, cards and container-based columns.
4. Update the README section. `open_webui_workforce.py` should need no change.
5. Verify, then open a PR. Another model reviews it; findings are fixed and the new
   head is reviewed again. Merge only on the owner's yes.

If the sidebar anchor is missing after a future Open WebUI upgrade, the board stays
reachable at `#task-boards` and the console logs a warning.

## Verification

- All 12 existing Workforce tests pass.
- Chromium, against a temporary database and Open WebUI data folder, never the
  owner's: open from home, a chat, a folder and the collapsed sidebar; refresh,
  Back and Forward; create a task, add an existing one, move a card through all four
  stages and confirm each persists after reload; confirm one folder's cards do not
  appear in another; failed save keeps the form; signed-out and non-administrator
  users see no entry.
- Screenshots at 1440, 900 and 390 px wide, in light and dark.
