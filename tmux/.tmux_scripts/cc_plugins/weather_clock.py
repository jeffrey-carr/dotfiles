"""Clock, Weather/Forecast, and Running Agents plugin for Command Center."""

import curses
import json
import threading
import time
import urllib.request

from cc_plugins.base import Plugin, clip, safe_addstr


class WeatherClockPlugin(Plugin):
    id = "clock"
    title = "󰥔 Clock & Weather"
    order = 40
    default_height = 1
    run_in_background = False
    refresh_interval = 900.0  # weather refreshes every 15m; clock renders live

    def __init__(self):
        super().__init__()
        self._weather = None
        self._fetching = False

    def update(self, ctx, now, width, height):
        if self._fetching:
            return
        self._fetching = True
        threading.Thread(target=self._fetch, daemon=True).start()

    def _fetch(self):
        try:
            req = urllib.request.Request(
                "https://wttr.in/?format=j1",
                headers={"User-Agent": "curl/8.0"},
            )
            with urllib.request.urlopen(req, timeout=4) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            cur = raw["current_condition"][0]
            area = raw.get("nearest_area", [{}])[0]
            city = area.get("areaName", [{}])[0].get("value", "")
            forecast = []
            for day in raw.get("weather", [])[:3]:
                forecast.append(
                    {
                        "date": day.get("date", ""),
                        "maxF": day.get("maxtempF", "?"),
                        "minF": day.get("mintempF", "?"),
                        "desc": day.get("hourly", [{}])[4].get("weatherDesc", [{}])[0].get("value", ""),
                    }
                )
            self._weather = {
                "city": city,
                "tempF": cur.get("temp_F", "?"),
                "feelsF": cur.get("FeelsLikeF", "?"),
                "desc": cur.get("weatherDesc", [{}])[0].get("value", ""),
                "forecast": forecast,
            }
        except Exception:
            pass
        finally:
            self._fetching = False

    def render(self, win, by, bx, bh, bw, cm, ctx, hit_rects):
        now = time.time()
        row = 0
        clock_str = time.strftime("%I:%M:%S %p", time.localtime(now)).lstrip("0")
        date_str = time.strftime("%a, %b %d", time.localtime(now))
        safe_addstr(
            win,
            by + row,
            bx,
            clip(f"{clock_str}  ·  {date_str}", bw),
            curses.A_BOLD | cm.pair(curses.COLOR_MAGENTA, -1),
        )
        row += 1

        sessions = ctx.sessions
        agents = sum(1 for s in sessions if s["has_agent"])
        needs = sum(1 for s in sessions if s["needs_you"])
        agent_line = f"\U000f06a9 {agents} agent{'' if agents == 1 else 's'} running"
        if needs:
            agent_line += f"  ·  \U000f009e {needs} need you"
        safe_addstr(
            win,
            by + row,
            bx,
            clip(agent_line, bw),
            cm.pair(curses.COLOR_RED if needs else curses.COLOR_CYAN, -1) | (curses.A_BOLD if needs else 0),
        )
        row += 2

        if row >= bh:
            return
        wdata = self._weather
        if not wdata:
            safe_addstr(win, by + row, bx, "Fetching weather…", cm.pair(8, -1))
            return

        city = f"{wdata['city']}: " if wdata["city"] else ""
        cur_line = f"󰖐 {city}{wdata['tempF']}°F · {wdata['desc']} (feels {wdata['feelsF']}°F)"
        safe_addstr(win, by + row, bx, clip(cur_line, bw), cm.pair(curses.COLOR_YELLOW, -1) | curses.A_BOLD)
        row += 1

        for day in wdata["forecast"]:
            if row >= bh:
                break
            fline = f"  {day['date'][5:]}  {day['minF']}°–{day['maxF']}°F  {day['desc']}"
            safe_addstr(win, by + row, bx, clip(fline, bw), cm.pair(8, -1))
            row += 1
