"""Run the pinned Open WebUI with a local Workforce folder board."""
from contextlib import closing
import os
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, StringConstraints
from typing import Annotated
import uvicorn

import runs
import task_store


class NewTask(BaseModel):
    submission: UUID
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
    brief: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    agent: str


class StageChange(BaseModel):
    stage: Literal["todo", "in-progress", "review", "done"]


def folder_routes(database, agents, board_url, get_admin_user, get_folder):
    router = APIRouter(prefix="/api/v1/workforce")

    async def owned_folder(folder_id: str, request: Request, user=Depends(get_admin_user)):
        # Require an explicit session header even when upstream auth accepts cookies.
        if not request.headers.get("authorization", "").lower().startswith("bearer "):
            raise HTTPException(401, "Sign in to open the task board.")
        folder = await get_folder(folder_id, user.id)
        if folder is None:
            raise HTTPException(404, "Project folder not found.")
        return folder

    @router.get("/folders/{folder_id}")
    def get_board(response: Response, folder=Depends(owned_folder)):
        response.headers["Cache-Control"] = "no-store"
        return {
            "folder": folder.name,
            "agents": sorted(agents),
            "task_url": f"{board_url.rstrip('/')}/tasks/",
            **task_store.project_board(database, folder.user_id, folder.id),
        }

    @router.post("/folders/{folder_id}/tasks")
    def create_card(task: NewTask, folder=Depends(owned_folder)):
        if task.agent not in agents:
            raise HTTPException(400, "Unknown agent.")
        with closing(runs.connect(database)) as conn:
            try:
                task_id = task_store.create(
                    conn, str(task.submission), task.title, task.brief, task.agent,
                    project=(folder.user_id, folder.id),
                )
            except task_store.TaskConflict as error:
                raise HTTPException(409, str(error)) from error
        return {"id": task_id}

    @router.put("/folders/{folder_id}/tasks/{task_id}")
    def add_existing(task_id: int, folder=Depends(owned_folder)):
        if not task_store.file_existing(database, folder.user_id, folder.id, task_id):
            raise HTTPException(409, "This task is no longer available to add.")
        return {"id": task_id}

    @router.patch("/folders/{folder_id}/tasks/{task_id}")
    def change_stage(task_id: int, change: StageChange, folder=Depends(owned_folder)):
        if not task_store.move(database, folder.user_id, folder.id, task_id, change.stage):
            raise HTTPException(404, "Task not found in this folder.")
        return {"id": task_id, "stage": change.stage}

    return router


def install(app, frontend, database, agents, board_url, get_admin_user, get_folder):
    # Keep the upstream SPA and assets in place. Only augment the pinned HTML shell.
    static = Path(__file__).with_name("static")
    index = frontend / "index.html"
    shell = index.read_text(encoding="utf-8")
    hook = (
        '<link rel="stylesheet" href="/workforce-ui/folder-board.css">\n'
        '<script type="module" src="/workforce-ui/folder-board.js"></script>\n'
    )
    if "</head>" not in shell:
        raise RuntimeError("Open WebUI frontend no longer has the expected HTML shell.")
    shell = shell.replace("</head>", hook + "</head>", 1)
    app.include_router(folder_routes(database, agents, board_url, get_admin_user, get_folder))

    @app.get("/workforce-ui/{asset}", include_in_schema=False)
    def board_asset(asset: Literal["folder-board.css", "folder-board.js"]):
        return FileResponse(static / asset, headers={"Cache-Control": "no-cache"})

    # Open WebUI mounts its SPA as a catch-all. Move it behind the added routes.
    spa = next(route for route in app.routes if route.name == "spa-static-files")
    app.routes.remove(spa)
    serve = spa.app.get_response

    async def serve_with_board(path, scope):
        response = await serve(path, scope)
        if isinstance(response, FileResponse) and Path(response.path) == index:
            return HTMLResponse(shell, headers={"Cache-Control": "no-store"})
        return response

    spa.app.get_response = serve_with_board
    app.routes.append(spa)


def main():
    os.environ["FROM_INIT_PY"] = "true"
    if not os.getenv("WEBUI_SECRET_KEY"):
        from open_webui import DEFAULT_SECRET_KEY_LENGTH, KEY_FILE
        import base64
        import secrets

        try:
            with KEY_FILE.open("xb") as secret_file:
                size = int(os.getenv("WEBUI_SECRET_KEY_LENGTH", DEFAULT_SECRET_KEY_LENGTH))
                secret_file.write(base64.b64encode(secrets.token_bytes(size)))
        except FileExistsError:
            pass
        os.environ["WEBUI_SECRET_KEY"] = KEY_FILE.read_text()

    from open_webui.env import FRONTEND_BUILD_DIR, UVICORN_WS_PER_MESSAGE_DEFLATE
    from open_webui.main import app
    from open_webui.models.folders import Folders
    from open_webui.utils.auth import get_admin_user

    database = Path(os.environ["WORKFORCE_DATABASE"])
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(runs.connect(database)) as conn:
        conn.executescript(task_store.SCHEMA)
    install(app, FRONTEND_BUILD_DIR, database, task_store.catalog(Path(os.environ["WORKFORCE_ARMY"])),
            os.environ["WORKFORCE_BOARD_URL"], get_admin_user, Folders.get_folder_by_id_and_user_id)
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ["WORKFORCE_WEBUI_PORT"]),
                forwarded_allow_ips="127.0.0.1", ws_per_message_deflate=UVICORN_WS_PER_MESSAGE_DEFLATE)


if __name__ == "__main__":
    main()
