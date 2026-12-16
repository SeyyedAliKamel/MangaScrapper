# Application entrypoint supporting Web UI and CLI modes with background download management
import os
os.environ["PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION"] = "python"
import sys
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
import asyncio
import concurrent.futures.thread as _cf_thread
import signal
import socket
import argparse
import webbrowser
import threading
import time
import uvicorn
import uvicorn.server

import config
from providers import (
    get_provider,
    search_providers,
    search_manga_providers,
    search_h_providers,
    resolve_manga,
    resolve_h_gallery,
)
from core.downloader import download_manager
from core.exporter import save_chapter_as_pdf, save_chapter_as_cbz, combine_chapters_into_cbz
from core.converter import cbz_to_pdf, pdf_to_cbz, conversion_manager

def find_available_port(host: str, start_port: int = 8000) -> int:
    for p in [start_port, 8080, 8085, 8888, 5000]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, p))
                return p
            except OSError:
                continue
    return start_port

class _GracefulUvicornServer(uvicorn.Server):
    """Uvicorn server subclass that avoids Python 3.12+/Windows keep-alive deadlocks on Ctrl+C."""

    def handle_exit(self, sig: int, frame) -> None:
        download_manager.shutdown()
        conversion_manager.cancel_all()
        sigbreak = getattr(signal, "SIGBREAK", -1)
        if self.should_exit and sig in (signal.SIGINT, sigbreak):
            self.force_exit = True
        else:
            self.should_exit = True

    async def shutdown(self, sockets=None) -> None:
        uvicorn.server.logger.info("Shutting down")
        download_manager.shutdown()
        conversion_manager.cancel_all()

        # Stop accepting new connections first.
        for srv in getattr(self, "servers", []):
            srv.close()
        for sock in sockets or []:
            try:
                sock.close()
            except OSError:
                pass

        # Close active HTTP keep-alive connections BEFORE server.wait_closed(),
        # because Python 3.12+ wait_closed() waits for all client connections to drop.
        for connection in list(self.server_state.connections):
            try:
                connection.shutdown()
            except Exception:
                pass
        await asyncio.sleep(0.05)

        grace_timeout = float(self.config.timeout_graceful_shutdown or 1.5)
        try:
            await asyncio.wait_for(
                self._wait_tasks_to_complete(),
                timeout=grace_timeout,
            )
        except asyncio.TimeoutError:
            uvicorn.server.logger.warning(
                "Cancel %s running task(s), graceful shutdown timeout exceeded",
                len(self.server_state.tasks),
            )
            for t in list(self.server_state.tasks):
                t.cancel()

        # Force-close any stubborn keep-alive transports so wait_closed() cannot hang.
        for connection in list(self.server_state.connections):
            transport = getattr(connection, "transport", None)
            if transport is not None:
                try:
                    transport.close()
                except Exception:
                    pass

        for srv in getattr(self, "servers", []):
            try:
                await asyncio.wait_for(srv.wait_closed(), timeout=0.5)
            except asyncio.TimeoutError:
                pass

        if not self.force_exit:
            try:
                await asyncio.wait_for(self.lifespan.shutdown(), timeout=1.5)
            except asyncio.TimeoutError:
                pass


def _wait_or_force_exit_workers(grace_seconds: float = 1.5) -> None:
    """Wait briefly for active worker/pool threads to unwind cleanly after Ctrl+C, then force exit if stuck."""
    deadline = time.monotonic() + grace_seconds
    current = threading.current_thread()

    def _blocking_threads():
        non_daemon = {
            t for t in threading.enumerate()
            if t is not current and t.is_alive() and not t.daemon
        }
        pool_threads = {
            t for t in list(_cf_thread._threads_queues.keys())
            if t.is_alive()
        }
        return non_daemon | pool_threads

    while time.monotonic() < deadline:
        worker = download_manager.worker_thread
        worker_busy = worker is not None and worker.is_alive() and download_manager.repack_lock.locked()
        if not _blocking_threads() and not worker_busy:
            return
        time.sleep(0.05)

    # Flush buffers before exiting if threads are still blocked on network I/O
    if _blocking_threads():
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except Exception:
                pass
        os._exit(0)


def run_web_server(host: str = "127.0.0.1", port: int = 8000, open_browser: bool = True):
    port = find_available_port(host, port)
    url = f"http://{host}:{port}"
    print(f"\n" + "=" * 60)
    print(f"📖 MangaScrapper Pro - Web UI")
    print(f"Server starting at: {url}")
    print(f"=" * 60 + "\n")

    if open_browser:
        def opener():
            time.sleep(1.2)
            try:
                webbrowser.open(url)
            except Exception:
                pass
        threading.Thread(target=opener, daemon=True).start()

    from server.app import app
    cfg = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="info",
        timeout_graceful_shutdown=2,
    )
    srv = _GracefulUvicornServer(cfg)
    try:
        srv.run()
    except KeyboardInterrupt:
        pass
    finally:
        download_manager.shutdown()
        conversion_manager.cancel_all()
        if srv.should_exit or srv.force_exit:
            _wait_or_force_exit_workers(grace_seconds=1.5)

def run_cli_mode(target: str, provider_name: str = "mangadex", limit_chapters: int = None):
    print(f"Resolving '{target}' with provider '{provider_name}'...")
    provider, details, chapters = resolve_manga(target, provider_name)

    if not provider or not details:
        print(f"Could not find manga for query: {target}")
        return

    print(f"\nFound: {details.title} (Source: {provider.display_name})")
    print(f"Total chapters: {len(chapters)}")

    if not chapters:
        print("No chapters found.")
        return

    if limit_chapters:
        chapters = chapters[:limit_chapters]
        print(f"Downloading first {limit_chapters} chapters...")

    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    started = download_manager.start_download_job(
        provider=provider,
        manga_title=details.title,
        manga_cover=details.cover_url,
        chapters=chapters,
        output_dir=config.OUTPUT_DIR,
        save_cbz=True,
        save_pdf=True,
        save_images=False,
        combine_cbz=True,
        clean_temp=True,
    )

    if not started:
        print("A download job is already active.")
        return

    # Print progress to console
    last_msg = ""
    try:
        while True:
            state = download_manager.get_state()
            status = state["status"]
            if state["logs"]:
                latest = state["logs"][-1]["message"]
                if latest != last_msg:
                    print(f"[{state['logs'][-1]['time']}] {latest}")
                    last_msg = latest

            if status in ("completed", "cancelled", "error"):
                print(f"\nDownload finished with status: {status.upper()}")
                break
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nInterrupted by user. Stopping download...")
        download_manager.shutdown()
        _wait_or_force_exit_workers(grace_seconds=1.5)

def main():
    parser = argparse.ArgumentParser(description="MangaScrapper Pro - Multi-source Manga Downloader & Reader")
    parser.add_argument("--web", action="store_true", help="Launch the Web UI dashboard (default)")
    parser.add_argument("--cli", action="store_true", help="Run in command-line mode")
    parser.add_argument("--query", "-q", type=str, help="Manga title, keyword, or URL to download in CLI mode")
    parser.add_argument("--provider", "-p", type=str, default="mangadex", help="Provider (mangadex, mangapill, mangaplus, all)")
    parser.add_argument("--id", type=str, help="Manga ID or URL")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Web UI host")
    parser.add_argument("--port", type=int, default=8000, help="Web UI port")
    parser.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    parser.add_argument("--convert", "-c", type=str, help="Convert a .cbz to .pdf or .pdf to .cbz directly")

    args = parser.parse_args()

    if args.convert:
        fpath = args.convert
        if not os.path.isfile(fpath):
            print(f"File not found: {fpath}")
            return
        ext = os.path.splitext(fpath)[1].lower()
        if ext == ".cbz":
            print(f"Converting CBZ -> PDF: {fpath} ...")
            out = cbz_to_pdf(fpath)
            print(f"Successfully created: {out}")
        elif ext == ".pdf":
            print(f"Converting PDF -> CBZ: {fpath} ...")
            out = pdf_to_cbz(fpath)
            print(f"Successfully created: {out}")
        else:
            print("Error: file must be a .cbz or .pdf file.")
        return

    # Determine mode: if CLI flag or query/id is explicitly provided, run CLI; otherwise default to Web UI
    if args.cli or args.query or args.id:
        target = args.query or args.id or config.MANGA_ID
        if not target or target == "MangaIdHere":
            target = input("Enter manga title, ID, or URL: ").strip()
        run_cli_mode(target, provider_name=args.provider)
    else:
        run_web_server(host=args.host, port=args.port, open_browser=not args.no_browser)

if __name__ == "__main__":
    main()
