# -*- coding: utf-8 -*-
"""Временная диагностика высоты главного экрана на 360x700."""
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tools"))

from e2e_call import (  # noqa: E402
    Page,
    debugger_url,
    find_edge,
    free_port,
    launch_edge,
    open_page_url,
    start_server,
    wait_port,
)


async def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    edge = find_edge()
    port = free_port()
    debug_port = free_port()
    origin = "https://127.0.0.1:%s" % port
    start_server(port)
    wait_port(port)
    profile = Path(tempfile.mkdtemp(prefix="garnyds-diag-"))
    browser = launch_edge(edge, profile, debug_port, origin + "/?shell=android")
    page = await open_page_url(debugger_url(debug_port))
    await page.wait_ready(timeout=45)
    await page.send("Emulation.setDeviceMetricsOverride", width=360, height=700,
                    deviceScaleFactor=1, mobile=True)
    await asyncio.sleep(2.5)
    result = await page.eval("""(() => {
      const home = document.querySelector('.home-wrap');
      const kids = Array.from(home.children).map((el) => {
        const s = getComputedStyle(el);
        return el.className + '|' + el.tagName + '|h=' + Math.round(el.getBoundingClientRect().height)
          + '|mt=' + s.marginTop + '|mb=' + s.marginBottom
          + '|t=' + String(el.textContent).trim().slice(0, 24);
      });
      return {
        scroll: home.scrollHeight, client: home.clientHeight,
        padding: getComputedStyle(home).padding,
        gap: getComputedStyle(home).gap,
        kids: kids,
      };
    })()""")
    print(result)
    await page.close()
    browser.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
