"""Weekly per-shift attendance summary.

The studio runs two shifts: a day shift that ends at 17:00 and a night shift
that ends at 08:00 the next morning. The week closes on Friday at 17:00 for
the day shift and on Saturday at 08:00 for the night shift; at each of those
moments a summary of the last 7 shift-days goes out with the days each room
actually worked. Rooms under the required minimum (default 4 days) are listed
first and flagged: they owe days and must make them up ("deben recuperar").

There is no shift roster in the config, so each room's shift is inferred from
where its airtime falls: overlap with 08:00-17:00 votes day, overlap with
20:00-08:00 votes night (the 17:00-20:00 gap votes for neither, so a day room
running late does not leak into the night shift). A room silent all week is
classified with up to CLASSIFY_LOOKBACK_DAYS of history, so a no-show still
appears in its own shift's report with 0 days instead of silently vanishing.
"""

from datetime import datetime, timedelta

from streamonitor.managers.watchdog.report import (
    DAYS_ES, fmt_datetime, fmt_duration, online_intervals, subtract, total)
from streamonitor.managers.watchdog.telegram import html_escape

DAY_SHIFT = 'dia'
NIGHT_SHIFT = 'noche'

# Daily voting windows, in local hours. An end hour past 24 crosses midnight.
DAY_WINDOW = (8, 17)
NIGHT_WINDOW = (20, 32)   # 20:00 -> 08:00 next day

CLASSIFY_LOOKBACK_DAYS = 28


def _midnight(ts, tz):
    dt = datetime.fromtimestamp(ts, tz)
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def daily_window_overlap(intervals, t0, t1, window, tz):
    """Seconds of `intervals` inside `window = (start_hour, end_hour)`
    repeated on every local day of [t0, t1)."""
    if not intervals:
        return 0.0
    start_hour, end_hour = window
    out = 0.0
    # Start one day early: a window that crosses midnight may reach into t0.
    day = _midnight(t0, tz) - timedelta(days=1)
    end_dt = datetime.fromtimestamp(t1, tz)
    while day <= end_dt:
        ws = (day + timedelta(hours=start_hour)).timestamp()
        we = (day + timedelta(hours=end_hour)).timestamp()
        for a, b in intervals:
            lo, hi = max(a, ws), min(b, we)
            if hi > lo:
                out += hi - lo
        day += timedelta(days=1)
    return out


def classify(intervals, t0, t1, tz):
    """DAY_SHIFT, NIGHT_SHIFT, or None when there is nothing to go by."""
    day = daily_window_overlap(intervals, t0, t1, DAY_WINDOW, tz)
    night = daily_window_overlap(intervals, t0, t1, NIGHT_WINDOW, tz)
    if day == 0 and night == 0:
        return None
    return DAY_SHIFT if day >= night else NIGHT_SHIFT


def week_blocks(end_local, shift, n=7):
    """The n 24h blocks that make up the week closing at `end_local`
    (an aware datetime at the shift's end hour), oldest first.
    Each block is (start_ts, end_ts, label_date): the day shift happens on
    the morning of the block's last day, a night shift belongs to the evening
    it started on, so night blocks are labeled with the previous date."""
    blocks = []
    for i in range(n, 0, -1):
        e = end_local - timedelta(days=i - 1)
        s = e - timedelta(days=1)
        label = s.date() if shift == NIGHT_SHIFT else e.date()
        blocks.append((s.timestamp(), e.timestamp(), label))
    return blocks


# A day under the minimum is still named in the report so the shortfall can
# be discussed, but a two-minute blip is noise, not a short day.
SHORT_DAY_FLOOR = 900   # 15 min


def days_worked(measured, blocks, min_seconds):
    """Per-day breakdown of one room's airtime against the week's blocks.

    Returns (worked, short, total_seconds):
      worked -> [(label_date, seconds)] days that met the minimum
      short  -> [(label_date, seconds)] days with real airtime but under it
    """
    worked, short, secs_total = [], [], 0.0
    for s, e, label in blocks:
        secs = sum(min(b, e) - max(a, s)
                   for a, b in measured if min(b, e) > max(a, s))
        secs_total += secs
        if secs >= min_seconds:
            worked.append((label, secs))
        elif secs >= SHORT_DAY_FLOOR:
            short.append((label, secs))
    return worked, short, secs_total


def average_worked(worked):
    """Mean airtime across the days that counted. Zero when none did."""
    if not worked:
        return 0.0
    return sum(secs for _, secs in worked) / len(worked)


def _short_note(stat, min_seconds):
    """"dia: solo Xh, no cuenta" for each day that fell short."""
    if not stat['short']:
        return None
    detalle = ", ".join(f"{DAYS_ES[d.weekday()]} solo {fmt_duration(secs)}"
                        for d, secs in stat['short'])
    return (f"   ↳ no cuenta como dia de trabajo (minimo "
            f"{fmt_duration(min_seconds)}): {detalle}")


def _room_label(room, url):
    name = html_escape(room)
    if url and str(url).startswith('http'):
        return f'<a href="{html_escape(url)}">{name}</a>'
    return f"<code>{name}</code>"


def build_weekly_report(store, rooms, shift, end_local, tz,
                        required_days, min_seconds, gap_threshold):
    """rooms: list of (site, room, siteslug, url). Returns
    (text, t0, t1, coverage) like the daily report builder."""
    t1 = end_local.timestamp()
    t0 = (end_local - timedelta(days=7)).timestamp()
    blocks = week_blocks(end_local, shift)

    gaps = store.downtime_gaps(t0, t1, gap_threshold)
    downtime = total(gaps)
    coverage = max(0.0, 1.0 - downtime / max(1.0, t1 - t0))

    look0 = (end_local - timedelta(days=CLASSIFY_LOOKBACK_DAYS)).timestamp()

    mine, unknown = [], []
    for site, room, slug, url in rooms:
        lookback, _ = online_intervals(store, site, room, look0, t1)
        room_shift = classify(lookback, look0, t1, tz)
        if room_shift is None:
            # No airtime in a month: can't tell its shift. Reported once, in
            # the day-shift (Friday) summary, so it is not flagged twice.
            if shift == DAY_SHIFT:
                unknown.append(room)
            continue
        if room_shift != shift:
            continue
        week = [(max(a, t0), min(b, t1)) for a, b in lookback
                if min(b, t1) > max(a, t0)]
        worked, short, secs = days_worked(subtract(week, gaps), blocks, min_seconds)
        mine.append({'room': room, 'url': url, 'slug': slug,
                     'worked': worked, 'short': short, 'days': len(worked),
                     'seconds': secs, 'avg': average_worked(worked)})

    owing = sorted((s for s in mine if s['days'] < required_days),
                   key=lambda s: (s['days'], -s['seconds']))
    ok = sorted((s for s in mine if s['days'] >= required_days),
                key=lambda s: (-s['days'], -s['seconds']))

    if shift == DAY_SHIFT:
        title = f"Turno dia (termina {end_local:%H:%M})"
    else:
        title = f"Turno noche (termina {DAYS_ES[end_local.weekday()]} {end_local:%H:%M})"

    lines = [
        f"📅 <b>Resumen semanal · {title}</b>",
        f"🗓 {fmt_datetime(t0, tz)} → {fmt_datetime(t1, tz)}",
        f"Criterio: dia trabajado = ≥{fmt_duration(min_seconds)} en linea · "
        f"minimo {required_days} dias por semana",
        "",
    ]

    if not mine and not unknown:
        lines.append("<i>Ninguna sala clasificada en este turno.</i>")

    if owing:
        lines.append(f"⚠️ <b>DEBEN RECUPERAR</b> (menos de {required_days} dias trabajados):")
        for s in owing:
            dias = ", ".join(DAYS_ES[d.weekday()] for d, _ in s['worked']) or "ninguno"
            promedio = (f" · promedio {fmt_duration(s['avg'])}/dia" if s['worked'] else "")
            lines.append(f"• {_room_label(s['room'], s['url'])} — <b>{s['days']} de "
                         f"{required_days}</b> ({dias}) · {fmt_duration(s['seconds'])}"
                         f"{promedio} · debe recuperar {required_days - s['days']} dia(s)")
            nota = _short_note(s, min_seconds)
            if nota:
                lines.append(nota)
        lines.append("")

    if ok:
        lines.append(f"✅ Cumplen ({required_days}+ dias):")
        for s in ok:
            dias = ", ".join(DAYS_ES[d.weekday()] for d, _ in s['worked'])
            lines.append(f"• {_room_label(s['room'], s['url'])} — {s['days']} dias "
                         f"({dias}) · {fmt_duration(s['seconds'])} · "
                         f"promedio {fmt_duration(s['avg'])}/dia")
            nota = _short_note(s, min_seconds)
            if nota:
                lines.append(nota)
        lines.append("")

    if unknown:
        # Names deliberately omitted: a dozen dormant rooms listed every week
        # buried the part that needs acting on. The count stays so they are
        # not silently forgotten.
        lines.append(f"❔ {len(unknown)} sala(s) sin transmision en "
                     f"{CLASSIFY_LOOKBACK_DAYS} dias, fuera de este informe")
        lines.append("")

    lines.append(f"Salas del turno: {len(mine)} · en falta: <b>{len(owing)}</b>")
    if downtime > 3600:
        lines.append(f"⚠️ Monitoreo caido {fmt_duration(downtime)} esta semana; "
                     "ese tiempo se descuenta y no cuenta contra las salas.")

    return "\n".join(lines).rstrip(), t0, t1, coverage


def calendar_week_blocks(monday_local, n=7):
    """The n calendar days of the week starting at `monday_local`
    (Monday 00:00), oldest first: Monday 00:00-24:00 ... Sunday 00:00-24:00.

    Unlike week_blocks these are plain local days, not shift windows: the
    Monday recap is about the calendar week, so a night shift that straddles
    midnight is split between the two dates it actually ran on.
    """
    blocks = []
    for i in range(n):
        s = monday_local + timedelta(days=i)
        e = s + timedelta(days=1)
        blocks.append((s.timestamp(), e.timestamp(), s.date()))
    return blocks


def build_calendar_week_report(store, rooms, monday_local, tz,
                               required_days, min_seconds, gap_threshold):
    """Monday recap of the previous calendar week, Monday 00:00 to Sunday 24:00.

    No shift split: this is every room's attendance for the week, with the
    days worked and the mean airtime across those days. Rooms with no airtime
    at all are counted but not listed, so the report stays about the rooms
    that did work.

    `monday_local`: aware datetime at Monday 00:00 of the week being reported.
    Returns (text, t0, t1, coverage) like the other builders.
    """
    t0 = monday_local.timestamp()
    t1 = (monday_local + timedelta(days=7)).timestamp()
    blocks = calendar_week_blocks(monday_local)

    gaps = store.downtime_gaps(t0, t1, gap_threshold)
    downtime = total(gaps)
    coverage = max(0.0, 1.0 - downtime / max(1.0, t1 - t0))

    stats, silent = [], 0
    for site, room, slug, url in rooms:
        intervals, _ = online_intervals(store, site, room, t0, t1)
        measured = subtract([(max(a, t0), min(b, t1)) for a, b in intervals
                             if min(b, t1) > max(a, t0)], gaps)
        worked, short, secs = days_worked(measured, blocks, min_seconds)
        if secs <= 0:
            silent += 1
            continue
        stats.append({'room': room, 'url': url, 'worked': worked, 'short': short,
                      'days': len(worked), 'seconds': secs,
                      'avg': average_worked(worked)})

    stats.sort(key=lambda s: (-s['days'], -s['avg']))
    cumplen = [s for s in stats if s['days'] >= required_days]
    total_dias = sum(s['days'] for s in stats)
    total_secs = sum(s['seconds'] for s in stats)

    lines = [
        f"🗓 <b>Semana cerrada · lun a dom</b>",
        f"{fmt_datetime(t0, tz)} → {fmt_datetime(t1, tz)}",
        f"Criterio: dia trabajado = ≥{fmt_duration(min_seconds)} en linea · "
        f"minimo {required_days} dias por semana",
        "",
    ]

    if not stats:
        lines.append("<i>Ninguna sala transmitio en la semana.</i>")
    else:
        for s in stats:
            marca = "✅" if s['days'] >= required_days else "⚠️"
            dias = ", ".join(DAYS_ES[d.weekday()] for d, _ in s['worked']) or "ninguno"
            promedio = (f"promedio {fmt_duration(s['avg'])}/dia" if s['worked']
                        else "sin dias validos")
            lines.append(f"{marca} {_room_label(s['room'], s['url'])} — "
                         f"<b>{s['days']} dia(s)</b> ({dias}) · "
                         f"{fmt_duration(s['seconds'])} total · {promedio}")
            nota = _short_note(s, min_seconds)
            if nota:
                lines.append(nota)
        lines.append("")
        lines.append(f"Σ {len(stats)} sala(s) activas · {total_dias} dia(s) trabajados · "
                     f"{fmt_duration(total_secs)} en total")
        lines.append(f"✅ Cumplen los {required_days} dias: <b>{len(cumplen)}</b> de {len(stats)}")

    if silent:
        lines.append(f"❔ {silent} sala(s) sin transmision en la semana, fuera del informe")

    if downtime > 3600:
        lines.append(f"⚠️ Monitoreo caido {fmt_duration(downtime)} esta semana; "
                     "ese tiempo se descuenta y no cuenta contra las salas.")

    return "\n".join(lines).rstrip(), t0, t1, coverage
