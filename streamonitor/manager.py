import math
from logging import INFO, WARN, ERROR
from threading import Thread
from termcolor import colored
import terminaltables.terminal_io
from terminaltables import AsciiTable
import streamonitor.config as config
import streamonitor.log as log
from streamonitor.bot import Bot, LOADED_SITES, enabled_sites
from streamonitor.managers.outofspace_detector import OOSDetector
from streamonitor.managers.watchdog import get_watchdog

from streamonitor.enums import Status


class Manager(Thread):
    def __init__(self, streamers):
        super().__init__()
        self.daemon = True
        self.streamers = streamers
        self.logger = log.Logger("manager")

    def execCmd(self, line):
        parts = str(line).split(' ')
        if 'do_' + parts[0] not in dir(self):
            return 'Unknown command'

        command = getattr(self, 'do_' + parts[0])
        if command:
            username = parts[1] if len(parts) > 1 else ""
            site = parts[2] if len(parts) > 2 else ""
            streamer = self.getStreamer(username, site)
            return command(streamer, username, site)

    def getStreamer(self, username, site):
        found = None
        site = Bot.str2site(site)
        if site:
            site = site.site
        for streamer in self.streamers:
            if streamer.username == username:
                if site and site != "":
                    if streamer.site == site:
                        return streamer
                else:
                    if not found:
                        found = streamer
                    else:
                        self.logger.error('Multiple users exist with this username, specify site too')
                        return None
        return found

    def saveConfig(self):
        config.save_config([s.export() for s in self.streamers])

    def do_add(self, streamer, username, site):
        if streamer:
            return 'Streamer already exists'
        elif username and site:
            site_cls = Bot.str2site(site)
            if site_cls and site_cls not in enabled_sites():
                habilitados = ', '.join(sorted(c.site for c in enabled_sites()))
                return (f'{site_cls.site} no esta habilitado en esta instalacion. '
                        f'Habilitados: {habilitados}. '
                        'Para cambiarlo, STRMNTR_ENABLED_SITES en .env')
            try:
                streamer = Bot.createInstance(username, site)
                if streamer is None:
                    return 'Failed to add: could not create the streamer'
                # Adding by room ID resolves to a username, so the duplicate
                # check done before this (which saw the raw id) could not have
                # caught it. Without this, the same model lands twice.
                existing = self.getStreamer(streamer.username, streamer.site)
                if existing is not None:
                    return (f'Streamer already exists: '
                            f'[{existing.siteslug}] {existing.username}')
                self.streamers.append(streamer)
                streamer.start()
                streamer.restart()
                self.saveConfig()
                return "Added [" + streamer.siteslug + "] " + streamer.username
            except Exception as e:
                return f"Failed to add: {e}"
        else:
            return "Missing value(s)"

    def do_remove(self, streamer, username, site):
        if not streamer:
            return "Streamer not found"
        try:
            streamer.stop(None, None)
            streamer.logger.handlers = []
            self.streamers.remove(streamer)
            self.saveConfig()
            return "OK"
        except Exception as e:
            self.logger.error(e)
            return "Failed to remove streamer"

    def do_start(self, streamer, username, site):
        if not streamer:
            if username == '*':
                for streamer in self.streamers:
                    if not streamer.is_alive():
                        streamer.start()
                    streamer.restart()
                self.saveConfig()
                return "Started all"
            else:
                return "Streamer not found"
        else:
            try:
                if not streamer.is_alive():
                    streamer.start()
                streamer.restart()
                self.saveConfig()
                return "OK"
            except Exception as e:
                self.logger.error(e)
                return "Failed to start"

    def do_stop(self, streamer, username, site):
        if not streamer:
            if username == '*':
                for streamer in self.streamers:
                    streamer.stop(None, None)
                self.saveConfig()
                return "Stopped all"
            else:
                return "Streamer not found"
        else:
            try:
                streamer.stop(None, None)
                self.saveConfig()
                return "OK"
            except Exception as e:
                self.logger.error(e)
                return "Failed to stop"

    def do_restart(self, streamer, username, site):
        if not streamer:
            return "Streamer not found"
        self.do_stop(streamer, username, site)
        return self.do_start(streamer, username, site)
        
    def do_status(self, streamer, username, site):
        output = [["Username", "Site", "Started", "Status"]]

        def line():
            output.append([streamer.username,
                           streamer.site,
                           streamer.running,
                           streamer.status()])

        if streamer:
            line()
        else:
            for streamer in self.streamers:
                line()
        return "Status:\n" + f'Free space: {str(round(OOSDetector.free_space(), 3))}%\n\n' + AsciiTable(output).table

    def do_status2(self, streamer, username, site):
        maxlen = max([len(s.username) for s in self.streamers] or [0])
        termwidth = terminaltables.terminal_io.terminal_size()[0]
        table_nx = math.floor(termwidth/(maxlen+3))
        output = ''
        output += 'Status:\n'

        for site in LOADED_SITES:
            output += site.site + '\n'
            output += ('+' + '-'*(maxlen+2))*table_nx + '+\n'
            site_name = site.site
            i = 0
            for streamer in self.streamers:
                if streamer.site == site_name:
                    output += '!'
                    status_color = None
                    status = streamer.sc
                    if status == Status.PUBLIC: status_color = 'green'
                    if status == Status.PRIVATE: status_color = 'magenta'
                    if status == Status.ERROR: status_color = 'red'
                    if not streamer.running: status_color = 'grey'
                    output += colored(' ' + streamer.username + ' '*(maxlen-len(streamer.username)) + ' ', status_color)
                    i += 1
                    if i == table_nx:
                        output += '!\n'
                        i = 0
            for r in range(i, table_nx):
                output += '! ' + ' ' * maxlen + ' '
            output += '!\n'
            output += ('+' + '-'*(maxlen+2))*table_nx + '+\n'
            output += '\n'
        return output

    # -- watchdog ---------------------------------------------------------
    # execCmd passes the 2nd word as `username`, so it doubles as the argument
    # for these (e.g. "wdreport 2026-08-18").

    def do_wdstatus(self, streamer, username, site):
        watchdog = get_watchdog()
        if not watchdog:
            return "Watchdog is not running (STRMNTR_WATCHDOG=false?)"
        return watchdog.status_table()

    def do_wdreport(self, streamer, username, site):
        """Build and send the daily summary now. Optional arg: report day
        (YYYY-MM-DD); the window is the previous day's start hour to that
        day's start hour. Sending this by hand does not consume the
        scheduled one."""
        watchdog = get_watchdog()
        if not watchdog:
            return "Watchdog is not running (STRMNTR_WATCHDOG=false?)"
        try:
            return watchdog.send_report(username or None, mark=False)
        except ValueError:
            return "Invalid date, expected YYYY-MM-DD"

    def do_wdweekly(self, streamer, username, site):
        """Build and send the weekly per-shift attendance summary now.
        Usage: wdweekly dia|noche [YYYY-MM-DD], where the date is the day the
        week closes on (a Friday for 'dia', a Saturday for 'noche'); without
        it, the most recent close. Sending this by hand does not consume the
        scheduled one."""
        watchdog = get_watchdog()
        if not watchdog:
            return "Watchdog is not running (STRMNTR_WATCHDOG=false?)"
        shift = (username or "").strip().lower()
        if not shift:
            return "Uso: wdweekly dia|noche [YYYY-MM-DD]"
        end_local = None
        if site:
            from datetime import datetime
            try:
                day = datetime.strptime(site, "%Y-%m-%d")
            except ValueError:
                return "Invalid date, expected YYYY-MM-DD"
            hour = watchdog.weekly_end_hour.get(shift)
            if hour is None:
                return "Turno desconocido: usa 'dia' o 'noche'"
            end_local = day.replace(hour=hour, tzinfo=watchdog.tz)
        return watchdog.send_weekly(shift, end_local, mark=False)

    def do_wdmonday(self, streamer, username, site):
        """Build and send the Monday recap of the closed calendar week now.
        Usage: wdmonday [YYYY-MM-DD], where the date is the Monday the week
        starts on; without it, the week that just closed. Sending this by hand
        does not consume the scheduled one."""
        watchdog = get_watchdog()
        if not watchdog:
            return "Watchdog is not running (STRMNTR_WATCHDOG=false?)"
        monday_local = None
        if username:
            from datetime import datetime, timedelta
            try:
                day = datetime.strptime(username, "%Y-%m-%d")
            except ValueError:
                return "Invalid date, expected YYYY-MM-DD (a Monday)"
            day = day.replace(hour=0, tzinfo=watchdog.tz)
            # Snap to that week's Monday so any date in the week works.
            monday_local = day - timedelta(days=day.weekday())
        return watchdog.send_monday(monday_local, mark=False)

    def do_wdtest(self, streamer, username, site):
        watchdog = get_watchdog()
        if not watchdog:
            return "Watchdog is not running (STRMNTR_WATCHDOG=false?)"
        ok, detail = watchdog.telegram.send_now(
            "\u2705 <b>Streamonitor watchdog</b>\nPrueba de conexion con Telegram: OK")
        return "Telegram OK" if ok else f"Telegram FAILED - {detail}"
