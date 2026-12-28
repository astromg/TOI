#!/usr/bin/env python3
"""Zczytuje z NATS dane teleskopu jk15 z okolic otwarcia kopuly 2026-12-27 12:39 (czas lokalny OCM) do dwoch plikow:

- jk15_operations_log.txt - log operacji TOI (journal.toi.jk15.self.log); TOI pisze do niego tylko, gdy ma kontrole
- jk15_shutter_log.txt    - stan shuttera kopuly, kazda wiadomosc (tic.status.jk15.dome.shutterstatus)

Skrypt tylko czyta. Uruchamiac w sieci OCM, domyslny zakres 11:30 - 14:00 czasu lokalnego OCM:

    uv run python read_jk15_log.py
"""

import argparse
import asyncio
import datetime
import pathlib
import sys
import zoneinfo

import yaml
from serverish.messenger import Messenger, get_reader

from toi_subjects import subject

TEL = "jk15"
LOCAL_TZ = zoneinfo.ZoneInfo("America/Santiago")
UTC = datetime.timezone.utc
SHUTTER = {0: "OPEN", 1: "CLOSED", 2: "OPENING", 3: "CLOSING", 4: "ERROR"}


def log_text(d):
    return f'{d.get("user")} {d.get("level", "")} [{d.get("label")}] {d.get("txt")}'


def shutter_text(d):
    """stan i czas pomiaru (ts w danych), obok czasu wyslania"""
    state = d.get("measurements", {}).get(f"{TEL}.dome.shutterstatus")
    ts = d.get("ts")
    measured = f"{datetime.datetime(*ts[:7]):%H:%M:%S.%f}"[:-3] if ts else "--"
    return f'{SHUTTER.get(state, "UNKNOWN")} ({state}) measured {measured} UTC'


# plik, temat, opis kolumny, tekst wiadomosci
SOURCES = [
    (f"{TEL}_operations_log.txt", subject("log", TEL), "user level [label] text", log_text),
    (f"{TEL}_shutter_log.txt", f"tic.status.{TEL}.dome.shutterstatus", "shutter state (code), time of the measurement",
     shutter_text),
]


async def read_range(subj, start, end):
    """[(czas UTC, data)] wiadomosci tematu z zakresu start - end; konczy sie na ostatniej istniejacej"""
    out = []
    reader = get_reader(subj, deliver_policy="by_start_time", opt_start_time=start, nowait=True,
                        error_behavior="RAISE")
    try:
        async for data, meta in reader:
            t = datetime.datetime(*meta["ts"][:7], tzinfo=UTC)
            if t >= end + datetime.timedelta(minutes=10):       # zapas na wiadomosci nie po kolei
                break
            if start <= t < end:
                out.append((t, data))
    finally:
        await reader.close()
    return sorted(out, key=lambda x: x[0])


async def run(host, port, start, end):
    """zapisuje oba pliki; True gdy oba tematy odczytane"""
    messenger = Messenger()
    opener = await messenger.open(host=host, port=port, wait=5)
    if opener:
        await asyncio.wait_for(opener, 5)
    if not messenger.is_open:
        raise ConnectionError("not connected")
    ok = True
    try:
        for output, subj, columns, text in SOURCES:
            try:
                lines = [(t, text(d)) for t, d in await read_range(subj, start, end)]
            except Exception as e:      # jeden temat nie do odczytania nie zabiera drugiego
                print(f"{subj}: READ ERROR {e!r} - {output} not written")
                ok = False
                continue
            with open(output, "w", encoding="utf-8") as f:
                f.write(f"# {subj}, {start:%Y-%m-%d %H:%M} - {end:%Y-%m-%d %H:%M} UTC, {len(lines)} messages\n")
                f.write(f"# OCM local time    | UTC      | {columns}\n")
                for t, txt in lines:
                    f.write(f"{t.astimezone(LOCAL_TZ):%Y-%m-%d %H:%M:%S} | {t:%H:%M:%S} | {txt}\n")
            print(f"{subj}: {len(lines)} messages -> {pathlib.Path(output).resolve()}")
    finally:
        await messenger.close()
    return ok


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--date", type=datetime.date.fromisoformat, default=datetime.date(2026, 12, 27),
                        help="data lokalna OCM, YYYY-MM-DD (domyslnie 2026-12-27)")
    parser.add_argument("--from", dest="t0", type=datetime.time.fromisoformat, default=datetime.time(11, 30),
                        help="od, czas lokalny OCM HH:MM (domyslnie 11:30)")
    parser.add_argument("--to", dest="t1", type=datetime.time.fromisoformat, default=datetime.time(14, 0),
                        help="do, czas lokalny OCM HH:MM (domyslnie 14:00)")
    parser.add_argument("--host", help="NATS (domyslnie z toi_config.yaml)")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()

    cfg = yaml.safe_load(pathlib.Path(__file__).with_name("toi_config.yaml").read_text(encoding="utf-8"))["toi"]
    host = args.host or cfg["nats_host"]
    port = args.port or cfg["nats_port"]
    start = datetime.datetime.combine(args.date, args.t0, LOCAL_TZ).astimezone(UTC)
    end = datetime.datetime.combine(args.date, args.t1, LOCAL_TZ).astimezone(UTC)
    if end <= start:
        parser.error("--to musi byc pozniej niz --from")

    try:
        ok = asyncio.run(run(host, port, start, end))
    except (ConnectionError, TimeoutError) as e:
        sys.exit(f"Can't connect to NATS {host}:{port}: {e!r}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
