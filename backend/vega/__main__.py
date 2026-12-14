from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys

from aiohttp import web

from . import __version__
from .app import AppConfig, VegaApp
from .state import RedactFilter, redact
from .web import create_app


def configure_logging() -> None:
    level = os.environ.get("VEGA_LOG_LEVEL", "INFO").upper()
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(getattr(logging, level, logging.INFO))
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.server").setLevel(logging.WARNING)


async def run() -> None:
    config = AppConfig.from_env()
    vega = VegaApp(config)
    app = create_app(vega)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, config.host, config.port)
    await site.start()
    logging.getLogger("vega").info(
        "Vega %s listening on http://%s:%s", __version__, config.host, config.port
    )

    services = None
    if os.environ.get("VEGA_DISABLE_AUDIO") == "1":
        vega.ready = True
        vega._broadcast_task = asyncio.create_task(vega._broadcast_loop(), name="sse-broadcast")
        vega.notify()
        logging.getLogger("vega").warning("Audio hardware is disabled (VEGA_DISABLE_AUDIO=1)")
    else:
        services = asyncio.create_task(vega.start_services(), name="vega-services")

    stop_event = asyncio.Event()

    def request_stop() -> None:
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, request_stop)
        except (NotImplementedError, RuntimeError):
            pass

    try:
        await stop_event.wait()
    finally:
        logging.getLogger("vega").info("Stopping Vega")
        if services and not services.done():
            services.cancel()
            try:
                await services
            except (asyncio.CancelledError, Exception):
                pass
        try:
            await vega.stop()
        except Exception as exc:
            logging.getLogger("vega").warning("Shutdown: %s", redact(exc))
        await runner.cleanup()


def main() -> None:
    configure_logging()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        logging.getLogger("vega").error("Fatal: %s", redact(exc))
        sys.exit(1)


if __name__ == "__main__":
    main()
