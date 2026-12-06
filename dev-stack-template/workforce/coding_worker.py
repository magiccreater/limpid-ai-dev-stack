"""Run approved coding jobs through the kit's existing offline worker."""
import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import coding


def run_kit(kit, repo, job, scratch_dir):
    # Docker Desktop can bind the WSL home filesystem used by the kit's own launcher.
    with TemporaryDirectory(prefix="workforce-code-", dir=scratch_dir) as folder:
        root = Path(folder)
        checkout = root / "checkout"
        coding.git(repo, "clone", "--quiet", "--shared", "--no-checkout", "--", str(repo), str(checkout))
        coding.git(checkout, "checkout", "--quiet", "--detach", job["base_sha"])
        record = root / "result"
        record.mkdir()
        command = [sys.executable, str(Path(__file__).resolve()), "_execute",
                   str(kit), str(checkout), str(record)]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True) as process:
            try:
                process.communicate(job["body"].encode(), timeout=coding.TIMEOUT)
            except subprocess.TimeoutExpired as exc:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                raise coding.CodingError("The coding worker timed out.") from exc
            if process.returncode:
                raise coding.CodingError("The kit could not complete this run. Check god doctor in WSL.")
        with (record / "report.txt").open("rb") as stream:
            report = stream.read(coding.MAX_REPORT + 1)
        with (record / "changes.patch").open("rb") as stream:
            patch = stream.read(coding.MAX_PATCH + 1)
        if len(report) > coding.MAX_REPORT or len(patch) > coding.MAX_PATCH:
            raise coding.CodingError("The kit output exceeded the board's size limit.")
        if patch:
            if b"\nGIT binary patch\n" in patch or b"\nBinary files " in patch:
                raise coding.CodingError("This pilot supports UTF-8 text patches.")
            try:
                patch.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise coding.CodingError("This pilot supports UTF-8 text patches.") from exc
            coding.git(checkout, "apply", "--check", "--index", "-", data=patch)
        return report.decode(errors="replace"), patch


def execute_kit(kit, checkout, record):
    from types import SimpleNamespace

    sys.path.insert(0, str(kit / "template/.claude/god/worker"))
    import run as kit_worker

    kit_worker.require_linux_workspace(checkout)
    kit_worker.STATE = record.parent
    # Use the existing sandbox and private route without the launcher’s Slack notification.
    brief = sys.stdin.read()
    args = SimpleNamespace(action="task", brief=brief, single=True, parallel=False)
    kit_worker.execute(args, checkout, record)


def run_once(database, repository, perform):
    job = coding.claim(database, repository)
    if job is None:
        return False
    try:
        report, patch = perform(job)
    except (coding.CodingError, OSError) as exc:
        error = str(exc) if isinstance(exc, coding.CodingError) else "The coding worker could not read its local output."
        coding.finish(database, job["id"], error=error)
    else:
        coding.finish(database, job["id"], report=report, patch=patch)
    return True


def main():
    if len(sys.argv) == 5 and sys.argv[1] == "_execute":
        execute_kit(*(Path(value) for value in sys.argv[2:]))
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", required=True, type=Path)
    parser.add_argument("--repository", required=True, type=Path)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    repo = args.repository.resolve(strict=True)
    kit = args.kit.resolve(strict=True)
    if not args.database.is_file():
        parser.error("Start the board with this database before starting the coding worker.")
    if not (kit / "template/.claude/god/worker/run.py").is_file():
        parser.error("Select the god-of-code-kit checkout with --kit.")
    scratch_dir = Path.home() / ".local/state/god-kit/workforce"
    scratch_dir.mkdir(parents=True, exist_ok=True)

    def perform(job):
        return run_kit(kit, repo, job, scratch_dir)

    if args.once:
        run_once(args.database, repo, perform)
        return
    print("Waiting for approved coding briefs.", file=sys.stderr)
    while True:
        if not run_once(args.database, repo, perform):
            time.sleep(2)


if __name__ == "__main__":
    main()
